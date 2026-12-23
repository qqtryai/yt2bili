# -*- coding: utf-8 -*-
"""YouTube 搜索与下载（基于 yt-dlp）。

对外提供两个高层函数：
  search_videos(...) -> list[dict]
  download_video(url, dest_dir, filename, on_progress, ...) -> dict
"""
import os
import re
import time
import urllib.parse
from datetime import datetime, timedelta

# 禁用外部 yt-dlp 插件：用户机器上装的第三方 POT 插件（如 bgutil）会长时间阻塞且
# 无法配合本程序的代理设置生成 token；现在改用 yt-dlp 内置 EJS 求解 + 随包 QuickJS 运行时。
os.environ["YTDLP_NO_PLUGINS"] = "1"

import yt_dlp

from .paths import vendor_ffmpeg, vendor_js_runtime, ensure_dir
from .subtitle import process_subtitle_files, ZH_LANGS, EN_LANGS


# YouTube 网页搜索「上传日期」过滤器对应的 sp 参数（原生，服务端过滤）
SP_FILTERS = {
    "today": "EgQIARAB",       # 今天
    "week": "EgQIAxAB",        # 本周
    "month": "EgQIBBAB",       # 本月
    "year": "EgQIBRAB",        # 今年
}


def date_to_sp(date_text):
    """把用户输入映射到 YouTube 网页原生 sp 过滤器；非预设返回 None。"""
    s = str(date_text or "").strip().lower()
    if s in ("today", "今天", "24小时", "day"):
        return SP_FILTERS["today"], "今天"
    if s in ("week", "本周", "这一周", "7days", "7天"):
        return SP_FILTERS["week"], "本周"
    if s in ("month", "本月", "这一个月", "30days", "30天"):
        return SP_FILTERS["month"], "本月"
    if s in ("year", "今年", "这一年", "365days", "365天", "1year"):
        return SP_FILTERS["year"], "今年"
    return None, None


# ---- 日期过滤器：把类似 YouTube 网页搜索过滤器的文字解析为 yt-dlp 参数 ----
def parse_date_filter(text):
    """把用户输入解析为 (dateafter, datebefore, 说明)。

    支持：
      空/全部/任意      -> 不过滤
      今天 / today
      本周 / week       (最近 7 天)
      本月 / month      (最近 30 天)
      今年 / year       (最近 365 天)
      自定义 YYYYMMDD   -> 该日期之后
      YYYYMMDD-YYYYMMDD -> 区间
      Ndays             -> 最近 N 天
    返回 dateafter/datebefore 为 'YYYYMMDD' 或 None。
    """
    if not text:
        return None, None, "全部时间"
    s = str(text).strip().lower()
    if s in ("", "all", "any", "全部", "任意", "所有"):
        return None, None, "全部时间"

    today = datetime.now()
    if s in ("today", "今天", "24小时", "day"):
        d = today.strftime("%Y%m%d")
        return d, None, "今天 (%s)" % d
    if s in ("week", "本周", "这一周", "7days", "7天"):
        d = (today - timedelta(days=7)).strftime("%Y%m%d")
        return d, None, "最近 7 天 (自 %s)" % d
    if s in ("month", "本月", "这一个月", "30days", "30天"):
        d = (today - timedelta(days=30)).strftime("%Y%m%d")
        return d, None, "最近 30 天 (自 %s)" % d
    if s in ("year", "今年", "这一年", "365days", "365天", "1year"):
        d = (today - timedelta(days=365)).strftime("%Y%m%d")
        return d, None, "最近 1 年 (自 %s)" % d

    m = re.fullmatch(r"(\d+)\s*(days?|天)", s)
    if m:
        n = int(m.group(1))
        d = (today - timedelta(days=n)).strftime("%Y%m%d")
        return d, None, "最近 %d 天 (自 %s)" % (n, d)

    m = re.fullmatch(r"(\d{8})\s*[-~至到]\s*(\d{8})", s)
    if m:
        return m.group(1), m.group(2), "%s ~ %s" % (m.group(1), m.group(2))

    m = re.fullmatch(r"(\d{4})[-/]?(\d{1,2})[-/]?(\d{1,2})", s)
    if m:
        d = "%04d%02d%02d" % (int(m.group(1)), int(m.group(2)), int(m.group(3)))
        return d, None, "%s 之后" % d

    m = re.fullmatch(r"(\d{8})", s)
    if m:
        return m.group(1), None, "%s 之后" % m.group(1)

    # 无法识别：原样交给 yt-dlp 处理（它自身支持 now-1week 等语法）
    return s, None, "yt-dlp 原生: %s" % s


def _safe_int(v):
    try:
        return int(v)
    except Exception:
        return 0


def _fmt_duration(sec):
    sec = _safe_int(sec)
    if sec <= 0:
        return "-"
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return ("%d:%02d:%02d" % (h, m, s)) if h else ("%d:%02d" % (m, s))


def _fmt_date(yyyymmdd):
    s = str(yyyymmdd or "")
    if re.fullmatch(r"\d{8}", s):
        return "%s-%s-%s" % (s[:4], s[4:6], s[6:])
    return s or "-"


def _log_cookie_source(cookies_file, cookies_from_browser, on_log):
    """在日志里明确本次实际使用的 Cookie 来源（或明确说明不使用）。"""
    if not on_log:
        return
    if cookies_file and os.path.isfile(cookies_file):
        on_log("Cookie 状态: 使用 Cookie 文件 %s（优先于浏览器）" % os.path.basename(cookies_file))
    elif cookies_file:
        on_log("Cookie 状态: Cookie 文件不存在，已忽略 (%s)" % cookies_file)
        if cookies_from_browser:
            on_log("Cookie 状态: 回退读取浏览器 Cookie: %s" % cookies_from_browser)
        else:
            on_log("Cookie 状态: 不使用 Cookie（未登录）")
    elif cookies_from_browser:
        on_log("Cookie 状态: 读取浏览器 Cookie: %s" % cookies_from_browser)
    else:
        on_log("Cookie 状态: 不使用 Cookie（未登录）")


