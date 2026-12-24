# -*- coding: utf-8 -*-
"""B站投稿客户端。

说明：B站「开放平台」的视频投稿 API（ARC_BASE）目前仅对企业/机构开放，
个人开发者无法申请。因此本模块使用个人用户可行的方案：
    浏览器 Cookie（SESSDATA + bili_jct 等） -> 网页端投稿接口
这是 biliup 等开源工具普遍采用的方案。

主要流程：
  1. login_by_cookie  -> 校验 Cookie 是否有效、获取用户名
  2. upload_video     -> preupload 选线路 -> UPOS 分片上传 -> 合并
  3. upload_cover     -> 封面上传（base64，16:10）
  4. submit           -> 投稿（标题/简介/标签/分区/定时发布/转载来源）
"""
import os
import re
import json
import time
import math
import base64
from io import BytesIO
from urllib.parse import parse_qsl

import requests
from PIL import Image

from .subtitle import (
    SUBTITLE_LAN_DOCS, parse_subtitle_text, read_text_auto, detect_subtitle_lan,
)

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36")

# 常用分区（tid），完整列表见 https://github.com/biliup/biliup/wiki
COMMON_TIDS = [
    (171, "游戏 / 电子竞技"),
    (172, "游戏 / 单机游戏"),
    (173, "游戏 / 手机游戏"),
    (174, "游戏 / 网络游戏"),
    (176, "游戏 / GMV"),
    (177, "游戏 / 音游"),
    (179, "游戏 / 游戏赛事"),
    (122, "游戏 / 野生技能协会"),
    (188, "科技 / 数码"),
    (95,  "科技 / 数码-综合"),
    (36,  "知识 / 科学科普"),
    (201, "知识 / 科学科普-综合"),
    (21,  "生活 / 日常"),
    (160, "生活 / 生活兴趣"),
    (138, "搞笑 / 搞笑"),
    (129, "动画 / 动画杂谈"),
    (137, "音乐 / 音乐综合"),
    (223, "汽车 / 赛车"),
    (234, "运动 / 运动综合"),
]

# 预定义上传线路
UPOS_LINES = {
    "AUTO": None,
    "bda2": {"os": "upos", "query": "upcdn=bda2&probe_version=20221109", "probe_url": "//upos-sz-upcdnbda2.bilivideo.com/OK"},
    "ws":   {"os": "upos", "query": "upcdn=ws&probe_version=20221109",   "probe_url": "//upos-sz-upcdnws.bilivideo.com/OK"},
    "qn":   {"os": "upos", "query": "upcdn=qn&probe_version=20221109",   "probe_url": "//upos-sz-upcdnqn.bilivideo.com/OK"},
}


def build_upos_upload_url(endpoint, upos_uri):
    """根据 preupload 返回值拼出 UPOS 上传根地址，兼容新旧两种返回格式。

    旧格式：endpoint="upos-sz-upcdnbda2.bilivideo.com", upos_uri="upos://ugcboss/xxx.mp4"
            -> https://upos-sz-upcdnbda2.bilivideo.com/ugcboss/xxx.mp4
    新格式：endpoint="", upos_uri="upos:///e17962d5cstx.esheep.com/ugcever/xxx.mp4"
            （主机名在 upos_uri 的路径第一段里）
            -> https://e17962d5cstx.esheep.com/ugcever/xxx.mp4
    返回空字符串表示无法解析。
    """
    path = re.sub(r"^upos:(?://)?", "", str(upos_uri or "").strip()).lstrip("/")
    ep = str(endpoint or "").strip()
    ep = re.sub(r"^https?://", "", ep).strip("/")
    if ep:
        # 若 upos_uri 路径里也带了同一个主机名，去掉避免拼成 host/host/...
        if path.lower().startswith(ep.lower() + "/"):
            path = path[len(ep) + 1:]
        return "https://%s/%s" % (ep, path) if path else ""
    if "/" in path:
        host, rest = path.split("/", 1)
        if host and "." in host:
            return "https://%s/%s" % (host, rest)
    return ""


class BiliError(Exception):
    pass


