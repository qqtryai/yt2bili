# -*- coding: utf-8 -*-
"""字幕处理：VTT/SRT 解析、转 SRT、中英双语合并。

设计：yt-dlp 下载的 YouTube 字幕多为 VTT（自动字幕）或 json3，
这里统一转成 SRT；如果有中英两种语言，合并为双语 SRT（同一时间段上下两行）。
"""
import os
import re

# 中文语言代码（按优先级）
ZH_LANGS = ["zh-Hans", "zh-CN", "zh", "zh-Hant", "zh-TW", "zh-HK", "简体中文", "中文"]
EN_LANGS = ["en", "en-US", "en-GB", "English"]


def _ts_to_ms(ts):
    """把 '00:01:23.456' 或 '00:01:23,456' 转成毫秒。"""
    ts = ts.strip().replace(",", ".")
    m = re.match(r"(?:(\d+):)?(\d{1,2}):(\d{1,2})\.(\d{1,3})", ts)
    if not m:
        return 0
    h = int(m.group(1) or 0)
    mi = int(m.group(2))
    s = int(m.group(3))
    frac = m.group(4).ljust(3, "0")[:3]
    return ((h * 3600 + mi * 60 + s) * 1000) + int(frac)


def _ms_to_ts(ms):
    """毫秒 -> SRT 时间戳 '00:01:23,456'。"""
    if ms < 0:
        ms = 0
    h, rem = divmod(ms, 3600000)
    m, rem = divmod(rem, 60000)
    s, ms = divmod(rem, 1000)
    return "%02d:%02d:%02d,%03d" % (h, m, s, ms)


def _clean_text(text):
    """清理字幕文本中的 VTT 标签与多余空白。"""
    text = re.sub(r"<[^>]+>", "", text)          # 去 HTML/VTT 标签
    text = text.replace("&nbsp;", " ").replace("&amp;", "&")
    text = text.replace("&lt;", "<").replace("&gt;", ">")
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    return "\n".join(lines)


def parse_subtitle(path):
    """解析 VTT 或 SRT 文件，返回 [(start_ms, end_ms, text), ...]。"""
    if not path or not os.path.isfile(path):
        return []
    with open(path, "r", encoding="utf-8-sig", errors="replace") as f:
        content = f.read()
    return parse_subtitle_text(content)


def parse_subtitle_text(content):
    """解析字幕文本（VTT 或 SRT）。"""
    cues = []
    # 统一换行
    content = content.replace("\r\n", "\n").replace("\r", "\n")
    # 去掉 VTT 头
    content = re.sub(r"^WEBVTT[^\n]*\n", "", content)
    content = re.sub(r"^NOTE[^\n]*\n", "", content, flags=re.M)

    # 按时间行切分：找到形如 "00:00:01,000 --> 00:00:03,000" 的行
    blocks = re.split(r"\n(?=\d{2}:\d{2}:\d{2}[,.]\d{3}\s*-->)", content)
    for block in blocks:
        lines = block.strip().splitlines()
        if not lines:
            continue
        # 时间行可能是第一行或第二行（SRT 有序号）
        time_idx = None
        for i, ln in enumerate(lines[:3]):
            if "-->" in ln:
                time_idx = i
                break
        if time_idx is None:
            continue
        m = re.match(r"(\d{2}:\d{2}:\d{2}[,.]\d{3})\s*-->\s*(\d{2}:\d{2}:\d{2}[,.]\d{3})", lines[time_idx])
        if not m:
            continue
        start = _ts_to_ms(m.group(1))
        end = _ts_to_ms(m.group(2))
        # 时间行之后才是正文；过滤掉可能残留的纯数字序号行
        body_lines = []
        for ln in lines[time_idx + 1:]:
            if ln.strip().isdigit():
                continue
            body_lines.append(ln)
        text = _clean_text("\n".join(body_lines))
        if text:
            cues.append((start, end, text))
    return cues


def cues_to_srt(cues):
    """把 cues 转成 SRT 文本。"""
    out = []
    for i, (start, end, text) in enumerate(cues, 1):
        out.append("%d\n%s --> %s\n%s\n" % (i, _ms_to_ts(start), _ms_to_ts(end), text))
    return "\n".join(out)


# B站字幕轨道语言代码（网页端字幕接口实际接受的取值；注意不是 zh-Hans）
SUBTITLE_LAN_DOCS = {
    "zh": "中文",
    "zh-Hant": "中文（繁体）",
    "en": "英语",
    "ja": "日语",
    "ko": "韩语",
}


def find_srt_for_video(video_path):
    """找视频同目录同名 SRT（工具下载字幕时的命名规则：视频同名 + .srt）。

    返回 srt 路径；找不到返回空字符串。
    """
    if not video_path:
        return ""
    base = os.path.splitext(video_path)[0]
    for cand in (base + ".srt", base + ".SRT"):
        if os.path.isfile(cand):
            return cand
    return ""