def _js_runtime_opts(opts):
    """配置 yt-dlp 的 JS 挑战求解（YouTube 的 n 签名/PO Token 需要 JS 运行时）。

    yt-dlp 2026 版本必须借助 JS 运行时 + yt-dlp-ejs 脚本才能拿到视频流地址，
    否则 YouTube 只返回缩略图，表现为「Requested format is not available」或
    「The page needs to be reloaded」。
    """
    p = vendor_js_runtime()
    if not p:
        return opts
    name = "node" if os.path.basename(p).lower().startswith("node") else "quickjs"
    opts["js_runtimes"] = {name: {"path": p}}
    return opts


def _js_runtime_desc():
    """日志用：描述当前 JS 求解运行时。"""
    p = vendor_js_runtime()
    if not p:
        return "未找到（下载/查询清晰度可能失败）"
    name = "Node.js" if os.path.basename(p).lower().startswith("node") else "QuickJS"
    return "%s (%s)" % (name, os.path.basename(p))


def _auth_opts(opts, cookies_file=None, cookies_from_browser=None):
    """把认证相关参数并入 yt-dlp 选项。"""
    if cookies_file and os.path.isfile(cookies_file):
        opts["cookiefile"] = cookies_file
    elif cookies_from_browser:
        opts["cookiesfrombrowser"] = (cookies_from_browser,)
    return opts


def _log_cookie_status(ydl, on_log):
    """把已加载的 Cookie 数量与是否包含 YouTube 登录态写入日志，便于排查。"""
    if not on_log:
        return
    try:
        cookies = list(ydl.cookiejar)
        if not cookies:
            return
        names = {getattr(c, "name", "") for c in cookies}
        login_names = {"SID", "LOGIN_INFO", "SAPISID", "__Secure-3PSID", "__Secure-1PSID"}
        if names & login_names:
            on_log("Cookie 已加载: %d 条（检测到 YouTube 登录态）" % len(cookies))
        else:
            on_log("Cookie 已加载: %d 条（未检测到 YouTube 登录 Cookie，可能仍是未登录状态）" % len(cookies))
    except Exception:
        pass


def friendly_error(err):
    """把 yt-dlp / 网络异常翻译成用户看得懂、可操作的中文提示。"""
    raw = str(err) or err.__class__.__name__
    low = raw.lower()
    if ("sign in to confirm" in low or "not a bot" in low
            or ("bot" in low and "cookie" in low)):
        return ("YouTube 要求登录验证（机器人检测）。\n"
                "解决办法（二选一）：\n"
                "1) 顶部「YouTube 登录」选择你已登录 YouTube 的浏览器（如 edge / chrome / firefox）；\n"
                "2) 用浏览器扩展导出 cookies.txt，并在顶部 Cookie 工具栏点「浏览...」选中。\n"
                "原始错误: " + raw[:220])
    if ("cookie" in low and ("could not find" in low or "failed to" in low
                             or "decrypt" in low or "database" in low or "profile" in low)):
        return ("读取浏览器 Cookie 失败。\n"
                "请确认所选浏览器已安装并登录过 YouTube，或改用浏览器扩展导出的 cookies.txt"
                "（顶部 Cookie 工具栏点「浏览...」选择）。\n"
                "原始错误: " + raw[:220])
    if "page needs to be reloaded" in low or "needs to be reloaded" in low:
        return ("YouTube 要求刷新页面后重试（常见原因：代理出口 IP 被临时限流/风控、请求过快，"
                "或当前未登录被 YouTube 拒绝）。\n"
                "已自动重试；若仍失败，请切换代理节点，或在顶部选择已登录 YouTube 的浏览器 / "
                "配置 cookies.txt 后重试。\n"
                "原始错误: " + raw[:220])
    if ("unable to connect to proxy" in low or "proxyerror" in low
            or "10061" in low or "cannot connect to proxy" in low):
        return ("无法连接代理服务器。\n"
                "请确认代理软件已启动、IP/端口填写正确（默认 127.0.0.1:10808），"
                "可点「测试代理」验证；或勾选「不使用代理（直连）」。\n"
                "原始错误: " + raw[:220])
    net_keys = (
        "connection reset", "10054", "connection aborted", "unable to download api page",
        "remotedisconnected", "connection refused", "failed to establish a new connection",
        "timed out", "timeout",
        "incomplete read", "temporary failure", "network is unreachable",
        "failed to resolve", "name or service not known", "ssl", "eof occurred",
    )
    if any(k in low for k in net_keys):
        return ("网络连接被重置或超时（通常是代理节点不稳定、被 YouTube 限流，或代理没有覆盖 "
                "youtubei.googleapis.com 等 API 域名）。\n"
                "已自动重试仍失败，请切换代理节点/稍后再试，或点「测试代理」确认连通性。\n"
                "原始错误: " + raw[:220])
    if "requested format is not available" in low:
        return ("YouTube 没有返回视频流（常见原因：JS 挑战未通过导致只返回缩略图，"
                "或当前未登录被 YouTube 限画质）。\n"
                "本程序已内置 QuickJS + EJS 求解，请确认随包文件完整；仍失败时请在顶部配置已登录 "
                "YouTube 的浏览器 / cookies.txt，或切换代理节点后重试。\n"
                "原始错误: " + raw[:220])
    if "http error 403" in low or "403:" in low:
        return "访问被拒绝（HTTP 403），代理出口可能被 YouTube 限制，请切换节点或配置 Cookie 后重试。\n原始错误: " + raw[:220]
    return raw[:400]