def parse_cookie(text):
    """把粘贴的 Cookie 字符串解析为 dict。"""
    if isinstance(text, dict):
        return dict(text)
    cookies = {}
    for part in re.split(r"[;\n]", str(text or "")):
        part = part.strip()
        if "=" not in part:
            continue
        k, v = part.split("=", 1)
        k, v = k.strip(), v.strip()
        if k:
            cookies[k] = v
    return cookies


class BiliClient:
    def __init__(self, cookie_text="", line="AUTO", proxy=None, on_log=None):
        self.cookies = parse_cookie(cookie_text)
        self.csrf = self.cookies.get("bili_jct", "")
        self.line = line or "AUTO"
        self.on_log = on_log or (lambda m: None)
        self.session = requests.Session()
        self.session.headers.update({
            "User-Agent": UA,
            "Referer": "https://member.bilibili.com/",
            "Accept": "application/json, text/plain, */*",
        })
        # B站接口 / 视频分片上传一律直连：国内直连即可，走 YouTube 代理反而容易 500/超时。
        # 参数 proxy 保留仅为兼容旧调用，不再使用；同时关闭环境变量代理（trust_env=False）。
        self.session.trust_env = False
        self.session.proxies.clear()
        if self.cookies:
            requests.utils.add_dict_to_cookiejar(self.session.cookies, self.cookies)

    def _log(self, msg):
        self.on_log(msg)

    # ---------- 登录 ----------
    def verify_login(self):
        """校验 Cookie，返回 (ok, 用户名, 说明)。"""
        if not self.cookies.get("SESSDATA"):
            return False, "", "缺少 SESSDATA，请粘贴完整 Cookie"
        if not self.csrf:
            return False, "", "缺少 bili_jct（CSRF Token），请粘贴完整 Cookie"
        try:
            r = self.session.get("https://api.bilibili.com/x/web-interface/nav", timeout=15)
            data = r.json()
        except Exception as e:
            return False, "", "网络错误: %s" % e
        if data.get("code") != 0:
            return False, "", "Cookie 无效: %s" % data.get("message")
        d = data.get("data") or {}
        if not d.get("isLogin"):
            return False, "", "未登录（Cookie 已过期）"
        return True, d.get("uname", ""), "已登录: %s (UID %s)" % (d.get("uname"), d.get("mid"))

    # ---------- 线路探测 ----------
    def _detect_line(self):
        if self.line in UPOS_LINES and UPOS_LINES[self.line]:
            return UPOS_LINES[self.line]
        try:
            ret = self.session.get("https://member.bilibili.com/preupload?r=probe", timeout=10).json()
            best, best_cost = ret["lines"][0], 1e9
            for ln in ret.get("lines", []):
                url = ln.get("probe_url", "")
                if url.startswith("//"):
                    url = "https:" + url
                try:
                    t = time.perf_counter()
                    self.session.request(ln.get("probe_method", "GET"), url, timeout=8)
                    cost = time.perf_counter() - t
                except Exception:
                    continue
                if cost < best_cost:
                    best_cost, best = cost, ln
            self._log("自动选择上传线路: %s (%.0fms)" % (best.get("os"), best_cost * 1000))
            return {"os": best.get("os", "upos"), "query": best.get("query", ""),
                    "probe_url": best.get("probe_url", "")}
        except Exception as e:
            self._log("线路探测失败，回退 bda2: %s" % e)
            return UPOS_LINES["bda2"]

    # ---------- 视频上传 ----------
    def upload_video(self, filepath, on_progress=None, threads=1):
        """上传本地视频，返回投稿所需的 filename 信息 dict。

        分片固定按顺序逐片上传（单路）：实测同时对 CDN 发 3 个 10MB 分片会被限速，
        全部在 15 秒写入超时；单路 10MB 约 1.8 秒、整段 18 片约 33 秒即可完成。
        threads 参数仅为兼容旧调用保留，不再并发上传。
        """
        if not os.path.isfile(filepath):
            raise BiliError("文件不存在: %s" % filepath)
        total_size = os.path.getsize(filepath)
        fname = os.path.basename(filepath)
        self._log("上传网络方式: 直连（B站接口与分片上传不使用代理）")
        line = self._detect_line()

        query = {
            "r": line["os"] if line["os"] != "cos-internal" else "cos",
            "profile": "ugcupos/bup" if line["os"] == "upos" else "ugcupos/bupfetch",
            "ssl": 0,
            "version": "2.8.12",
            "build": 2081200,
            "name": fname,
            "size": total_size,
        }
        url_pre = "https://member.bilibili.com/preupload"
        if line.get("query"):
            url_pre += "?" + line["query"]
        self._log("获取上传凭证: %s (%d 字节)" % (fname, total_size))
        ret = self.session.get(url_pre, params=query, timeout=20).json()
        if "endpoint" not in ret or "upos_uri" not in ret:
            raise BiliError("preupload 失败: %s" % ret)

        if line["os"] != "upos":
            raise BiliError("当前线路 %s 暂不支持，请在设置中选择 upos 线路（bda2/ws/qn）" % line["os"])

        endpoint = ret.get("endpoint", "")
        raw_upos_uri = ret.get("upos_uri", "")
        upload_url = build_upos_upload_url(endpoint, raw_upos_uri)
        if not upload_url:
            raise BiliError("无法解析上传地址（preupload 返回异常）: endpoint=%r upos_uri=%r" % (
                endpoint, raw_upos_uri))
        self._log("上传地址: %s" % (upload_url.split("/")[2] if "://" in upload_url else upload_url))
        headers = {"X-Upos-Auth": ret.get("auth", "")}
        # 新版 preupload 还会给 put_query（如 os=upos&profile=ugcupos/bup），带上更兼容
        put_extra = dict(parse_qsl(ret.get("put_query") or ""))
        params = {"uploads": "", "output": "json"}
        params.update(put_extra)
        r = self.session.post(upload_url, params=params, headers=headers, timeout=20).json()
        upload_id = r.get("upload_id")
        if not upload_id:
            raise BiliError("初始化上传失败: %s" % r)

        chunk_size = int(ret.get("chunk_size") or 6 * 1024 * 1024)
        chunks = math.ceil(total_size / chunk_size)
        biz_id = ret.get("biz_id")
        self._log("分片上传: %d 片 x %d MB（顺序上传：实测并发多片会被B站CDN限速，写入超过15秒即超时失败）"
                  % (chunks, chunk_size // 1024 // 1024))

        done_bytes = 0
        done_parts = 0
        parts = [None] * chunks
        retry_codes = (408, 425, 429, 500, 502, 503, 504)
        max_attempts = 4          # 首次 + 3 次重试

        for idx in range(chunks):
            start = idx * chunk_size
            with open(filepath, "rb") as f:
                f.seek(start)
                data = f.read(chunk_size)
            if not data:
                raise BiliError("读取分片 %d/%d 失败：文件提前结束" % (idx + 1, chunks))
            p = {
                "partNumber": idx + 1,
                "uploadId": upload_id,
                "chunk": idx,
                "start": start,
                "end": start + len(data),
                "size": len(data),
                "total": total_size,
            }
            p.update(put_extra)
            for attempt in range(1, max_attempts + 1):
                try:
                    # 单路顺序上传时 read 超时给足余量；write 阶段跟随 connect 超时（30 秒）
                    resp = self.session.put(upload_url, params=p, data=data,
                                            headers=headers, timeout=(30, 300))
                    if resp.status_code >= 400:
                        snippet = (resp.text or "").strip().replace("\n", " ")[:160]
                        raise requests.HTTPError(
                            "HTTP %d %s" % (resp.status_code, snippet),
                            response=resp)
                    break
                except requests.RequestException as e:
                    resp = getattr(e, "response", None)
                    code = getattr(resp, "status_code", None)
                    retryable = code is None or code in retry_codes
                    if (not retryable) or attempt >= max_attempts:
                        msg = "分片 %d/%d 上传失败" % (idx + 1, chunks)
                        if attempt > 1:
                            msg += "（已尝试 %d 次）" % attempt
                        raise BiliError("%s: %s" % (msg, e))
                    wait = min(2 ** attempt, 8)
                    self._log("分片 %d/%d 第 %d 次上传失败（%s），%d 秒后自动重试..."
                              % (idx + 1, chunks, attempt, e, wait))
                    time.sleep(wait)
            parts[idx] = {"partNumber": idx + 1, "eTag": "etag"}
            done_bytes += len(data)
            done_parts += 1
            if on_progress:
                on_progress(int(done_bytes * 100 / total_size),
                            "已上传 %d/%d 片" % (done_parts, chunks))

        if any(p is None for p in parts):
            raise BiliError("存在未成功上传的分片")

        complete_params = {
            "name": fname, "uploadId": upload_id, "biz_id": biz_id,
            "output": "json", "profile": "ugcupos/bup",
        }
        for k, v in put_extra.items():
            complete_params.setdefault(k, v)
        r = self.session.post(upload_url, params=complete_params,
                              json={"parts": parts}, headers=headers, timeout=30).json()
        if r.get("OK") != 1:
            raise BiliError("合并分片失败: %s" % r)

        part_info = {
            "title": os.path.splitext(fname)[0][:80],
            "filename": os.path.splitext(os.path.basename(raw_upos_uri))[0],
            "desc": "",
        }
        self._log("视频上传完成: %s" % part_info["filename"])
        return part_info

    # ---------- 封面上传 ----------
    def upload_cover(self, image_path):
        if not image_path or not os.path.isfile(image_path):
            return ""
        with Image.open(image_path) as im:
            im = im.convert("RGB")
            w, h = im.size
            if w / h > 1.6:
                delta = w - h * 1.6
                im = im.crop((int(delta / 2), 0, int(w - delta / 2), h))
            else:
                delta = h - w * 10 / 16
                im = im.crop((0, int(delta / 2), w, int(h - delta / 2)))
            buf = BytesIO()
            im.save(buf, format="JPEG", quality=90)
        data = {"cover": b"data:image/jpeg;base64," + base64.b64encode(buf.getvalue()),
                "csrf": self.csrf}
        r = self.session.post("https://member.bilibili.com/x/vu/web/cover/up",
                              data=data, timeout=60).json()
        if not r.get("data"):
            raise BiliError("封面上传失败: %s" % r)
        self._log("封面上传完成")
        return r["data"]["url"].replace("http:", "")

    # ---------- 字幕上传（可选，整份 SRT 作为一条轨道） ----------
    SUBTITLE_STATUS_TEXT = {
        1: "待提交", 2: "平台审核中", 3: "审核不通过", 4: "已删除",
        5: "已发布", 6: "平台审核中", 7: "平台审核中", 8: "审核不通过", 9: "已删除",
    }

    def _get_subtitle_target(self, bvid):
        """按 BV 号取稿件 aid / 第一个分P的 cid / 稿件状态描述 / state / 定时发布时间 dtime。"""
        try:
            r = self.session.get("https://member.bilibili.com/x/vupre/web/archive/view",
                                 params={"bvid": bvid}, timeout=20)
            data = r.json()
        except Exception as e:
            raise BiliError("查询稿件信息失败: %s" % e)
        if data.get("code") != 0:
            raise BiliError("查询稿件信息失败: %s（code %s）" % (data.get("message"), data.get("code")))
        d = data.get("data") or {}
        archive = d.get("archive") or {}
        videos = d.get("videos") or []
        if not videos:
            raise BiliError("稿件没有可用的分P信息")
        aid = int(videos[0].get("aid") or archive.get("aid") or 0)
        cid = int(videos[0].get("cid") or 0)
        if not aid or not cid:
            raise BiliError("稿件缺少 aid/cid，无法上传字幕")
        try:
            state = int(archive.get("state") or 0)
        except Exception:
            state = 0
        try:
            dtime = int(archive.get("dtime") or 0)
        except Exception:
            dtime = 0
        return aid, cid, (archive.get("state_desc") or ""), state, dtime

    def archive_state(self, bvid):
        """轻量查询稿件状态，返回 (state, state_desc, aid, cid, dtime)。

        注意顺序与 _get_subtitle_target 不同：这里把 state 放第一位，方便轮询逻辑判断。
        常见 state：0=开放浏览；-40=通过审核，等待发布（定时发布）；-30=审核中 等。
        """
        aid, cid, state_desc, state, dtime = self._get_subtitle_target(bvid)
        return state, state_desc, aid, cid, dtime

    def video_pubdate(self, bvid):
        """按 BV 号查询 B站实际发布时间（Unix 秒）；稿件未公开或查询失败返回 0。

        用于实时发布视频：投稿成功时 B站 submit 不返回发布时间，审核通过后
        公开接口 data.pubdate 才是真实的发布时间，拿到后回填永久记录 meta。
        """
        if not bvid:
            return 0
        try:
            r = self.session.get("https://api.bilibili.com/x/web-interface/view",
                                 params={"bvid": bvid}, timeout=15).json()
            if r.get("code") == 0:
                return int((r.get("data") or {}).get("pubdate") or 0)
        except Exception as e:
            self._log("查询稿件发布时间失败: %s" % e)
        return 0

    @staticmethod
    def is_scheduled_waiting(state, state_desc=""):
        """稿件已过审但处于定时发布等待期（实测 state=-40，state_desc='通过审核，等待发布'）。"""
        desc = state_desc or ""
        return state == -40 or ("等待发布" in desc) or ("定时" in desc and "不" not in desc)

    @staticmethod
    def format_ts(ts):
        """时间戳转本地时间文本，失败返回空串。"""
        try:
            ts = int(ts or 0)
            if ts <= 0:
                return ""
            return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts))
        except Exception:
            return ""

    def _get_subtitle_state(self, cid, aid, lan):
        """查询某语言轨道最新一条字幕记录，返回 (status, subtitle_id)；没有则 (None, None)。"""
        try:
            r = self.session.get("https://api.bilibili.com/x/v2/dm/subtitle/lan/search/cid",
                                 params={"oid": cid, "type": 1, "aid": aid}, timeout=20)
            d = (r.json().get("data") or {})
        except Exception:
            return None, None
        for item in d.get("lans") or []:
            if item.get("lan") != lan:
                continue
            subs = [x for x in (item.get("subtitles") or []) if x.get("id")]
            if subs:
                # id 随时间递增，取最大即本次最新提交的记录
                latest = max(subs, key=lambda x: int(x.get("id") or 0))
                return latest.get("status"), latest.get("id")
            sub = item.get("subtitle") or {}
            if sub.get("id"):
                return sub.get("status"), sub.get("id")
        return None, None

    def upload_subtitle(self, bvid, srt_path, lan=""):
        """把 SRT 作为一条外挂字幕轨道上传到已投稿的视频（整份 SRT = 一条轨道）。

        实测流程（2026-12）：
          1) GET  member.bilibili.com/x/vupre/web/archive/view?bvid= -> aid / cid / 稿件状态
          2) POST api.bilibili.com/x/upload/web/image（bucket=subtitle）-> 字幕文件地址
          3) POST api.bilibili.com/x/v2/dm/subtitle/draft/preSave（files=[{url,lan,subtitle_id:0}]）
             成功后 B站生成字幕记录并进入平台审核/发布
          4) GET  api.bilibili.com/x/v2/dm/subtitle/lan/search/cid 查状态
        注意：语言代码必须是网页端字幕接口的取值（zh / zh-Hant / en ...），
        zh-Hans 会被拒绝（79011 不合法的语言）。

        返回 dict: ok(bool), msg, lan, lan_doc, status, status_text, subtitle_id, state_desc, aid, cid
        网络/接口失败抛 BiliError（调用方需捕获，字幕失败不影响视频投稿）。
        """
        if not bvid:
            raise BiliError("缺少 B站 BV 号，无法上传字幕")
        if not srt_path or not os.path.isfile(srt_path):
            raise BiliError("字幕文件不存在: %s" % srt_path)
        if not str(srt_path).lower().endswith(".srt"):
            raise BiliError("B站字幕仅支持 SRT 文件: %s" % os.path.basename(srt_path))
        text, _enc = read_text_auto(srt_path)
        cues = parse_subtitle_text(text)
        if not cues:
            raise BiliError("字幕文件里没有解析出有效字幕行（需标准 SRT 格式）: %s" % os.path.basename(srt_path))
        lan = (lan or "").strip() or detect_subtitle_lan(srt_path)
        if lan not in SUBTITLE_LAN_DOCS:
            lan = "zh"
        lan_doc = SUBTITLE_LAN_DOCS.get(lan, lan)

        aid, cid, state_desc, state, dtime = self._get_subtitle_target(bvid)
        scheduled_waiting = self.is_scheduled_waiting(state, state_desc)
        size_kb = os.path.getsize(srt_path) / 1024.0
        self._log("字幕目标: BV %s (aid=%s cid=%s) 稿件状态: %s (state=%s%s)" % (
            bvid, aid, cid, state_desc or "未知", state,
            (", 定时发布: " + self.format_ts(dtime)) if dtime else ""))
        # 实测：
        #  - 稿件「审核中」（如 state=-30）时 B站拒绝为 API 投稿的稿件绑定字幕（preSave 返回 -403）；
        #    必须等稿件审核通过后再上传。
        #  - 定时发布的稿件通过审核后 state=-40（state_desc='通过审核，等待发布'），
        #    此时已经过审，允许绑定字幕；上传后字幕进入平台审核/发布队列，到点开放浏览后生效。
        if state != 0 and not scheduled_waiting:
            msg = ("稿件当前状态「%s」，B站不允许在审核中为 API 投稿的稿件绑定字幕；"
                   "将在稿件审核通过（开放浏览）后自动补传字幕" % (state_desc or ("state=%s" % state)))
            self._log("字幕暂不可上传: " + msg)
            return {"ok": False, "pending": True, "msg": msg, "lan": lan, "lan_doc": lan_doc,
                    "status": None, "status_text": "等待稿件审核通过",
                    "subtitle_id": None, "aid": aid, "cid": cid,
                    "state": state, "state_desc": state_desc, "dtime": dtime,
                    "scheduled": scheduled_waiting, "path": srt_path}
        if scheduled_waiting:
            self._log("稿件「%s」，已通过审核（定时发布 %s），继续尝试绑定字幕" % (
                state_desc or "等待发布", self.format_ts(dtime) or "时间未知"))
        self._log("准备上传字幕: %s（%d 条字幕，%.1f KB，语言: %s %s）" % (
            os.path.basename(srt_path), len(cues), size_kb, lan, lan_doc))

        # 1) 上传字幕文件到 B站字幕存储
        t = int(time.time() * 1000)
        try:
            r = self.session.post(
                "https://api.bilibili.com/x/upload/web/image",
                params={"t": t, "csrf": self.csrf},
                data={"bucket": "subtitle", "csrf": self.csrf, "content_type": "application/x-subrip"},
                files={"file": ("subtitle.srt", text.encode("utf-8"), "application/x-subrip")},
                timeout=60)
            up = r.json()
        except Exception as e:
            raise BiliError("字幕文件上传失败（网络错误）: %s" % e)
        if up.get("code") != 0:
            raise BiliError("字幕文件上传失败: %s（code %s）" % (up.get("message"), up.get("code")))
        location = (up.get("data") or {}).get("location") or ""
        if not location:
            raise BiliError("字幕文件上传失败: 未返回文件地址")
        self._log("字幕文件已上传: %s" % os.path.basename(location))

        # 2) 绑定到稿件（draft/preSave 成功即生成字幕记录并进入审核）
        t = int(time.time() * 1000)
        files_json = json.dumps([{"url": location, "lan": lan, "subtitle_id": 0}],
                                ensure_ascii=False, separators=(",", ":"))
        try:
            r = self.session.post(
                "https://api.bilibili.com/x/v2/dm/subtitle/draft/preSave",
                params={"t": t, "csrf": self.csrf},
                data={"oid": str(cid), "type": "1", "files": files_json,
                      "aid": str(aid), "csrf": self.csrf},
                timeout=60)
            pj = r.json()
        except Exception as e:
            raise BiliError("字幕绑定失败（网络错误）: %s" % e)
        code = pj.get("code")
        if code != 0:
            msg = pj.get("message") or "未知错误"
            if code == -403:
                # 稿件刚提交还在审核/同步中时也会 -403：交给待补传队列稍后自动重试
                if scheduled_waiting:
                    reason = ("稿件当前状态「%s」（定时发布 %s），B站暂未开放字幕绑定"
                              % (state_desc or "等待发布", self.format_ts(dtime) or "时间未知"))
                elif state == 0:
                    reason = "B站返回访问权限不足，稿件可能仍在审核/同步，或账号暂无该稿件字幕权限"
                else:
                    reason = "稿件当前状态「%s」，可能仍在审核或同步中" % (state_desc or "未知")
                text_msg = "字幕绑定被拒绝（-403 %s）：%s；将稍后自动重试" % (msg, reason)
                self._log(text_msg)
                return {"ok": False, "pending": True, "msg": text_msg, "lan": lan, "lan_doc": lan_doc,
                        "status": None, "status_text": "等待重试", "subtitle_id": None,
                        "aid": aid, "cid": cid, "state": state, "state_desc": state_desc,
                        "dtime": dtime, "scheduled": scheduled_waiting, "path": srt_path}
            hint = ""
            if code == 79011:
                hint = "（语言代码 %s 不被接受）" % lan
            elif code == -101:
                hint = "（Cookie 无效或无权限）"
            raise BiliError("字幕绑定失败: %s（code %s）%s" % (msg, code, hint))
        self._log("字幕已提交: 接口返回成功，正在查询生效状态...")

        # 3) 查询状态（接口偶尔延迟，最多查 3 次）
        status, sid = None, None
        for _ in range(3):
            status, sid = self._get_subtitle_state(cid, aid, lan)
            if status is not None:
                break
            time.sleep(0.8)
        status_text = self.SUBTITLE_STATUS_TEXT.get(status, "未知") if status is not None else "未查询到记录"
        res = {"lan": lan, "lan_doc": lan_doc, "status": status, "status_text": status_text,
               "subtitle_id": sid, "aid": aid, "cid": cid, "state_desc": state_desc,
               "state": state, "dtime": dtime, "scheduled": scheduled_waiting}
        wait_note = ""
        if scheduled_waiting:
            wait_note = "；稿件「%s」，定时开放浏览时间 %s，到点开放后字幕自动生效" % (
                state_desc or "通过审核，等待发布", self.format_ts(dtime) or "未知")
        if status == 5:
            res["ok"] = True
            res["msg"] = "字幕已发布（语言「%s」，观众可在播放器 CC 菜单选择）%s" % (lan_doc, wait_note)
        elif status in (1, 2, 6, 7):
            res["ok"] = True
            res["msg"] = "字幕已提交，B站状态：%s（审核通过后自动生效）%s" % (status_text, wait_note)
        elif status in (3, 8):
            res["ok"] = False
            res["msg"] = "字幕未通过审核（B站状态：%s），请到 B站 创作中心-字幕管理 查看原因" % status_text
        else:
            hint = ""
            if state_desc:
                hint = "；稿件当前状态：%s，可能需等稿件审核通过后再补传字幕（本地视频列表右键→补传字幕）" % state_desc
            res["ok"] = False
            res["msg"] = "字幕接口返回成功，但未查到生效记录%s" % hint
        self._log("字幕结果: " + res["msg"])
        return res

    # ---------- 投稿提交 ----------
    def submit(self, part_info, title, desc="", tags="", tid=171, cover="",
               copyright=2, source="", dtime=None, dynamic=""):
        videos = [dict(part_info)]
        videos[0]["title"] = (title or videos[0]["title"])[:80]
        tag_str = ",".join(tags) if isinstance(tags, (list, tuple)) else str(tags or "")

        payload = {
            "copyright": int(copyright),
            "source": str(source or ""),
            "tid": int(tid),
            "cover": str(cover or ""),
            "title": str(title or "")[:80],
            "desc_format_id": 0,
            "desc": str(desc or "")[:250],
            "dynamic": str(dynamic or ""),
            "subtitle": {"open": 0, "lan": ""},
            "tag": tag_str[:200],
            "videos": videos,
            "dtime": dtime,
            "desc_v2": [{"raw_text": str(desc or ""), "biz_id": "", "type": 1}],
        }
        # 定时发布需满足 2 小时 ~ 15 天
        if dtime and (dtime - int(time.time()) <= 7200 or dtime - int(time.time()) > 15 * 86400):
            payload["dtime"] = None
            self._log("定时发布时间不在 2小时~15天范围内，已改为立即发布")

        self.session.get("https://member.bilibili.com/x/geetest/pre/add", timeout=10)
        url = "https://member.bilibili.com/x/vu/web/add?csrf=%s" % self.csrf
        r = self.session.post(url, json=payload, timeout=30).json()
        if r.get("code") == 0:
            # 回传 B站实际生效的定时时间（超出 2小时~15天 时上面已改为立即发布=0），
            # 供永久记录「定时发布时间」列准确显示，避免按用户填写值误判。
            r["_dtime_effective"] = int(payload.get("dtime") or 0)
            self._log("投稿成功: %s" % r.get("data", {}))
            return r
        raise BiliError("投稿失败: %s" % r)
