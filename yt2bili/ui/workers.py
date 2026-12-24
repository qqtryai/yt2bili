# -*- coding: utf-8 -*-
"""后台线程：所有耗时操作放这里，避免阻塞 UI。"""
import os
import traceback
from PySide6.QtCore import QThread, Signal

from ..backend.youtube_client import (
    search_videos, download_video, probe_formats, resolve_video_format,
)
from ..backend.bili_client import BiliClient, BiliError
from ..backend.subtitle import find_srt_for_video, detect_subtitle_lan, SUBTITLE_LAN_DOCS


class BaseWorker(QThread):
    log = Signal(str)
    failed = Signal(str)
    done = Signal(object)

    def run(self):
        try:
            result = self.work()
            if isinstance(result, dict) and getattr(self, "task_id", 0) and "task_id" not in result:
                result["task_id"] = self.task_id
            self.done.emit(result)
        except Exception as e:
            if isinstance(e, RuntimeError):
                # RuntimeError 里的信息已经是整理好的中文提示，不再加异常类名前缀
                self.failed.emit(str(e))
            else:
                self.failed.emit("%s: %s" % (type(e).__name__, e))

    def work(self):
        raise NotImplementedError


class SearchWorker(BaseWorker):
    def __init__(self, keyword, count, date_text, proxy, cookies_file="", cookies_from_browser=None,
                 channel=""):
        super().__init__()
        self.keyword, self.count, self.date_text = keyword, count, date_text
        self.proxy, self.cookies_file = proxy, cookies_file
        self.cookies_from_browser = cookies_from_browser
        self.channel = channel

    def work(self):
        return search_videos(self.keyword, self.count, self.date_text,
                             self.proxy, self.cookies_file, self.cookies_from_browser, self.log.emit,
                             channel=self.channel)


class ProbeWorker(BaseWorker):
    """查询单个视频的清晰度/预估大小/可用字幕。"""
    def __init__(self, url, proxy, cookies_file="", cookies_from_browser=None):
        super().__init__()
        self.url, self.proxy = url, proxy
        self.cookies_file = cookies_file
        self.cookies_from_browser = cookies_from_browser

    def work(self):
        return probe_formats(self.url, self.proxy, self.cookies_file,
                             self.cookies_from_browser, self.log.emit)