_YT_URL_RE = re.compile(
    r"(?:(?:https?://)?(?:www\.|m\.|music\.)?(?:youtube\.com|youtu\.be)/[^\s<>\"']+)",
    re.I,
)
_VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")


def parse_video_ref(text):
    """识别输入文本里的 YouTube 视频地址，返回 {'id','url'}；不是视频地址则返回 None。

    支持：带/不带 http(s)://、www./m./music. 子域、youtu.be、watch?v=、
    shorts/live/embed/v 路径、分享文案里夹带的链接、attribution_link 跳转链接。
    """
    raw = str(text or "").strip()
    if not raw:
        return None
    m = _YT_URL_RE.search(raw)
    if not m:
        return None
    url = m.group(0).rstrip(").,;!?，。；）】』\"'")
    if not re.match(r"^https?://", url, re.I):
        url = "https://" + url
    try:
        p = urllib.parse.urlparse(url)
    except Exception:
        return None
    host = (p.netloc or "").lower()
    path = p.path or ""
    vid = ""
    if "youtu.be" in host:
        seg = [x for x in path.split("/") if x]
        vid = seg[0] if seg else ""
    elif path.startswith("/attribution_link"):
        qs = urllib.parse.parse_qs(p.query)
        u = (qs.get("u") or [""])[0]
        if u:
            return parse_video_ref(urllib.parse.unquote(u))
    else:
        qs = urllib.parse.parse_qs(p.query)
        v = (qs.get("v") or [""])[0]
        if v:
            vid = v
        else:
            parts = [x for x in path.split("/") if x]
            if len(parts) >= 2 and parts[0] in ("shorts", "live", "embed", "v"):
                vid = parts[1]
    vid = vid.strip()
    if not _VIDEO_ID_RE.match(vid):
        return None
    return {"id": vid, "url": "https://www.youtube.com/watch?v=" + vid}


def _search_opts(proxy=None, limit=20):
    opts = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "extract_flat": True,
        "playlistend": limit + 10,
        "socket_timeout": 15,
        "retries": 1,
        # android 客户端可降低数据中心 IP 触发 bot 验证的概率
        "extractor_args": {"youtube": {"player_client": ["android"]}},
    }
    if proxy:
        opts["proxy"] = proxy
    # 注意：搜索不传 cookiefile / cookiesfrombrowser（快速搜索本身不需要登录）。
    return opts


def fetch_video_entry(ref, proxy=None, cookies_file=None, cookies_from_browser=None, on_log=None):
    """粘贴视频地址时：直接读取这一条视频的信息并返回单条搜索结果。

    读取详情失败（网络/风控/需要登录等）时仍返回最小条目（ID+地址），用户可直接勾选下载。
    """
    vid = (ref or {}).get("id") or ""
    url = (ref or {}).get("url") or ("https://www.youtube.com/watch?v=" + vid)
    if on_log:
        on_log("检测到 YouTube 视频地址（视频ID: %s），直接读取该视频信息，不执行关键词搜索" % vid)
    opts = {
        "quiet": True, "no_warnings": True, "skip_download": True,
        "noplaylist": True, "socket_timeout": 15, "retries": 1, "extractor_retries": 1,
    }
    if proxy:
        opts["proxy"] = proxy
    _auth_opts(opts, cookies_file, cookies_from_browser)
    _js_runtime_opts(opts)
    info = None
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            _log_cookie_status(ydl, on_log)
            info = ydl.extract_info(url, download=False)
    except Exception as e:
        msg = friendly_error(e)
        if on_log:
            on_log("读取该视频信息失败（%s）；仍把视频地址加入搜索结果，可直接勾选下载" % msg[:160])
    if info:
        raw = str(info.get("upload_date") or "")
        d = {
            "id": info.get("id") or vid,
            "title": info.get("title") or vid,
            "channel": info.get("channel") or info.get("uploader") or "-",
            "upload_date": _fmt_date(raw) if raw else "—",
            "upload_date_raw": raw,
            "date_status": "ok" if raw else "quick_mode",
            "duration": _fmt_duration(info.get("duration")),
            "duration_sec": _safe_int(info.get("duration")),
            "view_count": _safe_int(info.get("view_count")),
            "url": "https://www.youtube.com/watch?v=" + (info.get("id") or vid),
            "description": info.get("description") or "",
            "_checked": True,
            "_pasted_url": True,
        }
        if on_log:
            on_log("已加入视频: %s | 频道: %s | 时长: %s" % (
                str(d["title"])[:60], d["channel"], d["duration"]))
        return [d]
    return [{
        "id": vid,
        "title": "(YouTube 视频) " + vid,
        "channel": "-",
        "upload_date": "—", "upload_date_raw": "", "date_status": "quick_mode",
        "duration": "-", "duration_sec": 0, "view_count": 0,
        "url": url, "description": "", "_checked": True, "_pasted_url": True,
    }]


def _clean_channel_base(text):
    """把 @handle / 频道ID / 频道主页链接整理成频道基地址；纯频道名返回空串。"""
    t = str(text or "").strip()
    if not t:
        return ""
    if t.startswith("@"):
        return "https://www.youtube.com/" + t.split("/")[0].split("?")[0]
    if re.match(r"^UC[A-Za-z0-9_-]{22}$", t):
        return "https://www.youtube.com/channel/" + t
    if "youtube.com" in t or "youtu.be" in t:
        u = t if re.match(r"^https?://", t, re.I) else "https://" + t
        try:
            p = urllib.parse.urlparse(u)
        except Exception:
            return ""
        parts = [x for x in p.path.split("/") if x]
        if not parts:
            return ""
        if parts[0] == "channel" and len(parts) >= 2:
            return "https://www.youtube.com/channel/" + parts[1]
        if parts[0].startswith("@"):
            return "https://www.youtube.com/" + parts[0]
        if parts[0] in ("c", "user") and len(parts) >= 2:
            return "https://www.youtube.com/%s/%s" % (parts[0], parts[1])
    return ""


