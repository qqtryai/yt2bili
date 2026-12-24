# -*- coding: utf-8 -*-
"""永久日志与配置存储。

- 所有下载/上传事件写入 SQLite（history.db），同时追加到 CSV（history.csv）便于用 Excel 打开。
- 配置保存在 config.json，界面设置下次启动自动恢复。
"""
import os
import csv
import json
import re
import sqlite3
import threading
from datetime import datetime

from .paths import data_dir

DB_NAME = "history.db"
CSV_NAME = "history.csv"
CONFIG_NAME = "config.json"

COLUMNS = [
    ("ts", "时间"), ("action", "动作"), ("status", "结果"),
    ("video_id", "视频ID"), ("title", "标题"), ("url", "链接"),
    ("local_path", "本地路径"), ("bvid", "BV号"), ("detail", "详情"),
    ("channel", "频道"), ("publish_time", "发布时间"),
]


class HistoryStore:
    def __init__(self, directory=None):
        self.dir = directory or data_dir()
        os.makedirs(self.dir, exist_ok=True)
        self.db_path = os.path.join(self.dir, DB_NAME)
        self.csv_path = os.path.join(self.dir, CSV_NAME)
        self._lock = threading.Lock()
        self._init_db()
        self.ensure_csv_columns()

    def _init_db(self):
        with sqlite3.connect(self.db_path) as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts TEXT, action TEXT, status TEXT, video_id TEXT,
                    title TEXT, url TEXT, local_path TEXT, bvid TEXT, detail TEXT,
                    channel TEXT DEFAULT '', meta TEXT DEFAULT ''
                )
            """)
            # 旧库迁移：补充 channel / meta / task_id 列
            # channel = 原始 YouTube 频道；meta = 本次操作的附加设置（如上传投稿设置 JSON）
            # task_id = 递增的批次任务号（同一下载队列或同一上传任务的子记录共用）
            cols = [r[1] for r in conn.execute("PRAGMA table_info(history)").fetchall()]
            if "channel" not in cols:
                conn.execute("ALTER TABLE history ADD COLUMN channel TEXT DEFAULT ''")
            if "meta" not in cols:
                conn.execute("ALTER TABLE history ADD COLUMN meta TEXT DEFAULT ''")
            if "task_id" not in cols:
                conn.execute("ALTER TABLE history ADD COLUMN task_id TEXT DEFAULT ''")
            conn.commit()

    @staticmethod
    def scheduled_dtime(meta="", detail=""):
        """从 meta（投稿设置 JSON）或旧记录 detail 文本解析定时发布时间戳（Unix 秒）。

        优先 meta 里 B站实际生效的 dtime_effective / dtime；meta 明确给出 dtime=0
        （超出 2小时~15天 被改成立即发布）时不再用 detail 兜底，避免误报红色。
        """
        ts = 0
        has_dtime_key = False
        if meta:
            try:
                d = json.loads(meta) if isinstance(meta, str) else meta
                if isinstance(d, dict):
                    has_dtime_key = "dtime" in d or "dtime_effective" in d
                    if "dtime_effective" in d:
                        # B站实际生效值最权威；0 表示被改成立即发布，不能回退到用户填写的 dtime
                        ts = int(d.get("dtime_effective") or 0)
                    else:
                        ts = int(d.get("dtime") or 0)
            except Exception:
                pass
        if not ts and not has_dtime_key and detail:
            try:
                # 兼容多种历史文案：
                # 「定时 YYYY-...」「定时发布时间 YYYY-...」「定时开放浏览时间 YYYY-...」
                # 「等待定时开放浏览（定时 YYYY-...）」「稿件等待定时发布（定时 YYYY-...）」
                m = re.search(r"定时[^\d\n]{0,16}(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2})", str(detail))
                if m:
                    ts = int(datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S").timestamp())
            except Exception:
                pass
        return ts if ts > 0 else 0

    @staticmethod
    def format_scheduled_time(ts):
        """Unix 秒转本地时间文本；无有效时间返回空串。"""
        try:
            ts = int(ts or 0)
            if ts <= 0:
                return ""
            return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")
        except Exception:
            return ""

    @staticmethod
    def parse_local_ts(ts):
        """把记录时间文本 'YYYY-MM-DD HH:MM:SS' 解析为 Unix 秒；失败返回 0。"""
        try:
            text = str(ts or "").strip()
            if not text:
                return 0
            return int(datetime.strptime(text, "%Y-%m-%d %H:%M:%S").timestamp())
        except Exception:
            return 0

    @classmethod
    def publish_source(cls, meta="", detail="", ts="", action="", status=""):
        """解析「发布时间」并返回 (Unix秒, 来源说明)；无从获取返回 (0, '')。

        优先级：
        1. meta['pubdate']：实时发布后从 B站公开接口校准得到的实际发布时间（最权威）；
        2. meta['dtime_effective'] / meta['dtime']：定时发布的计划发布时间（B站实际生效值），
           明确为 0 表示被改成立即发布，不回退到 detail 中的定时文案；
        3. 旧记录 detail 中的「定时 YYYY-MM-DD HH:MM:SS」文案；
        4. 「上传/B站」成功记录：用记录时间 ts（本地投稿成功时间）兜底，
           保证实时发布的视频也有发布时间，待 B站 pubdate 校准后自动替换为精确值。
        """
        has_dtime_key = False
        pubdate = 0
        if meta:
            try:
                d = json.loads(meta) if isinstance(meta, str) else meta
                if isinstance(d, dict):
                    has_dtime_key = "dtime" in d or "dtime_effective" in d
                    pubdate = int(d.get("pubdate") or 0)
            except Exception:
                pass
        if pubdate > 0:
            return pubdate, "B站实际发布时间"
        dtime = cls.scheduled_dtime(meta, "" if has_dtime_key else detail)
        if dtime > 0:
            return dtime, "定时计划发布时间"
        act = str(action or "")
        if status == "成功" and "上传" in act and "字幕" not in act:
            local_ts = cls.parse_local_ts(ts)
            if local_ts:
                return local_ts, "本地投稿时间（实时发布）"
        return 0, ""

    @classmethod
    def publish_time(cls, meta="", detail="", ts="", action="", status=""):
        """统一解析「发布时间」时间戳（Unix 秒）；无从获取返回 0。"""
        return cls.publish_source(meta, detail, ts, action, status)[0]

    @classmethod
    def dtime_map(cls, rows):
        """同 BV 号跨记录兜底：从字幕补传等记录提取 B站实际定时时间，供旧投稿记录复用。

        rows 为 query() 的 11 列元组或 query_with_id() 去掉首列后的行（bvid=7, detail=8, meta=10）。
        meta 明确记为 0（B站改成立即发布）时阻止同 BV 号其它记录误报红色。
        """
        found, blocked = {}, set()
        for r in rows:
            bvid = (r[7] if len(r) > 7 else "") or ""
            if not bvid:
                continue
            meta = r[10] if len(r) > 10 else ""
            detail = r[8] if len(r) > 8 else ""
            try:
                d = json.loads(meta) if isinstance(meta, str) and meta else {}
            except Exception:
                d = {}
            if isinstance(d, dict) and ("dtime" in d or "dtime_effective" in d):
                ts = cls.scheduled_dtime(meta, "")
                if ts:
                    found[bvid] = ts
                else:
                    blocked.add(bvid)
            elif bvid not in found:
                ts = cls.scheduled_dtime("", detail)
                if ts:
                    found[bvid] = ts
        return {b: t for b, t in found.items() if b not in blocked}

    @classmethod
    def _csv_publish(cls, meta, detail, bvid="", fallback_ts=0, ts="", action="", status=""):
        # 与界面一致：只有拿到 BV 号的条目才输出发布时间
        if not bvid:
            return ""
        pub = cls.publish_time(meta, detail, ts, action, status)
        return cls.format_scheduled_time(pub or fallback_ts)

    def add(self, action, status, video_id="", title="", url="",
            local_path="", bvid="", detail="", channel="", meta="", task_id=""):
        """新增一条永久记录，返回新记录自增 id。

        meta: 可选；dict 或 JSON 字符串，保存本次操作的附加设置（如上传投稿设置），
              仅写入 SQLite（CSV 为 11 列，最后一列「发布时间」由 meta/detail/记录时间解析）。
        task_id: 可选；递增的批次任务号，写入 SQLite 的 task_id 列，同时在 detail 前加 [#N] 便于 CSV 查看/搜索。
        """
        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        tid = str(task_id or "").strip()
        if tid:
            detail = "[#%s] %s" % (tid, detail)
        base_row = (ts, action, status, video_id, title, url, local_path, bvid, detail, channel)
        if isinstance(meta, str):
            meta_text = meta
        elif meta:
            meta_text = json.dumps(meta, ensure_ascii=False)
        else:
            meta_text = ""
        with self._lock:
            with sqlite3.connect(self.db_path) as conn:
                cur = conn.execute("""
                    INSERT INTO history (ts,action,status,video_id,title,url,local_path,bvid,detail,channel,meta,task_id)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
                """, base_row + (meta_text, tid))
                conn.commit()
                rec_id = cur.lastrowid
            new_file = not os.path.isfile(self.csv_path)
            header_ok = False
            if not new_file:
                try:
                    with open(self.csv_path, "r", encoding="utf-8-sig") as f:
                        first = f.readline().strip()
                    header_ok = len(first.split(",")) == len(COLUMNS)
                except Exception:
                    header_ok = False
            if new_file or not header_ok:
                self._rebuild_csv()
            else:
                with sqlite3.connect(self.db_path) as conn:
                    same_bvid = conn.execute(
                        "SELECT ts,action,status,video_id,title,url,local_path,bvid,detail,channel,meta "
                        "FROM history WHERE bvid=? AND id!=?", (base_row[7], rec_id)).fetchall()
                fallback = self.dtime_map(same_bvid).get(base_row[7], 0) if base_row[7] else 0
                with open(self.csv_path, "a", newline="", encoding="utf-8-sig") as f:
                    w = csv.writer(f)
                    w.writerow(base_row + (self._csv_publish(
                        meta_text, detail, base_row[7], fallback,
                        base_row[0], base_row[1], base_row[2]),))
        return rec_id

    def query(self, limit=500):
        """返回 11 列：原 10 列 + 发布时间（由 meta/detail/记录时间解析，不新增数据库列）。"""
        with sqlite3.connect(self.db_path) as conn:
            cur = conn.execute("""
                SELECT ts,action,status,video_id,title,url,local_path,bvid,detail,channel,meta
                FROM history ORDER BY id DESC LIMIT ?
            """, (limit,))
            rows = cur.fetchall()
        fallback = self.dtime_map(rows)
        return [tuple(r[:10]) + (self._csv_publish(
            r[10], r[8], r[7], fallback.get(r[7], 0), r[0], r[1], r[2]),)
                for r in rows]

    def query_with_id(self, limit=500):
        """返回带数据库 id 的记录，供界面删除/右键重试使用。

        每行: (id, ts, action, status, video_id, title, url, local_path, bvid, detail, channel, meta, task_id)
        """
        with sqlite3.connect(self.db_path) as conn:
            cur = conn.execute("""
                SELECT id,ts,action,status,video_id,title,url,local_path,bvid,detail,channel,meta,task_id
                FROM history ORDER BY id DESC LIMIT ?
            """, (limit,))
            return cur.fetchall()

    def local_video_list(self):
        """聚合下载记录 -> 本地视频列表。

        每条 dict: title, channel, url, video_id, local_path, downloaded,
                   uploaded(bool), bvid, publish_time(Unix秒), local_exists(bool)
        同一视频（按 video_id 或 local_path）只保留最新一条下载记录；
        已上传状态与发布时间来自「上传/B站」成功记录（按 video_id 或 local_path 匹配）。
        """
        rows = self.query_with_id(limit=100000)   # 最新在前，含 meta
        # dtime_map 需要 bvid=7, detail=8, meta=10 的行格式，故去掉首列 id
        dmap = self.dtime_map([r[1:] for r in rows])
        uploads = {}
        for r in rows:
            # r: id,ts,action,status,video_id,title,url,local_path,bvid,detail,channel,meta,task_id
            if "上传" in (r[2] or "") and r[3] == "成功":
                pub, src = (self.publish_source(r[11], r[9], r[1], r[2], r[3])
                            if r[8] else (0, ""))
                if not pub and r[8] and dmap.get(r[8], 0):
                    pub, src = dmap[r[8]], "定时计划发布时间"
                item = (r[8] or "", pub, src)
                if r[4] and ("id", r[4]) not in uploads:
                    uploads[("id", r[4])] = item
                if r[7]:
                    pkey = ("path", os.path.abspath(r[7]))
                    if pkey not in uploads:
                        uploads[pkey] = item
        seen = set()
        out = []
        for r in rows:
            if "下载" not in (r[2] or "") or r[3] != "成功":
                continue
            key = r[4] or (os.path.abspath(r[7]) if r[7] else r[5])
            if key in seen:
                continue
            seen.add(key)
            path = r[7] or ""
            up_id = uploads.get(("id", r[4])) if r[4] else None
            up_path = uploads.get(("path", os.path.abspath(path))) if path else None
            uploaded = bool(up_id or up_path)
            bvid, publish_ts, publish_src = up_id or up_path or ("", 0, "")
            out.append({
                "title": r[5] or "",
                "channel": r[10] or "",
                "url": r[6] or "",
                "video_id": r[4] or "",
                "local_path": path,
                "downloaded": True,
                "uploaded": uploaded,
                "bvid": bvid,
                "publish_time": publish_ts,
                "publish_source": publish_src,
                "local_exists": bool(path) and os.path.isfile(path),
            })
        return out

    def update_record(self, record_id, status=None, detail=None, ts=None, meta=None):
        """更新一条永久记录的状态/详情/时间/元数据（用于「等待」任务完成后原地更新，避免残留过期的等待记录）。

        传 None 的字段保持不变；更新成功后重建 CSV，返回是否命中记录。
        """
        if not record_id:
            return False
        fields, vals = [], []
        if ts is not None:
            fields.append("ts=?")
            vals.append(ts)
        if status is not None:
            fields.append("status=?")
            vals.append(status)
        if detail is not None:
            fields.append("detail=?")
            vals.append(detail)
        if meta is not None:
            meta_text = meta if isinstance(meta, str) else json.dumps(meta, ensure_ascii=False)
            fields.append("meta=?")
            vals.append(meta_text)
        if not fields:
            return False
        vals.append(int(record_id))
        with self._lock:
            with sqlite3.connect(self.db_path) as conn:
                cur = conn.execute("UPDATE history SET %s WHERE id=?" % ",".join(fields), vals)
                changed = cur.rowcount > 0
                conn.commit()
        if changed:
            self._rebuild_csv()
        return changed

    def delete(self, record_id):
        """删除单条永久记录，并同步重建 CSV。"""
        with self._lock:
            with sqlite3.connect(self.db_path) as conn:
                conn.execute("DELETE FROM history WHERE id=?", (record_id,))
                conn.commit()
        self._rebuild_csv()

    def delete_many(self, ids):
        """批量删除多条记录。"""
        ids = list(ids)
        if not ids:
            return 0
        with self._lock:
            with sqlite3.connect(self.db_path) as conn:
                conn.executemany("DELETE FROM history WHERE id=?", [(i,) for i in ids])
                conn.commit()
        self._rebuild_csv()
        return len(ids)

    def delete_download_records_for_entries(self, entries):
        """删除本地视频列表条目对应的「下载成功」永久记录（上传/字幕等其他记录保留）。

        用于本地文件已删除条目的「删除该条目」和「清除全部本地已删除记录」。
        entries: local_video_list() 风格的 dict 列表（至少含 video_id / local_path）。
        返回实际删除的记录条数。
        """
        vids = set()
        paths = set()
        for e in entries or []:
            vid = str(e.get("video_id") or "").strip()
            if vid:
                vids.add(vid)
            lp = str(e.get("local_path") or "").strip()
            if lp:
                paths.add(os.path.abspath(lp))
        if not vids and not paths:
            return 0
        rows = self.query_with_id(limit=1000000)
        ids = []
        for r in rows:
            # r: id,ts,action,status,video_id,title,url,local_path,bvid,detail,channel
            action = r[2] or ""
            status = r[3] or ""
            if "下载" not in action or "上传" in action or status != "成功":
                continue
            vid = (r[4] or "").strip()
            lp = (r[7] or "").strip()
            if (vid and vid in vids) or (lp and os.path.abspath(lp) in paths):
                ids.append(r[0])
        if not ids:
            return 0
        self.delete_many(ids)
        return len(ids)

    def clear(self):
        """清空全部永久记录。"""
        with self._lock:
            with sqlite3.connect(self.db_path) as conn:
                conn.execute("DELETE FROM history")
                conn.commit()
        self._rebuild_csv()

    def backfill_scheduled_detail(self):
        """旧版投稿记录详情只有「投稿成功」时，按同 BV 号关联记录补上实际定时发布时间。

        幂等：已含「定时发布时间」或 meta 明确记为立即发布（0）的记录不会改动。
        """
        with sqlite3.connect(self.db_path) as conn:
            rows = conn.execute(
                "SELECT id,bvid,detail,meta FROM history ORDER BY id").fetchall()
        dmap = self.dtime_map([(r[0], "", "", "", "", "", "", r[1], r[2], "", r[3])
                               for r in rows])
        changed = False
        updates = []
        for rid, bvid, detail, meta in rows:
            if not bvid or not detail or "定时发布时间" in detail:
                continue
            clean = re.sub(r"^\[#\d+\]\s*", "", str(detail).strip())
            if clean != "投稿成功":
                continue
            ts = dmap.get(bvid, 0)
            if not ts:
                continue
            new_detail = "%s（定时发布时间 %s）" % (detail, self.format_scheduled_time(ts))
            updates.append((new_detail, rid))
        if updates:
            with sqlite3.connect(self.db_path) as conn:
                conn.executemany("UPDATE history SET detail=? WHERE id=?", updates)
                conn.commit()
            changed = True
            self._rebuild_csv()
        return len(updates) if changed else 0

    def ensure_csv_columns(self):
        """旧版本 CSV 缺少新列或表头仍为「定时发布时间」时自动重建，保证与界面列一致。"""
        try:
            if not os.path.isfile(self.csv_path):
                self._rebuild_csv()
                return
            with open(self.csv_path, "r", encoding="utf-8-sig") as f:
                first = f.readline().strip()
            header = next(csv.reader([first])) if first else []
            if len(header) != len(COLUMNS) or header[-1] != "发布时间":
                self._rebuild_csv()
        except Exception:
            try:
                self._rebuild_csv()
            except Exception:
                pass

    def _rebuild_csv(self):
        """从数据库重新生成 CSV，保证与删除后的数据一致。"""
        with sqlite3.connect(self.db_path) as conn:
            rows = conn.execute("""
                SELECT ts,action,status,video_id,title,url,local_path,bvid,detail,channel,meta
                FROM history ORDER BY id DESC
            """).fetchall()
        fallback = self.dtime_map(rows)
        out = [tuple(r[:10]) + (self._csv_publish(
            r[10], r[8], r[7], fallback.get(r[7], 0), r[0], r[1], r[2]),)
               for r in rows]
        with open(self.csv_path, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            w.writerow([c[1] for c in COLUMNS])
            w.writerows(out)

    def export_csv(self, path):
        rows = self.query(limit=100000)
        with open(path, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            w.writerow([c[1] for c in COLUMNS])
            w.writerows(rows)
        return path


class ConfigStore:
    DEFAULTS = {
        "proxy_ip": "127.0.0.1",
        "proxy_port": "10808",
        "keyword": "d2r speedrun",
        "channel": "",
        "count": "20",
        "date_filter": "",
        "save_dir": "",
        "cookie": "",
        "tid": "171",
        "upload_line": "AUTO",
        "cookies_file": "",
        "browser": "不使用",
        "quality": "best(最高)",
        "subtitle_mode": "none",
        "upload_subtitle": "true",
        "no_proxy": "false",
        "cookie_enabled": "true",
        "download_retries": "5",
        "desktop_notify": "true",
        "auto_shutdown": "false",
        "last_task_id": "0",
    }

    def __init__(self, directory=None):
        self.dir = directory or data_dir()
        os.makedirs(self.dir, exist_ok=True)
        self.path = os.path.join(self.dir, CONFIG_NAME)

    def load(self):
        data = dict(self.DEFAULTS)
        try:
            if os.path.isfile(self.path):
                with open(self.path, "r", encoding="utf-8") as f:
                    data.update(json.load(f) or {})
        except Exception:
            pass
        return data

    def save(self, data):
        try:
            with open(self.path, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