class DownloadWorker(BaseWorker):
    def __init__(self, videos, save_dir, proxy, cookies_file="", cookies_from_browser=None,
                 quality="best", subtitle_mode="none", max_attempts=5, task_id=0):
        super().__init__()
        self.videos, self.save_dir = videos, save_dir
        self.proxy, self.cookies_file = proxy, cookies_file
        self.cookies_from_browser = cookies_from_browser
        self.quality = quality
        self.subtitle_mode = subtitle_mode
        self.max_attempts = max_attempts
        self.task_id = int(task_id or 0)
        self.current = 0
        self.total = len(videos)
        # 本次队列的运行参数（持久化后供「重新运行所有失败任务」沿用）
        self.settings = {
            "task_id": self.task_id,
            "save_dir": save_dir,
            "proxy": proxy or "",
            "cookies_file": cookies_file or "",
            "cookies_from_browser": cookies_from_browser or "",
            "quality": quality or "best",
            "subtitle_mode": subtitle_mode or "none",
            "max_attempts": max_attempts,
        }
        # 队列状态（供主窗口「查看下载队列」实时显示；只由本 worker 线程修改）
        # 每项保留 video 精简信息（含所选格式），以便失败后在队列中直接重跑
        self._queue = []
        for i, v in enumerate(videos or []):
            fid = str((v or {}).get("selected_fmt_id") or "")
            fmt_list = []
            if fid and fid != "__audio__":
                fmt_list = [dict(f) for f in ((v or {}).get("formats") or [])
                            if str(f.get("format_id") or "") == fid]
            self._queue.append({
                "seq": i + 1,
                "task_id": self.task_id,
                "id": v.get("id", ""),
                "title": v.get("title") or v.get("id") or "",
                "url": v.get("url", ""),
                "channel": v.get("channel", ""),
                "state": "等待中",
                "progress": 0,
                "detail": "等待下载",
                "format_desc": "",
                "video": {
                    "id": v.get("id", ""),
                    "title": v.get("title") or v.get("id") or "",
                    "url": v.get("url", ""),
                    "channel": v.get("channel", ""),
                    "selected_fmt_id": fid,
                    "formats": fmt_list,
                },
            })

    progress = Signal(int, str)   # 百分比, 文本
    item_done = Signal(dict)      # 单个视频下载成功结果
    item_failed = Signal(dict)    # 单个视频下载失败（不中断其余视频），含 title / error
    queue_changed = Signal(list)  # 整个下载队列的状态快照（每项 dict）

    def queue_snapshot(self):
        """返回当前队列状态快照（可在启动前/其他线程安全调用）。"""
        return [dict(x) for x in self._queue]

    def _emit_queue(self):
        self.queue_changed.emit(self.queue_snapshot())

    def work(self):
        results = []
        self._emit_queue()
        for idx, v in enumerate(self.videos):
            self.current = idx + 1
            q = self._queue[idx]
            prefix = "[%d/%d] " % (self.current, self.total)
            title = v.get("title") or v.get("id") or ""
            try:
                # 每行可单独选择格式（来自「查询清晰度」下拉），未选则用下载设置的默认清晰度
                selector, qkey, qdesc = resolve_video_format(v, self.quality)
                q["state"] = "下载中"
                q["progress"] = 0
                q["detail"] = "准备下载..."
                q["format_desc"] = qdesc
                self._emit_queue()
                self.log.emit(prefix + "开始: %s（画质: %s）" % (title, qdesc))

                def on_prog(pct, txt, _q=q):
                    self.progress.emit(pct, prefix + txt)
                    _q["progress"] = max(0, min(100, int(pct)))
                    _q["detail"] = str(txt).replace("\n", " ")[:200]
                    self._emit_queue()

                res = download_video(
                    v["url"], self.save_dir,
                    filename=title,
                    proxy=self.proxy, cookies_file=self.cookies_file,
                    cookies_from_browser=self.cookies_from_browser,
                    quality=qkey,
                    format_selector=selector,
                    subtitle_mode=self.subtitle_mode,
                    title_hint=title,
                    on_progress=on_prog,
                    on_log=lambda m: self.log.emit(prefix + m),
                    max_attempts=self.max_attempts,
                )
            except Exception as e:
                if isinstance(e, RuntimeError):
                    msg = str(e)
                else:
                    msg = "%s: %s" % (type(e).__name__, e)
                q["state"] = "失败"
                q["detail"] = msg.replace("\n", " ")[:220]
                self._emit_queue()
                self.log.emit(prefix + "[错误] 下载失败: 《%s》 %s" % (title, msg))
                self.item_failed.emit({"id": v.get("id", ""), "title": title,
                                       "url": v.get("url", ""), "channel": v.get("channel", ""),
                                       "task_id": self.task_id, "error": msg})
                continue
            q["state"] = "成功"
            q["progress"] = 100
            q["detail"] = "已保存: %s%s" % (
                os.path.basename(res.get("path", "")),
                ("（%s）" % qdesc) if qdesc else "")
            q["format_desc"] = qdesc
            self._emit_queue()
            res["video_id"] = v.get("id", "")
            res["title"] = v.get("title", res.get("title", ""))
            res["url"] = v.get("url", res.get("url", ""))
            res["channel"] = v.get("channel", "")
            res["format_desc"] = qdesc
            res["task_id"] = self.task_id
            results.append(res)
            self.item_done.emit(res)
        return results


class VerifyWorker(BaseWorker):
    def __init__(self, cookie_text, proxy=None, line="AUTO"):
        super().__init__()
        self.client = BiliClient(cookie_text, line, proxy, self.log.emit)

    def work(self):
        return self.client.verify_login()