def resolve_channel_base(channel, proxy=None, on_log=None):
    """把用户输入的频道（频道名 / @handle / 频道链接 / UC 开头的频道ID）解析为频道主页地址。

    频道名走 YouTube 搜索的「频道」类型过滤（sp=EgIQAg%3D%3D），优先选名称完全匹配的频道。
    返回 (频道基地址, 频道显示名)。
    """
    base = _clean_channel_base(channel)
    if base:
        return base, str(channel or "").strip()
    name = str(channel or "").strip()
    if on_log:
        on_log("正在按频道名查找频道: %s ..." % name)
    query = ("https://www.youtube.com/results?search_query=%s&sp=EgIQAg%%3D%%3D"
             % urllib.parse.quote_plus(name))
    opts = {
        "quiet": True, "no_warnings": True, "skip_download": True,
        "extract_flat": True, "playlistend": 10, "socket_timeout": 15, "retries": 1,
        "extractor_args": {"youtube": {"player_client": ["android"]}},
    }
    if proxy:
        opts["proxy"] = proxy
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(query, download=False)
    except Exception as e:
        raise RuntimeError(friendly_error(e)) from e
    cands = []
    for e in (info or {}).get("entries") or []:
        if not e:
            continue
        url = str(e.get("url") or e.get("webpage_url") or "")
        cid = str(e.get("channel_id") or e.get("id") or "")
        title = str(e.get("title") or e.get("channel") or "")
        cu = ""
        if re.match(r"^UC[A-Za-z0-9_-]{22}$", cid):
            cu = "https://www.youtube.com/channel/" + cid
        else:
            cu = _clean_channel_base(url)
        if not cu:
            continue
        if not any(c[1] == cu for c in cands):
            cands.append((title, cu, cid))
    if not cands:
        raise RuntimeError("没有找到名为「%s」的 YouTube 频道；请改填 @handle、频道主页链接或 UC 开头的频道ID" % name)
    want = name.lstrip("@").casefold()
    exact = [c for c in cands if (c[0] or "").strip().casefold() == want]
    pick = exact[0] if exact else cands[0]
    if on_log:
        if len(cands) > 1 and not exact:
            on_log("频道名「%s」有 %d 个同名/相近候选，选用第一个「%s」(%s)；如不是目标频道请改填 @handle 或频道链接"
                   % (name, len(cands), pick[0], pick[1]))
        else:
            on_log("频道名「%s」解析为「%s」(%s)" % (name, pick[0], pick[1]))
    return pick[1], pick[0]


def search_channel_videos(keyword, channel, limit=20, date_text="", proxy=None,
                          cookies_file=None, cookies_from_browser=None, on_log=None):
    """限定频道搜索：在指定频道的「频道内搜索」页里搜索关键词；关键词为空则列出频道最新视频。"""
    limit = max(1, min(int(limit), 200))
    base, ch_name = resolve_channel_base(channel, proxy, on_log)
    kw = str(keyword or "").strip()
    if kw:
        target = base.rstrip("/") + "/search?query=" + urllib.parse.quote_plus(kw)
        if on_log:
            on_log("限定频道搜索: 频道 %s 内搜索关键词「%s」（候选池为该频道视频）" % (base, kw))
    else:
        target = base.rstrip("/") + "/videos"
        if on_log:
            on_log("未填关键词：列出频道 %s 的最新视频" % base)
    if str(date_text or "").strip() and on_log:
        on_log("提示：限定频道搜索使用频道的搜索结果页，不支持时间过滤器，已忽略时间条件")
    opts = _search_opts(proxy, limit)
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(target, download=False)
    except Exception as e:
        msg = str(e).strip() or type(e).__name__
        if on_log:
            on_log("受限频道搜索请求失败: %s" % msg[:200])
        raise RuntimeError(friendly_error(e)) from e
    entries = (info or {}).get("entries") or []
    fallback_ch = (info or {}).get("channel") or (info or {}).get("uploader") or ch_name or "-"
    if on_log:
        on_log("频道页返回 %d 条，正在过滤/整理..." % len(entries))
    results = []
    for e in entries:
        if not e:
            continue
        if str(e.get("ie_key") or "") == "YoutubeTab":
            continue
        vid = str(e.get("id") or "")
        url_lower = str(e.get("url") or e.get("webpage_url") or "").lower()
        if ("/playlist?list=" in url_lower or "/channel/" in url_lower
                or "/@" in url_lower or not _VIDEO_ID_RE.match(vid)):
            continue
        raw = str(e.get("upload_date") or "")
        results.append({
            "id": vid,
            "title": e.get("title") or "(无标题)",
            "channel": e.get("channel") or e.get("uploader") or fallback_ch,
            "upload_date": _fmt_date(raw) if raw else "—",
            "upload_date_raw": raw,
            "date_status": "ok" if raw else "quick_mode",
            "duration": _fmt_duration(e.get("duration")),
            "duration_sec": _safe_int(e.get("duration")),
            "view_count": _safe_int(e.get("view_count")),
            "url": e.get("webpage_url") or ("https://www.youtube.com/watch?v=" + vid),
            "description": e.get("description") or "",
        })
        if len(results) >= limit:
            break
    if on_log:
        if results:
            on_log("限定频道搜索完成，符合条件 %d 条（频道：%s）" % (len(results), fallback_ch))
        else:
            on_log("限定频道搜索完成，但没有符合条件的视频：请检查关键词、频道是否正确，或该频道没有匹配视频")
    return results