def read_text_auto(path):
    """读字幕文件文本：优先 UTF-8（去 BOM），失败回退 GB18030。

    返回 (文本, 实际编码)。
    """
    with open(path, "rb") as f:
        raw = f.read()
    for enc in ("utf-8-sig", "gb18030"):
        try:
            return raw.decode(enc), enc
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace"), "utf-8(有损)"


def detect_subtitle_lan(srt_path):
    """按字幕内容判断整份字幕应挂到哪个 B站语言轨道。

    规则：含中文（含中英双语合并 SRT）→ zh「中文」；含日文假名 → ja；否则 en。
    双语整份作为一条轨道上传时，会归入「中文」轨道。
    """
    try:
        text, _ = read_text_auto(srt_path)
    except Exception:
        return "zh"
    sample = text[:200000]
    if re.search(r"[\u4e00-\u9fff]", sample):
        return "zh"
    if re.search(r"[\u3040-\u30ff]", sample):
        return "ja"
    if re.search(r"[\uac00-\ud7af]", sample):
        return "ko"
    return "en"


def save_srt(cues, path):
    with open(path, "w", encoding="utf-8-sig") as f:
        f.write(cues_to_srt(cues))
    return path


def detect_lang(filepath):
    """根据文件名猜测语言（zh / en / other）。"""
    name = os.path.basename(filepath).lower()
    for code in ZH_LANGS:
        if code.lower().replace("-", ".") in name or code.lower() in name:
            return "zh"
    if re.search(r"(^|[.\-_])zh([.\-_]|$)", name) or "chinese" in name or "中文" in name:
        return "zh"
    for code in EN_LANGS:
        if code.lower() in name:
            return "en"
    if re.search(r"(^|[.\-_])en([.\-_]|$)", name) or "english" in name:
        return "en"
    return "other"


def merge_bilingual(zh_cues, en_cues):
    """按时间区间合并中英字幕：同一时段显示中文+英文两行。

    匹配规则：英文 cue 的时间与中文 cue 重叠即合并；未匹配的各自保留。
    """
    result = []
    i = j = 0
    zh_cues = sorted(zh_cues, key=lambda x: x[0])
    en_cues = sorted(en_cues, key=lambda x: x[0])
    used_en = set()
    while i < len(zh_cues) and j < len(en_cues):
        zs, ze, zt = zh_cues[i]
        es, ee, et = en_cues[j]
        # 判断时间重叠
        if es <= ze and zs <= ee:
            combined = zt + "\n" + et
            result.append((min(zs, es), max(ze, ee), combined))
            used_en.add(j)
            i += 1
            j += 1
        elif es < zs:
            # 英文在前，无对应中文
            result.append((es, ee, et))
            used_en.add(j)
            j += 1
        else:
            # 中文在前，无对应英文
            result.append((zs, ze, zt))
            i += 1
    # 剩余中文
    while i < len(zh_cues):
        result.append(zh_cues[i])
        i += 1
    # 剩余英文
    while j < len(en_cues):
        if j not in used_en:
            result.append(en_cues[j])
        j += 1
    result.sort(key=lambda x: x[0])
    return result


def process_subtitle_files(files, out_path_without_ext, mode="bilingual"):
    """处理下载的字幕文件，按 mode 生成最终 SRT。

    mode: bilingual(中英双语优先) / zh(中文) / en(英文) / none(不下载)
    返回 (最终srt路径, 说明文字)
    """
    files = [f for f in files if f and os.path.isfile(f)]
    if not files:
        return None, "无字幕文件"

    zh_files = [f for f in files if detect_lang(f) == "zh"]
    en_files = [f for f in files if detect_lang(f) == "en"]
    zh_cues = []
    en_cues = []
    for f in zh_files:
        zh_cues.extend(parse_subtitle(f))
    for f in en_files:
        en_cues.extend(parse_subtitle(f))

    final = out_path_without_ext + ".srt"
    if mode == "bilingual" and zh_cues and en_cues:
        save_srt(merge_bilingual(zh_cues, en_cues), final)
        return final, "中英双语字幕"
    if zh_cues and mode in ("bilingual", "zh"):
        save_srt(zh_cues, final)
        return final, "中文字幕"
    if en_cues and mode in ("bilingual", "zh", "en"):
        save_srt(en_cues, final)
        return final, "英文字幕"
    # 兜底：取第一个文件的字幕
    cues = parse_subtitle(files[0])
    if cues:
        save_srt(cues, final)
        return final, "字幕(%s)" % detect_lang(files[0])
    return None, "字幕解析失败"