class UploadWorker(BaseWorker):
    def __init__(self, filepath, cookie_text, meta, proxy=None, line="AUTO",
                 want_subtitle=False, subtitle_path="", task_id=0):
        super().__init__()
        self.filepath = filepath
        self.client = BiliClient(cookie_text, line, proxy, self.log.emit)
        self.meta = meta or {}
        self.want_subtitle = bool(want_subtitle)
        self.subtitle_path = (subtitle_path or "").strip()   # 手选字幕；空 = 自动找视频旁同名 .srt
        self.task_id = int(task_id or 0)

    upload_progress = Signal(int, str)
    publish_progress = Signal(int, str)

    def work(self):
        self.publish_progress.emit(5, "准备上传...")
        part = self.client.upload_video(self.filepath, self.upload_progress.emit)

        self.publish_progress.emit(70, "上传封面...")
        cover = ""
        if self.meta.get("cover"):
            cover = self.client.upload_cover(self.meta["cover"])

        self.publish_progress.emit(85, "提交稿件...")
        dtime = self.meta.get("dtime")
        r = self.client.submit(
            part,
            title=self.meta.get("title") or part["title"],
            desc=self.meta.get("desc", ""),
            tags=self.meta.get("tags", ""),
            tid=int(self.meta.get("tid") or 171),
            cover=cover,
            copyright=int(self.meta.get("copyright") or 2),
            source=self.meta.get("source", ""),
            dtime=dtime,
        )

        # ---- 可选步骤：投稿成功后把字幕（手选文件 或 视频旁同名 SRT）作为一条字幕轨道上传 ----
        if self.want_subtitle:
            if self.subtitle_path:
                srt = self.subtitle_path
                if not os.path.isfile(srt):
                    self.log.emit("手选的字幕文件不存在，跳过字幕上传: %s" % srt)
                    r["_subtitle"] = {"ok": False, "msg": "手选的字幕文件不存在: %s" % srt,
                                      "skipped": True, "path": srt}
                    self.publish_progress.emit(100, "发布完成")
                    return r
            else:
                srt = find_srt_for_video(self.filepath)
            if not srt:
                self.log.emit("已勾选「同时上传字幕」，但视频同目录没有同名 .srt，且未手选字幕文件，跳过字幕上传")
                r["_subtitle"] = {"ok": False, "msg": "未找到同名 SRT，未上传字幕", "skipped": True}
            else:
                lan = detect_subtitle_lan(srt)
                self.log.emit("开始上传字幕: %s -> 语言 %s（%s）%s" % (
                    os.path.basename(srt), lan, SUBTITLE_LAN_DOCS.get(lan, lan),
                    "（手选）" if self.subtitle_path else ""))
                self.publish_progress.emit(92, "上传字幕...")
                try:
                    bvid = (r.get("data") or {}).get("bvid", "")
                    sub = self.client.upload_subtitle(bvid, srt, lan)
                except Exception as e:
                    sub = {"ok": False, "msg": str(e), "lan": lan,
                           "lan_doc": SUBTITLE_LAN_DOCS.get(lan, lan), "status": None}
                sub["path"] = srt
                r["_subtitle"] = sub

        self.publish_progress.emit(100, "发布完成")
        return r


class PublishTimeWorker(BaseWorker):
    """投稿成功后异步查询 B站实际发布时间 pubdate，用于校准实时发布记录。"""

    def __init__(self, bvid, cookie_text, line="AUTO"):
        super().__init__()
        self.bvid = bvid
        self.client = BiliClient(cookie_text, line, None, self.log.emit)

    def work(self):
        return {"bvid": self.bvid, "pubdate": self.client.video_pubdate(self.bvid)}


class SubtitleUploadWorker(BaseWorker):
    """给已上传的稿件补传字幕（视频同目录下的同名 SRT）。"""

    def __init__(self, bvid, subtitle_path, cookie_text, proxy=None, line="AUTO", lan="", task_id=0):
        super().__init__()
        self.bvid = bvid
        self.subtitle_path = subtitle_path
        self.lan = lan
        self.task_id = int(task_id or 0)
        self.client = BiliClient(cookie_text, line, proxy, self.log.emit)

    def work(self):
        self.log.emit("开始补传字幕到 B站: BV %s <- %s" % (self.bvid, os.path.basename(self.subtitle_path)))
        try:
            res = self.client.upload_subtitle(self.bvid, self.subtitle_path, self.lan)
        except Exception as e:
            res = {"ok": False, "msg": str(e), "lan": self.lan, "status": None}
        res["bvid"] = self.bvid
        res["path"] = self.subtitle_path
        return res