def search_videos(keyword, limit=20, date_text="", proxy=None,
                  cookies_file=None, cookies_from_browser=None, on_log=None,
                  channel=""):
    """搜索 YouTube 视频，返回统一结构的视频列表。

    支持：
      - 普通关键词搜索（YouTube 搜索结果页）
      - 限定频道搜索（channel 传频道名 / @handle / 频道链接 / UC 频道ID）
      - 直接粘贴 YouTube 视频地址（自动识别，返回该单条视频）
    每条：dict(id,title,channel,upload_date,upload_date_raw,duration,
              view_count,url,description)
    """
    limit = max(1, min(int(limit), 200))
    # 1) 搜索栏里粘贴了 YouTube 视频地址：直接解析为单条视频（优先于关键词/频道）
    ref = parse_video_ref(keyword)
    if ref:
        return fetch_video_entry(ref, proxy, cookies_file, cookies_from_browser, on_log)
    # 2) 填了限定频道：在该频道内搜索
    if str(channel or "").strip():
        return search_channel_videos(keyword, channel, limit, date_text, proxy,
                                     cookies_file, cookies_from_browser, on_log)
    sp, sp_desc = date_to_sp(date_text)
    dateafter, datebefore, date_desc = parse_date_filter(date_text)
    filter_desc = sp_desc or date_desc
    if on_log:
        on_log("搜索关键词: %s | 数量上限: %d | 时间过滤: %s" % (keyword, limit, filter_desc))

    # 统一走 YouTube 搜索结果页 + 可选 sp 参数，flat 快速模式：
    # 稳定、不依赖登录，也不会被浏览器 Cookie 读取失败或视频详情风控影响。
    if sp:
        q = urllib.parse.quote_plus(keyword)
        query = "https://www.youtube.com/results?search_query=%s&sp=%s" % (q, sp)
    else:
        query = "https://www.youtube.com/results?search_query=%s" % urllib.parse.quote_plus(keyword)
        if dateafter or datebefore:
            if on_log:
                on_log("自定义日期区间无法由 YouTube 服务端直接过滤（预设支持 今天/本周/本月/今年），"
                       "本次按全部时间搜索，结果未应用该日期区间")

    has_cookie = bool((cookies_file and os.path.isfile(cookies_file)) or cookies_from_browser)
    if on_log:
        if has_cookie:
            on_log("提示：搜索使用快速搜索模式（无需登录）；浏览器/ Cookie 设置仅用于下载和查询清晰度")
        on_log("正在请求 YouTube 搜索页...")

    opts = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "extract_flat": True,
        "playlistend": limit + 10,   # 多取一些，过滤掉频道/播放列表条目后仍够 limit 条
        "socket_timeout": 15,
        "retries": 1,
        # android 客户端可降低数据中心 IP 触发 bot 验证的概率
        "extractor_args": {"youtube": {"player_client": ["android"]}},
    }
    if proxy:
        opts["proxy"] = proxy
    # 注意：搜索不传 cookiefile / cookiesfrombrowser。
    # 快速搜索本身不需要登录，传入浏览器 Cookie 反而可能因读取失败/格式问题导致 0 结果。

    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(query, download=False)
    except Exception as e:
        msg = str(e).strip() or type(e).__name__
        if on_log:
            on_log("搜索请求失败: %s" % msg[:200])
        raise RuntimeError(friendly_error(e)) from e

    entries = (info or {}).get("entries") or []
    if on_log:
        on_log("搜索页返回 %d 条，正在过滤/整理..." % len(entries))

    results = []
    for e in entries:
        if not e:
            continue
        # 过滤掉搜索结果里混入的频道 / 播放列表条目（它们无时长、标题常等于频道名）
        ie_key = str(e.get("ie_key") or "")
        url_lower = str(e.get("url") or e.get("webpage_url") or "").lower()
        if ie_key == "YoutubeTab":
            continue
        if ("/channel/" in url_lower or "/playlist?list=" in url_lower
                or "/@" in url_lower or "/c/" in url_lower or "/user/" in url_lower):
            continue
        raw = str(e.get("upload_date") or "")
        if dateafter and raw and raw < dateafter:
            continue
        if datebefore and raw and raw > datebefore:
            continue
        vid = e.get("id") or ""
        date_txt = _fmt_date(raw)
        # 说明上传时间为何不显示（快速搜索模式下 YouTube 不返回该字段）
        if raw:
            date_status = "ok"
        else:
            date_status = "quick_mode"   # 快速搜索模式不返回 upload_date，属平台限制
        results.append({
            "id": vid,
            "title": e.get("title") or "(无标题)",
            "channel": e.get("channel") or e.get("uploader") or "-",
            "upload_date": date_txt if date_txt != "-" else "—",
            "upload_date_raw": raw,
            "date_status": date_status,
            "duration": _fmt_duration(e.get("duration")),
            "duration_sec": _safe_int(e.get("duration")),
            "view_count": _safe_int(e.get("view_count")),
            "url": e.get("webpage_url") or ("https://www.youtube.com/watch?v=" + vid),
            "description": e.get("description") or "",
        })
        if len(results) >= limit:
            break

    if on_log:
        if results:
            on_log("搜索完成，符合条件 %d 条" % len(results))
        else:
            on_log("搜索完成，但没有符合条件的视频：请检查关键词是否太生僻、时间过滤器是否过窄，"
                   "或代理出口是否被 YouTube 临时限制（可切换代理节点后重试）")
    return results


