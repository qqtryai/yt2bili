# -*- coding: utf-8 -*-
"""永久日志与配置存储。

- 所有下载/上传事件写入 SQLite（history.db），同时追加到 CSV（history.csv）便于用 Excel 打开。
- 配置保存在 config.json，界面设置下次启动自动恢复。
"""
import os
import csv
import json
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
    ("channel", "频道"),
]


class HistoryStore:
    def __init__(self, directory=None):
        self.dir = directory or data_dir()
        os.makedirs(self.dir, exist_ok=True)
        self.db_path = os.path.join(self.dir, DB_NAME)
        self.csv_path = os.path.join(self.dir, CSV_NAME)
        self._lock = threading.Lock()
        self._init_db()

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

    def add(self, action, status, video_id="", title="", url="",
            local_path="", bvid="", detail="", channel="", meta="", task_id=""):
        """新增一条永久记录，返回新记录自增 id。

        meta: 可选；dict 或 JSON 字符串，保存本次操作的附加设置（如上传投稿设置），
              仅写入 SQLite（CSV 保持原 10 列，方便 Excel 打开）。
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
                with open(self.csv_path, "a", newline="", encoding="utf-8-sig") as f:
                    w = csv.writer(f)
                    w.writerow(base_row)
        return rec_id

    def query(self, limit=500):
        with sqlite3.connect(self.db_path) as conn:
            cur = conn.execute("""
                SELECT ts,action,status,video_id,title,url,local_path,bvid,detail,channel
                FROM history ORDER BY id DESC LIMIT ?
            """, (limit,))
            return cur.fetchall()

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
                   uploaded(bool), bvid, local_exists(bool)
        同一视频（按 video_id 或 local_path）只保留最新一条下载记录；
        已上传状态来自「上传/B站」成功记录（按 video_id 或 local_path 匹配）。
        """
        rows = self.query(limit=100000)   # 最新在前
        uploads = {}
        for r in rows:
            # r: ts,action,status,video_id,title,url,local_path,bvid,detail,channel
            if "上传" in (r[1] or "") and r[2] == "成功":
                if r[3]:
                    uploads[("id", r[3])] = r[7] or ""
                if r[6]:
                    uploads[("path", os.path.abspath(r[6]))] = r[7] or ""
        seen = set()
        out = []
        for r in rows:
            if "下载" not in (r[1] or "") or r[2] != "成功":
                continue
            key = r[3] or os.path.abspath(r[6]) if r[6] else r[4]
            if key in seen:
                continue
            seen.add(key)
            path = r[6] or ""
            uploaded = (("id", r[3]) in uploads if r[3] else False) or \
                       (("path", os.path.abspath(path)) in uploads if path else False)
            bvid = ""
            if r[3] and ("id", r[3]) in uploads:
                bvid = uploads[("id", r[3])]
            if not bvid and path and ("path", os.path.abspath(path)) in uploads:
                bvid = uploads[("path", os.path.abspath(path))]
            out.append({
                "title": r[4] or "",
                "channel": r[9] or "",
                "url": r[5] or "",
                "video_id": r[3] or "",
                "local_path": path,
                "downloaded": True,
                "uploaded": uploaded,
                "bvid": bvid,
                "local_exists": bool(path) and os.path.isfile(path),
            })
        return out

    def update_record(self, record_id, status=None, detail=None, ts=None):
        """更新一条永久记录的状态/详情/时间（用于「等待」任务完成后原地更新，避免残留过期的等待记录）。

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

    def _rebuild_csv(self):
        """从数据库重新生成 CSV，保证与删除后的数据一致。"""
        with sqlite3.connect(self.db_path) as conn:
            rows = conn.execute("""
                SELECT ts,action,status,video_id,title,url,local_path,bvid,detail,channel
                FROM history ORDER BY id DESC
            """).fetchall()
        with open(self.csv_path, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            w.writerow([c[1] for c in COLUMNS])
            w.writerows(rows)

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