class PendingSubtitleBatchWorker(BaseWorker):
    """自动补传等待中的字幕：逐个检查稿件审核状态，过审后上传字幕。

    - 稿件「审核中」等未过审状态：返回 pending=True，由主窗口按退避时间再查。
    - 稿件「通过审核，等待发布」（定时发布，实测 state=-40）：已过审，允许尝试绑定字幕；
      若同语言字幕已存在（已发布/平台审核中）则直接视为完成，不再重复上传。
    - 每次只处理到期的待补传任务。
    """

    def __init__(self, tasks, cookie_text, line="AUTO"):
        super().__init__()
        self.tasks = [dict(t) for t in (tasks or [])]
        self.client = BiliClient(cookie_text, line, None, self.log.emit)

    def work(self):
        results = []
        for t in self.tasks:
            bvid = (t.get("bvid") or "").strip()
            srt = (t.get("subtitle_path") or "").strip()
            base = {"task": t, "bvid": bvid}
            if not bvid or not srt or not os.path.isfile(srt):
                base.update({"ok": False, "pending": False,
                             "msg": "字幕文件不存在或缺少 BV 号，无法补传字幕"})
                results.append(base)
                continue
            try:
                state, state_desc, aid, cid, dtime = self.client.archive_state(bvid)
            except Exception as e:
                base.update({"ok": False, "pending": True, "state": None,
                             "state_desc": "", "msg": "查询稿件状态失败: %s" % e})
                results.append(base)
                continue
            desc = state_desc or ("state=%s" % state)
            scheduled = BiliClient.is_scheduled_waiting(state, state_desc)
            dtime_txt = BiliClient.format_ts(dtime)
            when = ("（定时 %s）" % dtime_txt) if dtime_txt else ""
            lan = (t.get("lan") or "").strip()

            # 先查同语言轨道是否已有字幕（已发布/平台审核中/待提交都算已成功提交）；
            # 定时发布稿件在等待开放期间也应显示「完成，等待开放浏览」而不是一直「等待」。
            ex_status, _sid = None, None
            try:
                ex_status, _sid = self.client._get_subtitle_state(cid, aid, lan)
            except Exception:
                ex_status = None
            if ex_status in (1, 2, 5, 6, 7):
                st_txt = self.client.SUBTITLE_STATUS_TEXT.get(ex_status, str(ex_status))
                if scheduled:
                    msg = ("字幕已完成（B站状态：%s）；稿件「%s」，等待定时开放浏览%s"
                           % (st_txt, state_desc or "通过审核，等待发布", when))
                else:
                    msg = "同语言（%s）字幕已存在（B站状态：%s），跳过自动补传" % (lan, st_txt)
                self.log.emit("稿件 %s %s" % (bvid, msg))
                base.update({"ok": True, "pending": False, "msg": msg,
                             "lan": lan, "status": ex_status, "path": srt,
                             "state": state, "state_desc": state_desc,
                             "scheduled": scheduled, "dtime": dtime})
                results.append(base)
                continue
            if ex_status in (3, 8):
                st_txt = self.client.SUBTITLE_STATUS_TEXT.get(ex_status, str(ex_status))
                msg = ("同语言（%s）字幕已存在但未通过审核（B站状态：%s），"
                       "请到 B站 创作中心-字幕管理 查看" % (lan, st_txt))
                self.log.emit("稿件 %s %s" % (bvid, msg))
                base.update({"ok": False, "pending": False, "msg": msg,
                             "lan": lan, "status": ex_status, "path": srt,
                             "state": state, "state_desc": state_desc,
                             "scheduled": scheduled, "dtime": dtime})
                results.append(base)
                continue
            if ("不通过" in (state_desc or "")) or ("驳回" in (state_desc or "")):
                msg = "稿件审核未通过（%s），无法补传字幕" % desc
                base.update({"ok": False, "pending": False, "msg": msg,
                             "state": state, "state_desc": state_desc,
                             "scheduled": scheduled, "dtime": dtime})
                results.append(base)
                continue
            if state != 0 and not scheduled:
                base.update({"ok": False, "pending": True, "state": state,
                             "state_desc": state_desc, "scheduled": scheduled,
                             "dtime": dtime, "msg": "稿件状态：%s" % desc})
                results.append(base)
                continue
            self.log.emit("稿件 %s 已通过审核（%s%s），开始自动补传字幕: %s" % (
                bvid, state_desc or "开放浏览", ("，" + ("定时 " + dtime_txt) if dtime_txt else ""),
                os.path.basename(srt)))
            try:
                res = self.client.upload_subtitle(bvid, srt, lan)
            except Exception as e:
                res = {"ok": False, "msg": str(e), "lan": lan, "status": None}
            res["task"] = t
            res["bvid"] = bvid
            res["path"] = srt
            res["scheduled"] = bool(res.get("scheduled", scheduled))
            res["dtime"] = res.get("dtime") or dtime
            res["state_desc"] = res.get("state_desc") or state_desc
            results.append(res)
        return results