def _fmt_size(num):
    """字节数转可读文本。"""
    if not num or num <= 0:
        return "未知"
    for unit in ("B", "KB", "MB", "GB"):
        if num < 1024 or unit == "GB":
            return "%.1f %s" % (num, unit)
        num /= 1024.0


def probe_formats(url, proxy=None, cookies_file=None, cookies_from_browser=None,
                  on_log=None):
    """查询视频可用清晰度及各格式的预估大小。

    返回 dict:
      formats: [{format_id, height, fps, ext, size_bytes, size_text, note, has_audio}, ...]
      subs: {语言代码: 说明}  可用字幕
      title, duration
    YouTube 的 filesize 通常不返回，用 filesize_approx 或按码率*时长估算。
    """
    if on_log:
        on_log("网络方式: %s" % (("代理 " + proxy) if proxy else "直连"))
        _log_cookie_source(cookies_file, cookies_from_browser, on_log)
        on_log("JS 求解运行时: %s" % _js_runtime_desc())
        on_log("正在读取视频信息（需访问 YouTube，可能需要 Cookie）...")
    opts = {
        "quiet": True, "no_warnings": True, "skip_download": True,
        "noplaylist": True, "socket_timeout": 15, "retries": 1,
        "extractor_retries": 2,
    }
    if proxy:
        opts["proxy"] = proxy
    _auth_opts(opts, cookies_file, cookies_from_browser)
    # 不强制 player_client：使用 yt-dlp 默认客户端（内置 EJS 求解后能拿到 1080p 全量格式）
    _js_runtime_opts(opts)

    info = None
    last_err = None
    for attempt in range(1, 3):
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                if attempt == 1:
                    _log_cookie_status(ydl, on_log)
                info = ydl.extract_info(url, download=False)
            last_err = None
            break
        except Exception as e:
            last_err = e
            low = str(e).lower()
            proxy_bad = ("unable to connect to proxy" in low or "proxyerror" in low
                         or "10061" in low or "cannot connect to proxy" in low)
            retryable = (not proxy_bad) and any(k in low for k in (
                "connection reset", "10054", "connection aborted", "unable to download api page",
                "remotedisconnected", "timed out", "timeout", "incomplete read",
            ))
            if attempt < 2 and retryable:
                if on_log:
                    on_log("读取视频信息连接中断，2 秒后重试...")
                time.sleep(2)
                continue
            raise RuntimeError(friendly_error(e)) from e
    if last_err is not None:
        raise RuntimeError(friendly_error(last_err))
    if on_log:
        on_log("视频信息已读取，正在解析画质列表...")

    duration = _safe_int(info.get("duration"))
    formats = []
    seen = {}
    for f in (info.get("formats") or []):
        if f.get("vcodec") in (None, "none"):
            continue
        height = int(f.get("height") or 0)
        if height < 144:
            continue
        fps = int(f.get("fps") or 0)
        ext = f.get("ext") or ""
        size = f.get("filesize") or f.get("filesize_approx") or 0
        if not size:
            tbr = f.get("tbr") or f.get("vbr") or 0
            if tbr and duration:
                size = int(tbr * 1000 * duration / 8)   # kbps -> bytes
        has_audio = f.get("acodec") not in (None, "none")
        key = "%dp%d_%s_%s" % (height, fps, ext, has_audio)
        if key in seen:
            continue
        seen[key] = True
        note = f.get("format_note") or ""
        formats.append({
            "format_id": f.get("format_id"),
            "height": height,
            "fps": fps,
            "ext": ext,
            "size_bytes": size,
            "size_text": _fmt_size(size),
            "note": note,
            "has_audio": has_audio,
        })
    formats.sort(key=lambda x: (-x["height"], -x["fps"], x["ext"]))

    subs = {}
    for lang in (info.get("subtitles") or {}):
        subs[lang] = "人工"
    for lang in (info.get("automatic_captions") or {}):
        if lang not in subs:
            subs[lang] = "自动"

    if on_log:
        on_log("查询到 %d 个画质版本, %d 种字幕" % (len(formats), len(subs)))
    return {
        "title": info.get("title", ""),
        "duration": duration,
        "formats": formats,
        "subs": subs,
    }


# 清晰度 -> yt-dlp format 选择器
QUALITY_FORMATS = {
    "best":    "bv*+ba/b",
    "1080p":   "bv*[height<=1080]+ba/b[height<=1080]/best",
    "720p":    "bv*[height<=720]+ba/b[height<=720]/best",
    "480p":    "bv*[height<=480]+ba/b[height<=480]/best",
    "360p":    "bv*[height<=360]+ba/b[height<=360]/best",
    "240p":    "bv*[height<=240]+ba/b[height<=240]/best",
    "audio":   "ba/b",
}

QUALITY_LABELS = {
    "best": "最高画质", "1080p": "1080p", "720p": "720p", "480p": "480p",
    "360p": "360p", "240p": "240p", "audio": "仅音频",
}


def format_label(f):
    """把查询到的一条格式信息转成界面/日志标签，如 '1080p 60 273.7 MB mp4 仅视频'。"""
    f = f or {}
    fps = f.get("fps") or 0
    parts = ["%dp" % (f.get("height") or 0)]
    if fps:
        parts.append(str(fps))
    parts.append(str(f.get("size_text") or "大小未知"))
    if f.get("ext"):
        parts.append(str(f.get("ext")))
    parts.append("含音频" if f.get("has_audio") else "仅视频")
    return " ".join(parts)


def resolve_video_format(v, default_quality="best"):
    """解析一个视频行要用的下载格式，返回 (format_selector 或 None, quality_key, 描述)。

    - 行里有「已查询到的格式列表 formats」且用户在下拉里选了某个具体格式：
        仅视频格式 -> '<format_id>+ba/<format_id>'（自动合并最佳音频）
        含音频格式 -> '<format_id>'
        '__audio__' -> 仅音频（ba/b）
    - 否则使用默认清晰度 default_quality（未查询过/未单独选择时默认 best 最高画质）。
    """
    fid = str((v or {}).get("selected_fmt_id") or "")
    if fid == "__audio__":
        return None, "audio", QUALITY_LABELS["audio"]
    if fid:
        for f in ((v or {}).get("formats") or []):
            if str(f.get("format_id") or "") == fid:
                if f.get("has_audio"):
                    sel = fid
                else:
                    sel = "%s+ba/%s" % (fid, fid)
                return sel, (default_quality or "best"), format_label(f)
    q = default_quality if default_quality in QUALITY_FORMATS else "best"
    return None, q, QUALITY_LABELS.get(q, q)


def pick_subtitle_langs(info, subtitle_mode):
    """根据可用字幕列表，挑出优先级最高的 1~2 种语言（最多 1 中文 + 1 英文）。

    只挑少数语言，避免像之前那样对 150+ 种语言逐个发请求：任意一次网络抖动
    都会导致整个视频下载任务被判失败。
    """
    manual = info.get("subtitles") or {}
    auto = info.get("automatic_captions") or {}
    available = [k for k in manual] + [k for k in auto if k not in manual]
    low_map = {}
    for a in available:
        low_map.setdefault(a.lower().replace("_", "-"), a)

    def pick(cands):
        for c in cands:
            if c in available:
                return c
        for c in cands:
            hit = low_map.get(c.lower().replace("_", "-"))
            if hit:
                return hit
        return None

    zh_cands = ZH_LANGS + ["zh-hans", "zh-cn", "zh", "zh-hant", "zh-tw", "zh-hk"]
    en_cands = EN_LANGS + ["en", "en-us", "en-gb"]
    zh = pick(zh_cands)
    en = pick(en_cands)
    out = []
    if subtitle_mode == "zh":
        for c in (zh, en):          # 中文优先，没有则英文
            if c and c not in out:
                out.append(c)
    elif subtitle_mode == "en":
        if en:
            out.append(en)
    else:                            # bilingual：中英双语都取，缺一自动只下有的
        for c in (zh, en):
            if c and c not in out:
                out.append(c)
    return out


def download_video(url, dest_dir, filename=None, proxy=None, cookies_file=None,
                   cookies_from_browser=None, on_progress=None, on_log=None,
                   ffmpeg_path=None, quality="best", subtitle_mode="none",
                   title_hint=None, format_selector=None, max_attempts=5):
    """下载单个视频，返回本地文件路径等元数据。

    quality: best/1080p/720p/480p/360p/240p/audio
    format_selector: 指定 yt-dlp 格式选择器（来自「查询清晰度」的某个具体格式），
                     传入时优先于 quality（如 '137+ba/137' 或 '18'）。
    subtitle_mode: none/bilingual/zh/en  （bilingual=中英双语优先）
    max_attempts: 网络中断/超时等可重试错误的自动重试总次数（默认 5，范围 1~10）。
    """
    ensure_dir(dest_dir)
    ffmpeg_path = ffmpeg_path or vendor_ffmpeg()
    ffmpeg_dir = os.path.dirname(ffmpeg_path) if os.path.isfile(ffmpeg_path) else None

    base = filename or "%(title)s [%(id)s]"
    base = re.sub(r'[\\/:*?"<>|]', "_", base).strip() or "%(title)s"
    outtmpl = os.path.join(dest_dir, base + ".%(ext)s")

    fmt = format_selector or QUALITY_FORMATS.get(quality, QUALITY_FORMATS["best"])
    opts = {
        "format": fmt,
        "merge_output_format": "mp4",
        "outtmpl": outtmpl,
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "ignoreerrors": False,
        "socket_timeout": 30,
        "retries": 3,
        "fragment_retries": 5,
        "extractor_retries": 1,
        "ffmpeg_location": ffmpeg_dir,
        "concurrent_fragment_downloads": 4,
    }
    # 关键：下载必须使用界面设置的代理与 Cookie（否则直连 YouTube 会被重置连接）
    if proxy:
        opts["proxy"] = proxy
    _auth_opts(opts, cookies_file, cookies_from_browser)
    # 不强制 player_client：yt-dlp 默认客户端配合内置 EJS 能拿到 1080p 全量格式；
    # 必须配置 JS 运行时，否则 YouTube 只返回缩略图（表现为 Requested format is not available）。
    _js_runtime_opts(opts)

    # 字幕设置：视频本体与字幕分开下载（字幕失败不影响视频保存）
    want_subs = subtitle_mode and subtitle_mode != "none"
    sub_files = []

    state = {"last": -1}

    def hook(d):
        st = d.get("status")
        if st == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
            done = d.get("downloaded_bytes") or 0
            pct = int(done * 100 / total) if total else -1
            speed = d.get("speed") or 0
            eta = d.get("eta") or 0
            if pct != state["last"] and on_progress:
                state["last"] = pct
                on_progress(pct, "%s | %.1f MB/s | 剩余 %ss" % (
                    d.get("_percent_str", "").strip(),
                    speed / 1024 / 1024 if speed else 0,
                    eta,
                ))
        elif st == "finished" and on_progress:
            on_progress(100, "下载完成，正在合并/转封装...")

    opts["progress_hooks"] = [hook]

    if on_log:
        on_log("网络方式: %s" % (("代理 " + proxy) if proxy else "直连"))
        _log_cookie_source(cookies_file, cookies_from_browser, on_log)
        on_log("JS 求解运行时: %s" % _js_runtime_desc())
        on_log("下载中断自动重试次数: %d 次" % max_attempts)
        if format_selector:
            on_log("下载格式: 指定格式（选择器 %s）" % fmt)
        else:
            on_log("下载格式: %s（选择器 %s）" % (QUALITY_LABELS.get(quality, quality), fmt))
        if title_hint:
            on_log("开始下载: 《%s》 (%s)" % (title_hint, url))
        else:
            on_log("开始下载: %s" % url)

    info = None
    final_path = ""
    last_err = None
    for attempt in range(1, max_attempts + 1):
        sub_files = []
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                if attempt == 1:
                    _log_cookie_status(ydl, on_log)
                info = ydl.extract_info(url, download=True)
                final_path = ydl.prepare_filename(info)
            last_err = None
            break
        except Exception as e:
            last_err = e
            low = str(e).lower()
            proxy_bad = ("unable to connect to proxy" in low or "proxyerror" in low
                         or "10061" in low or "cannot connect to proxy" in low)
            retryable = (not proxy_bad) and any(k in low for k in (
                "connection reset", "10054", "connection aborted", "unable to download api page",
                "remotedisconnected", "timed out", "timeout", "incomplete read",
                "needs to be reloaded", "page needs to be reloaded",
                "temporarily unavailable", "http error 503", "http error 429",
            ))
            if attempt < max_attempts and retryable:
                wait = 2 * attempt
                if on_log:
                    on_log("下载中断（%s），%d 秒后自动重试（第 %d/%d 次）..." % (
                        str(e).replace("\n", " ")[:140], wait, attempt + 1, max_attempts))
                time.sleep(wait)
                state["last"] = -1
                continue
            raise RuntimeError(friendly_error(e)) from e
    if last_err is not None:
        raise RuntimeError(friendly_error(last_err))

    # prepare_filename 可能给出 .mp4 之外的中间名，做一次回退查找
    if not os.path.isfile(final_path):
        root, _ = os.path.splitext(final_path)
        for ext in (".mp4", ".mkv", ".webm", ".flv", ".mp3", ".m4a"):
            if os.path.isfile(root + ext):
                final_path = root + ext
                break

    # ---- 字幕单独下载（失败不影响已下载的视频）----
    if want_subs:
        try:
            langs = pick_subtitle_langs(info, subtitle_mode)
            if langs:
                if on_log:
                    on_log("正在单独下载字幕: %s ..." % ", ".join(langs))
                sub_opts = {
                    "skip_download": True,
                    "writesubtitles": True,
                    "writeautomaticsub": True,
                    "subtitleslangs": langs,
                    "subtitlesformat": "vtt/best",
                    "outtmpl": outtmpl,
                    "quiet": True,
                    "no_warnings": True,
                    "noplaylist": True,
                    "socket_timeout": 20,
                    "retries": 1,
                    "ffmpeg_location": ffmpeg_dir,
                }
                if proxy:
                    sub_opts["proxy"] = proxy
                _auth_opts(sub_opts, cookies_file, cookies_from_browser)
                _js_runtime_opts(sub_opts)
                # 每种语言单独下载、单独重试：一种失败不影响另一种，也不会因某语言
                # 临时 TLS 抖动把已经拿到的字幕丢掉
                for lang in langs:
                    per_opts = dict(sub_opts)
                    per_opts["subtitleslangs"] = [lang]
                    sub_attempts = 3
                    for sub_attempt in range(1, sub_attempts + 1):
                        try:
                            with yt_dlp.YoutubeDL(per_opts) as ydl2:
                                ydl2.extract_info(url, download=True)
                            break
                        except Exception as e:
                            emsg = str(e).replace("\n", " ")[:120]
                            if sub_attempt < sub_attempts:
                                if on_log:
                                    on_log("字幕 %s 下载失败（第 %d/%d 次），2 秒后重试..." % (
                                        lang, sub_attempt, sub_attempts))
                                time.sleep(2)
                            elif on_log:
                                on_log("字幕 %s 下载失败（视频已保存，不影响）" % lang)
                d = os.path.dirname(final_path)
                stem = os.path.splitext(os.path.basename(final_path))[0]
                for name in os.listdir(d):
                    if name.startswith(stem) and name.lower().endswith((".vtt", ".srt", ".ass", ".json3")):
                        full = os.path.join(d, name)
                        if full not in sub_files:
                            sub_files.append(full)
            elif on_log:
                on_log("该视频没有中/英字幕")
        except Exception as e:
            if on_log:
                on_log("字幕处理异常（视频已保存，不影响）: %s" % str(e)[:140])

    # 处理字幕 -> 最终 SRT
    subtitle_path, subtitle_desc = None, ""
    if want_subs and sub_files:
        srt_stem = os.path.splitext(final_path)[0]
        subtitle_path, subtitle_desc = process_subtitle_files(sub_files, srt_stem, subtitle_mode)
        if on_log and subtitle_path:
            on_log("字幕已保存(%s): %s" % (subtitle_desc, os.path.basename(subtitle_path)))
        elif on_log:
            on_log("未找到可用字幕")
    elif want_subs and on_log:
        on_log("该视频无可用字幕")

    if on_log:
        on_log("下载完成: %s" % os.path.basename(final_path))
    return {
        "path": final_path,
        "title": info.get("title", ""),
        "id": info.get("id", ""),
        "url": url,
        "size": os.path.getsize(final_path) if os.path.isfile(final_path) else 0,
        "quality": quality,
        "subtitle_path": subtitle_path,
        "subtitle_desc": subtitle_desc,
    }
