# -*- coding: utf-8 -*-
"""主界面：YouTube 搜索/下载 + B站投稿 全流程图形界面。"""
import os
import re
import sys
import json
import time
import platform
import subprocess
import threading
import webbrowser
import importlib.metadata
from datetime import datetime, timedelta

from PySide6.QtCore import Qt, QTime, QDateTime, QTimer, QEvent, Signal
from PySide6.QtWidgets import (
    QMainWindow, QWidget, QTabWidget, QVBoxLayout, QHBoxLayout, QFormLayout,
    QGridLayout, QGroupBox, QLabel, QLineEdit, QPushButton, QSpinBox,
    QCheckBox, QTableWidget, QTableWidgetItem, QHeaderView, QComboBox,
    QProgressBar, QTextEdit, QFileDialog, QAbstractItemView,
    QDateTimeEdit, QSplitter, QScrollArea, QFrame, QToolButton, QMenu,
    QApplication, QSizePolicy, QSystemTrayIcon, QStyle, QDialog, QMessageBox,
)
from PySide6.QtGui import QAction, QFont, QColor, QPalette, QIcon, QBrush

from ..backend.paths import app_dir, data_dir, vendor_ffmpeg, vendor_js_runtime, app_icon_path
from ..backend.store import HistoryStore, ConfigStore
from ..backend.bili_client import COMMON_TIDS, parse_cookie
from ..backend.youtube_client import (
    parse_date_filter, format_label, resolve_video_format, QUALITY_LABELS,
    parse_video_ref,
)
from ..backend.subtitle import find_srt_for_video, detect_subtitle_lan, SUBTITLE_LAN_DOCS
from .workers import (SearchWorker, DownloadWorker, VerifyWorker, UploadWorker,
                      ProbeWorker, SubtitleUploadWorker, PendingSubtitleBatchWorker,
                      PublishTimeWorker)
from .toast import ToastManager
from .input_history import HistoryComboBox, InputHistoryStore
from .tray_status import TrayStatusController

# 下载设置「清晰度」的基础预设（未查询过清晰度/未单独选择的视频使用；默认最高画质）
COARSE_QUALITIES = [
    ("最高画质（默认）", "best"),
    ("1080p（按分辨率上限）", "1080p"),
    ("720p（按分辨率上限）", "720p"),
    ("480p（按分辨率上限）", "480p"),
    ("360p（按分辨率上限）", "360p"),
    ("240p（按分辨率上限）", "240p"),
    ("仅音频（只下载音频）", "audio"),
]
QUALITY_LABEL_BY_KEY = {k: label for label, k in COARSE_QUALITIES}


APP_TITLE = "YT → B站 搬运工具  v1.0"

COOKIE_GUIDE = """<h3>如何获取 B站 Cookie（用于投稿）</h3>
<p>本工具使用<b>浏览器 Cookie</b>调用网页投稿接口（个人用户唯一可行方案）。
B站官方「开放平台」API 仅对企业/机构开放，个人无法申请，详见 README。</p>
<ol>
<li>用 <b>Edge / Chrome</b> 登录 <a href="https://www.bilibili.com">bilibili.com</a>。</li>
<li>按 <b>F12</b> 打开开发者工具 → 顶部选 <b>网络(Network)</b> → 刷新页面。</li>
<li>点任意一条请求 → <b>请求标头(Request Headers)</b> → 找到 <b>Cookie</b> 一栏。</li>
<li>右键该栏 → <b>复制值</b>，把整串粘贴到本界面的「B站账号 Cookie」输入框。</li>
</ol>
<p>必须包含这些字段：<code>SESSDATA</code>、<code>bili_jct</code>、<code>DedeUserID</code>。
粘贴后点击「验证登录」确认有效。</p>
<p style="color:#c0392b"><b>注意：</b>Cookie 含登录凭证，等同账号密码，请勿泄露或发给他人。
工具仅在本机保存于 config.json。</p>

<h3>分区编号 tid 说明</h3>
<p>常用分区已在下拉菜单中列出。更多分区见
<a href="https://github.com/biliup/biliup/wiki">biliup Wiki</a>。</p>

<h3>定时发布</h3>
<p>勾选「定时发布」并选择时间，需距当前时间 <b>2 小时 ~ 15 天</b>，
否则 B站会自动改为立即发布。</p>
"""


def proxy_url(ip, port):
    ip = (ip or "").strip()
    port = (port or "").strip()
    if not ip or not port:
        return None
    return "http://%s:%s" % (ip, port)


def make_header_resizable(table, widths):
    """统一设置表头：所有列都允许拖拽调整宽度（Interactive），并给一组初始列宽。

    说明：之前部分列设成了 Fixed / Stretch，导致那些列不能手动拖动宽窄；
    现在统一为 Interactive，任何列都能拖，初始宽度仍然合适。
    """
    header = table.horizontalHeader()
    header.setSectionResizeMode(QHeaderView.Interactive)
    header.setStretchLastSection(False)
    header.setMinimumSectionSize(40)
    for col, w in enumerate(widths):
        table.setColumnWidth(col, w)


def make_cell(text, tooltip=None, color=None):
    """创建表格单元格：默认把完整文本作为 tooltip（内容被截断时悬停可看全）。"""
    text = "" if text is None else str(text)
    item = QTableWidgetItem(text)
    item.setToolTip(text if tooltip is None else tooltip)
    if color is not None:
        item.setForeground(color)
    return item


def get_package_version(dist_name):
    """读取已安装 Python 包的版本，缺失时返回 None。"""
    try:
        return importlib.metadata.version(dist_name)
    except Exception:
        return None


def get_ffmpeg_version():
    """返回内置 ffmpeg 的版本描述（第一行）。不会弹出控制台黑框。"""
    exe = vendor_ffmpeg()
    if not exe or not os.path.isfile(exe):
        return "未找到内置 ffmpeg"
    kwargs = {}
    if os.name == "nt":
        kwargs["creationflags"] = 0x08000000   # CREATE_NO_WINDOW
        try:
            si = subprocess.STARTUPINFO()
            si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            kwargs["startupinfo"] = si
        except Exception:
            pass
    try:
        p = subprocess.run([exe, "-version"], capture_output=True, text=True,
                           timeout=8, **kwargs)
        out = (p.stdout or p.stderr or "").strip()
        first = out.splitlines()[0].strip() if out else ""
        return first or "未知版本"
    except Exception as e:
        return "获取失败: %s" % e


def get_js_runtime_version():
    """返回内置 JS 求解运行时（QuickJS/Node）的版本描述。"""
    exe = vendor_js_runtime()
    if not exe or not os.path.isfile(exe):
        return "未找到内置 JS 运行时（下载将失败）"
    name = "Node.js" if os.path.basename(exe).lower().startswith("node") else "QuickJS"
    kwargs = {}
    if os.name == "nt":
        kwargs["creationflags"] = 0x08000000   # CREATE_NO_WINDOW
        try:
            si = subprocess.STARTUPINFO()
            si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            kwargs["startupinfo"] = si
        except Exception:
            pass
    try:
        p = subprocess.run([exe, "--version"], capture_output=True, text=True,
                           timeout=8, **kwargs)
        out = (p.stdout or p.stderr or "").strip()
        first = out.splitlines()[0].strip() if out else ""
        return "%s %s" % (name, first or "(版本未知)")
    except Exception as e:
        return "%s (版本读取失败: %s)" % (name, e)


def collect_about_rows():
    """收集「关于」页显示的软件与运行环境信息，返回 [(项目, 内容), ...]。"""
    rows = [
        ("软件", APP_TITLE),
        ("作者", "felix"),
        ("邮箱", "xeroncn@qq.com"),
        ("GitHub", "https://github.com/qqtryai/yt2bili"),
        ("网站", "https://qqtryai.github.io/p/yt2bili/"),
        ("Python 版本", "%s (%s, %d bit)" % (
            platform.python_version(), platform.python_implementation(),
            64 if sys.maxsize > 2 ** 32 else 32)),
        ("运行方式", "打包 exe（免安装）" if getattr(sys, "frozen", False) else "Python 源码运行"),
    ]
    # Qt / PySide6
    try:
        from PySide6.QtCore import qVersion
        rows.append(("Qt 运行时", qVersion()))
    except Exception:
        pass
    # 主要依赖库
    pkgs = [
        ("PySide6", "PySide6"),
        ("shiboken6", "shiboken6"),
        ("yt-dlp", "yt-dlp"),
        ("yt-dlp-ejs（JS 挑战求解脚本）", "yt-dlp-ejs"),
        ("requests", "requests"),
        ("urllib3", "urllib3"),
        ("certifi", "certifi"),
        ("charset-normalizer", "charset-normalizer"),
        ("idna", "idna"),
        ("Pillow", "pillow"),
        ("brotli", "Brotli"),
        ("websockets", "websockets"),
        ("mutagen", "mutagen"),
    ]
    for label, dist in pkgs:
        ver = get_package_version(dist)
        if ver:
            rows.append((label, ver))
    # 打包工具（源码环境才有，exe 内不含）
    if not getattr(sys, "frozen", False):
        ver = get_package_version("pyinstaller")
        if ver:
            rows.append(("PyInstaller（打包工具）", ver))
    rows.append(("FFmpeg", get_ffmpeg_version()))
    rows.append(("JS 运行时（YouTube 挑战求解）", get_js_runtime_version()))
    rows.append(("操作系统", platform.platform()))
    rows.append(("数据目录", data_dir()))
    return rows


class DownloadQueueDialog(QDialog):
    """非模态「下载队列」窗口：实时显示当前/最近一次批量下载每项的状态与进度。"""

    retry_failed_requested = Signal(bool)   # 是否「一直重试直到全部成功」

    STATE_COLORS = {
        "等待中": "#888888",
        "下载中": "#2B6CB0",
        "成功": "#1E8449",
        "失败": "#C0392B",
    }
    FINAL_STATES = ("成功", "失败")

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("下载队列")
        self.setModal(False)
        self.resize(960, 380)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(6)
        self.lbl_summary = QLabel("暂无下载任务")
        lay.addWidget(self.lbl_summary)
        self.tbl = QTableWidget(0, 7)
        self.tbl.setHorizontalHeaderLabels(["任务ID", "序号", "标题", "状态", "进度", "画质/格式", "说明"])
        make_header_resizable(self.tbl, [66, 46, 260, 66, 56, 110, 300])
        self.tbl.verticalHeader().setVisible(False)
        self.tbl.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.tbl.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.tbl.setAlternatingRowColors(True)
        lay.addWidget(self.tbl, 1)
        btn_row = QHBoxLayout()
        btn_row.setContentsMargins(0, 0, 0, 0)
        self.chk_retry_until_done = QCheckBox("一直重试直到全部成功")
        self.chk_retry_until_done.setChecked(False)
        self.chk_retry_until_done.setToolTip(
            "勾选后点「重新运行所有失败任务」：每轮队列结束后若仍有失败项，会自动用新队列继续重试，\n"
            "直到全部成功；取消勾选即可在本轮结束后停止。默认不勾选。")
        btn_row.addWidget(self.chk_retry_until_done)
        btn_row.addStretch(1)
        self.btn_retry_failed = QPushButton("重新运行所有失败任务")
        self.btn_retry_failed.setEnabled(False)
        self.btn_retry_failed.clicked.connect(
            lambda: self.retry_failed_requested.emit(self.chk_retry_until_done.isChecked()))
        btn_row.addWidget(self.btn_retry_failed)
        lay.addLayout(btn_row)
        hint = QLabel("队列实时更新（等待中 / 下载中 / 成功 / 失败），并保存到 data/download_queue.json，"
                      "重开软件后仍显示最后一次队列；队列全部结束后可将失败条目组成新队列重跑"
                      "（每次重跑分配新的递增任务ID，沿用该队列的清晰度、字幕、保存目录与代理）。"
                      "关闭本窗口不影响下载。")
        hint.setStyleSheet("color:#888; font-size:11px;")
        hint.setWordWrap(True)
        lay.addWidget(hint)
        self._retry_count = 0

    def set_queue(self, queue, running=False):
        queue = list(queue or [])
        counts = {"等待中": 0, "下载中": 0, "成功": 0, "失败": 0}
        for q in queue:
            st = q.get("state") or "等待中"
            counts[st] = counts.get(st, 0) + 1
        if queue:
            tid = queue[0].get("task_id") or ""
            prefix = ("任务 #%s：" % tid) if tid else ""
            self.lbl_summary.setText(
                "%s共 %d 个任务：等待中 %d · 下载中 %d · 成功 %d · 失败 %d" % (
                    prefix, len(queue), counts.get("等待中", 0), counts.get("下载中", 0),
                    counts.get("成功", 0), counts.get("失败", 0)))
        else:
            self.lbl_summary.setText("暂无下载任务")
        self.tbl.setRowCount(len(queue))
        for i, q in enumerate(queue):
            st = q.get("state") or "等待中"
            color = QColor(self.STATE_COLORS.get(st, "#888888"))
            title = str(q.get("title") or q.get("id") or "")
            self.tbl.setItem(i, 0, make_cell(str(q.get("task_id") or "—")))
            self.tbl.setItem(i, 1, make_cell(str(q.get("seq", i + 1))))
            self.tbl.setItem(i, 2, make_cell(title, "完整标题：\n" + title))
            self.tbl.setItem(i, 3, make_cell(st, "下载状态：%s" % st, color))
            pct = int(q.get("progress") or 0)
            self.tbl.setItem(i, 4, make_cell("%d%%" % pct, "当前视频下载进度：%d%%" % pct, color))
            self.tbl.setItem(i, 5, make_cell(str(q.get("format_desc") or "—")))
            detail = str(q.get("detail") or "")
            self.tbl.setItem(i, 6, make_cell(detail, detail))

        # 仅在「所有任务已结束 + 存在失败项 + 当前没有下载线程」时允许重跑
        failed = counts.get("失败", 0)
        all_done = bool(queue) and all(
            (q.get("state") or "等待中") in self.FINAL_STATES for q in queue)
        can_retry = all_done and failed > 0 and not running
        self._retry_count = failed if can_retry else 0
        self.btn_retry_failed.setEnabled(can_retry)
        if can_retry:
            self.btn_retry_failed.setText("重新运行所有失败任务（%d）" % failed)
            self.btn_retry_failed.setToolTip(
                "把当前队列中的 %d 个失败条目组成新的下载队列运行（新任务ID），窗口将切换为新队列并实时更新状态" % failed)
        else:
            self.btn_retry_failed.setText("重新运行所有失败任务")
            if running:
                reason = "下载队列正在运行，等所有任务结束后可用"
            elif not queue:
                reason = "暂无下载任务"
            elif not all_done:
                reason = "队列尚未全部结束"
            else:
                reason = "当前队列没有失败任务"
            self.btn_retry_failed.setToolTip(reason)


class ShutdownCountdownDialog(QDialog):
    """任务结束后 5 分钟自动关机倒计时窗口，可随时点「取消关机」中止。"""

    cancel_requested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("自动关机倒计时")
        self.setModal(False)
        self.resize(430, 130)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(8)
        self.lbl = QLabel("")
        self.lbl.setWordWrap(True)
        lay.addWidget(self.lbl)
        row = QHBoxLayout()
        row.addStretch(1)
        btn_cancel = QPushButton("取消关机")
        btn_cancel.clicked.connect(self.cancel_requested.emit)
        row.addWidget(btn_cancel)
        lay.addLayout(row)

    def set_remaining(self, seconds):
        m, s = divmod(max(0, int(seconds)), 60)
        self.lbl.setText("所有下载 / 上传任务已结束，系统将在 <b>%02d:%02d</b> 后自动关机。<br>"
                         "如需继续使用电脑，请点击「取消关机」。" % (m, s))

    def closeEvent(self, event):
        self.cancel_requested.emit()
        super().closeEvent(event)


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(APP_TITLE)
        self.resize(1180, 860)
        self.history = HistoryStore()
        try:
            self.history.backfill_scheduled_detail()
        except Exception:
            pass
        self.input_history = InputHistoryStore(os.path.join(data_dir(), "input_history.json"))
        self.cfg_store = ConfigStore()
        self.cfg = self.cfg_store.load()
        self.search_results = []
        self.downloaded_files = []   # list of dict(path,title,id,url,size)
        self.workers = []
        self._last_download_progress = 0
        self._upload_title = ""
        self._upload_ctx = {}
        self._history_rows = []
        self._local_visible = []
        self._tray_icon = None
        self._tray_status = None
        self._tray_status_action = None
        icon_path = app_icon_path()
        self._app_icon = QIcon(icon_path) if icon_path else QIcon()
        if icon_path:
            self.setWindowIcon(self._app_icon)
        # 日志分组：一次按钮操作 = 一个组，同组同背景色，组间交替双色
        self._log_group_index = -1
        self._log_bg = "#FFFFFF"
        self._history_ids = []   # 历史表格行号 -> 数据库 id
        self._video_status = {}  # video_id -> {"downloaded":bool, "uploaded":bool}
        self._quality_key = "best"        # 默认清晰度预设（未查询/未单独选择时使用）
        self._quality_detail_row = -1     # 清晰度下拉框当前展示的明细属于哪一行（-1=预设模式）
        self._pending_tasks = []          # 待稿件审核通过后自动补传的字幕任务
        self._pending_polling = False
        self._pending_timer = None
        self._toasts = ToastManager()     # 右下角桌面通知（不依赖系统通知设置）
        self._download_queue = []         # 当前/最近一次下载队列快照
        self._download_queue_settings = {}  # 该队列的运行参数（供重跑失败任务沿用）
        self._download_worker_running = False
        self._last_task_id = 0               # 递增任务ID（持久化在 config.json）
        self._auto_retry_failed = False      # 重跑失败时是否一直重试到全部成功
        self._shutdown_deadline = 0          # 自动关机倒计时截止 Unix 时间（0=未倒计时）
        self._shutdown_dialog = None
        self._force_quit = False          # 托盘「退出」/自动关机时强制真正退出，不走隐藏到托盘
        self._had_active_tasks = False
        self._shutdown_tick = QTimer(self)
        self._shutdown_tick.timeout.connect(self._on_shutdown_tick)
        # 每 30 秒只重绘两个列表的「发布时间」列：到点自动由红转绿，不重建整表
        self._history_sched_timer = QTimer(self)
        self._history_sched_timer.timeout.connect(self._refresh_publish_columns)
        self._queue_dialog = None
        self._download_batch_total = 0
        self._history_view_rows = []      # 历史表格当前显示行（已按筛选）
        self._publish_color_state = {}    # 记录ID -> 发布时间是否已到（用于只重绘变化行）
        self._local_publish_state = {}    # 本地列表行号 -> 发布时间是否已到
        self._upload_meta = {}            # 本次投稿设置（失败时写入永久记录，供右键重传）

        self._build_ui()
        self._init_tray()
        self.setMinimumSize(1080, 730)
        self._load_config()
        self._local_entries = []
        self._refresh_history()
        self._refresh_downloaded_combo()
        self.refresh_local_videos()
        self._restore_last_search()
        self._restore_download_queue()
        self._init_pending_subtitles()
        self._shutdown_tick.start(1000)
        self._history_sched_timer.start(30000)

    # ==================== UI 构建 ====================
    def _build_ui(self):
        tabs = QTabWidget()
        self.tabs = tabs
        self.setCentralWidget(tabs)

        tabs.addTab(self._tab_search(), "① 搜索与下载")
        tabs.addTab(self._tab_upload(), "② 上传到 B站")
        tabs.addTab(self._tab_history(), "③ 日志记录")
        tabs.addTab(self._tab_about(), "④ 关于")

        self.status = self.statusBar()
        self.status.showMessage("就绪 | 数据目录: " + data_dir())

    # ---------- 标签页 1：搜索与下载 ----------
    def _tab_search(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(8, 6, 8, 6)
        lay.setSpacing(4)

        # 代理设置
        g_proxy = QGroupBox("代理服务器设置（访问 YouTube 需要）")
        p = QGridLayout(g_proxy)
        p.setContentsMargins(8, 4, 8, 4)
        p.setHorizontalSpacing(6)
        p.setVerticalSpacing(3)
        p.addWidget(QLabel("代理 IP:"), 0, 0)
        self.ed_ip = QLineEdit("127.0.0.1")
        self.ed_ip.setMaximumWidth(180)
        p.addWidget(self.ed_ip, 0, 1)
        p.addWidget(QLabel("端口:"), 0, 2)
        self.ed_port = QLineEdit("10808")
        self.ed_port.setMaximumWidth(90)
        p.addWidget(self.ed_port, 0, 3)
        self.btn_test_proxy = QPushButton("测试代理")
        self.btn_test_proxy.clicked.connect(self.test_proxy)
        p.addWidget(self.btn_test_proxy, 0, 4)
        self.chk_no_proxy = QCheckBox("不使用代理（直连）")
        self.chk_no_proxy.setToolTip("勾选后所有 YouTube 请求直连，不走上面的代理；默认使用代理")
        self.chk_no_proxy.toggled.connect(self.on_no_proxy_toggled)
        p.addWidget(self.chk_no_proxy, 0, 5)
        lbl_yt_login = QLabel("YouTube 登录(可选):")
        lbl_yt_login.setToolTip("可选：遇机器人验证时，选择已登录 YouTube 的浏览器读取 Cookie；也可用右侧 Cookie 文件。")
        p.addWidget(lbl_yt_login, 1, 0)
        self.cb_browser = QComboBox()
        self.cb_browser.addItem("不使用（关闭 Cookie）", None)
        for _b in ("edge", "chrome", "firefox", "brave", "chromium"):
            self.cb_browser.addItem(_b, _b)
        self.cb_browser.setToolTip("选择已登录 YouTube 的浏览器，读取其 Cookie；\n要完全不使用 Cookie，请选「不使用（关闭 Cookie）」或取消下方「使用 Cookie」。")
        p.addWidget(self.cb_browser, 1, 1)
        p.addWidget(QLabel("或 Cookie 文件:"), 1, 2)
        self.ed_cookies_file = QLineEdit()
        self.ed_cookies_file.setPlaceholderText("Netscape 格式 cookies.txt（点 ? 看导出说明）")
        self.ed_cookies_file.setToolTip("Cookie 文件优先于左侧浏览器 Cookie。\n注意：仅清空本输入框 ≠ 关闭 Cookie —— 若左侧选了浏览器，仍会读取该浏览器 Cookie。\n要完全不用 Cookie：取消下方「使用 Cookie」或左侧选「不使用（关闭 Cookie）」。")
        p.addWidget(self.ed_cookies_file, 1, 3)
        btn_cookie = QPushButton("浏览...")
        btn_cookie.clicked.connect(self.pick_cookies_file)
        btn_cookie_clear = QPushButton("清除")
        btn_cookie_clear.setToolTip("清空 Cookie 文件路径（只清文件；要停用浏览器 Cookie 请取消「使用 Cookie」）")
        btn_cookie_clear.clicked.connect(self.clear_cookies_file)
        btn_cookie_help = QToolButton()
        btn_cookie_help.setText("?")
        btn_cookie_help.setToolTip("Cookie 文件说明（从浏览器导出 Netscape 格式 cookies.txt，用于下载高清视频时通过 YouTube 登录验证）")
        btn_cookie_help.clicked.connect(self.show_cookie_file_help)
        cbox = QHBoxLayout()
        cbox.setContentsMargins(0, 0, 0, 0)
        cbox.setSpacing(4)
        cbox.addWidget(btn_cookie)
        cbox.addWidget(btn_cookie_clear)
        cbox.addWidget(btn_cookie_help)
        p.addLayout(cbox, 1, 4, 1, 2)
        self.chk_cookie = QCheckBox("使用 Cookie（取消勾选 = 完全不用任何 Cookie）")
        self.chk_cookie.setChecked(True)
        self.chk_cookie.setToolTip("总开关：取消勾选后忽略上面的浏览器与 Cookie 文件，按未登录状态访问 YouTube。\n默认勾选；有 Cookie 时用于下载/查询清晰度通过登录验证。")
        self.chk_cookie.toggled.connect(self._on_cookie_ui_changed)
        p.addWidget(self.chk_cookie, 2, 0, 1, 3)
        self.lbl_cookie_mode = QLabel("")
        self.lbl_cookie_mode.setToolTip("当前实际生效的 Cookie 来源")
        p.addWidget(self.lbl_cookie_mode, 2, 3, 1, 3)
        self.ed_cookies_file.textChanged.connect(self._on_cookie_ui_changed)
        self.cb_browser.currentIndexChanged.connect(self._on_cookie_ui_changed)
        lay.addWidget(g_proxy)

        # 搜索条件（两行：关键词/频道 + 数量/时间过滤）
        g_search = QGroupBox("搜索条件")
        s = QGridLayout(g_search)
        s.setContentsMargins(8, 4, 8, 4)
        s.setHorizontalSpacing(6)
        s.setVerticalSpacing(3)
        s.addWidget(QLabel("关键词 / 视频地址:"), 0, 0)
        self.ed_keyword = HistoryComboBox(self.input_history, "keyword", self, "d2r speedrun")
        self.ed_keyword.setPlaceholderText("关键词，或直接粘贴 YouTube 视频地址（youtu.be/xxx、m.youtube.com/watch?v=xxx 等）")
        self.ed_keyword.setToolTip(
            "1) 普通关键词：在 YouTube 搜索；\n"
            "2) 限定频道（右侧填频道）时：只在该频道内搜索；\n"
            "3) 直接粘贴 YouTube 视频地址（桌面/手机浏览器复制均可，带不带 http(s):// 都行）：\n"
            "   自动识别为单个视频加入搜索结果，不执行关键词搜索。")
        s.addWidget(self.ed_keyword, 0, 1)
        lbl_channel = QLabel("限定频道(可选):")
        lbl_channel.setToolTip("只显示这个频道的搜索结果：可填频道名（如 looter）、@handle、频道主页链接或 UC 开头的频道ID。\n关键词留空则列出频道最新视频；频道内搜索不支持时间过滤器。")
        s.addWidget(lbl_channel, 0, 2)
        self.ed_channel = HistoryComboBox(self.input_history, "channel", self, "")
        self.ed_channel.setPlaceholderText("留空=全站；可填频道名 looter / @handle / 频道链接 / UC频道ID")
        self.ed_channel.setToolTip(
            "只显示这个频道的搜索结果：\n"
            "· 填频道名（如 looter）：自动查找该频道（同名时优先完全匹配，日志会打印选中的频道）；\n"
            "· 填 @handle / https://www.youtube.com/@xxx / /channel/UC...：直接使用该频道；\n"
            "· 关键词留空则列出该频道最新视频；关键词非空则在该频道内按关键词搜索。\n"
            "· 粘贴视频地址时忽略此栏。频道内搜索不支持时间过滤器。")
        s.addWidget(self.ed_channel, 0, 3)

        self.btn_search = QPushButton("搜索 YouTube")
        self.btn_search.setObjectName("primary")
        self.btn_search.clicked.connect(self.do_search)
        s.addWidget(self.btn_search, 0, 4)

        s.addWidget(QLabel("显示数目:"), 1, 0)
        self.sp_count = QSpinBox()
        self.sp_count.setRange(1, 200)
        self.sp_count.setValue(20)
        s.addWidget(self.sp_count, 1, 1, Qt.AlignLeft)
        s.addWidget(QLabel("上传时间过滤器:"), 1, 2)
        self.ed_date = QLineEdit("")
        self.ed_date.setPlaceholderText("留空=全部； today/week/month/year；如 20250101 或 20250101-20250630")
        s.addWidget(self.ed_date, 1, 3)
        self.cb_date_preset = QComboBox()
        self.cb_date_preset.addItems(["预设: 自定义/全部", "今天", "本周(7天)", "本月(30天)", "今年(365天)"])
        self.cb_date_preset.currentIndexChanged.connect(self.on_date_preset)
        s.addWidget(self.cb_date_preset, 1, 4)
        s.setColumnStretch(1, 3)
        s.setColumnStretch(3, 2)
        lay.addWidget(g_search)

        # 结果列表（占据剩余全部高度）
        g_results = QGroupBox("搜索结果（勾选要下载的视频）")
        r = QVBoxLayout(g_results)
        r.setContentsMargins(6, 4, 6, 4)
        r.setSpacing(4)
        self.table = QTableWidget(0, 9)
        self.table.setHorizontalHeaderLabels(["选", "标题", "频道", "上传时间", "时长", "观看数", "状态", "清晰度/预估大小*", "链接"])
        self.table.setToolTip(
            "状态：根据永久记录自动标记「已下载 / 已上传 / 已下载+上传」。\n"
            "清晰度/预估大小*：查询清晰度后，这一列会变成下拉框，可直接为该视频选具体格式（分辨率/帧率/大小/容器/是否含音频）；\n"
            "未查询过的显示「默认最高画质」，下载时按最高画质处理。\n"
            "上传时间：未配置 Cookie 时 YouTube 快速搜索不返回该字段，显示「—」。\n"
            "右键条目可复制地址/标题；已下载过则还可复制本地路径、打开所在文件夹；已上传则可在浏览器打开Bilibili地址。"
        )
        make_header_resizable(self.table, [40, 270, 110, 85, 60, 80, 92, 228, 180])
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setAlternatingRowColors(True)
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self.show_table_context_menu)
        self.table.itemDoubleClicked.connect(self.open_link)
        self.table.itemSelectionChanged.connect(self.on_row_selected)
        r.addWidget(self.table)

        btns = QHBoxLayout()
        self.btn_select_all = QPushButton("全选")
        self.btn_select_all.clicked.connect(lambda: self.select_all(True))
        self.btn_deselect_all = QPushButton("全不选")
        self.btn_deselect_all.clicked.connect(lambda: self.select_all(False))
        btns.addWidget(self.btn_select_all)
        btns.addWidget(self.btn_deselect_all)
        btns.addWidget(QLabel("筛选:"))
        self.cb_filter = QComboBox()
        self.cb_filter.addItem("全部", "all")
        self.cb_filter.addItem("仅未处理", "none")
        self.cb_filter.addItem("已下载", "downloaded")
        self.cb_filter.addItem("已上传", "uploaded")
        self.cb_filter.addItem("已下载+已上传", "both")
        self.cb_filter.currentIndexChanged.connect(self.apply_filter)
        btns.addWidget(self.cb_filter)
        self.btn_refresh_status = QPushButton("刷新标记")
        self.btn_refresh_status.setToolTip("根据永久记录重新标记每个视频的下载/上传状态")
        self.btn_refresh_status.clicked.connect(self.refresh_video_status)
        btns.addWidget(self.btn_refresh_status)
        btns.addStretch()
        btns.addWidget(QLabel("保存文件夹:"))
        self.ed_save_dir = QLineEdit()
        self.ed_save_dir.setPlaceholderText("留空则保存到程序目录下 downloads 文件夹")
        self.ed_save_dir.setMinimumWidth(280)
        btns.addWidget(self.ed_save_dir)
        btn_pick_dir = QPushButton("选择...")
        btn_pick_dir.clicked.connect(self.pick_save_dir)
        btns.addWidget(btn_pick_dir)
        btns.addWidget(QLabel("文件名前缀(可选):"))
        self.ed_filename = QLineEdit("")
        self.ed_filename.setPlaceholderText("留空用视频标题")
        self.ed_filename.setMaximumWidth(160)
        btns.addWidget(self.ed_filename)
        r.addLayout(btns)

        # 大小查询行
        probe_row = QHBoxLayout()
        self.btn_probe = QPushButton("查询选中视频的清晰度/预估大小")
        self.btn_probe.clicked.connect(self.do_probe)
        probe_row.addWidget(self.btn_probe)
        self.lbl_probe = QLabel("选中一行后点此按钮，可看到各清晰度的预估文件大小（B站单个视频上限 5GB）")
        self.lbl_probe.setStyleSheet("color: #888; font-size: 11px;")
        probe_row.addWidget(self.lbl_probe, 1)
        r.addLayout(probe_row)
        lay.addWidget(g_results, 1)

        # 下载控制（两行；结果列表占满剩余高度）
        g_dl = QGroupBox("下载设置与进度")
        d = QGridLayout(g_dl)
        d.setContentsMargins(8, 4, 8, 4)
        d.setHorizontalSpacing(6)
        d.setVerticalSpacing(3)
        d.addWidget(QLabel("清晰度:"), 0, 0)
        self.cb_quality = QComboBox()
        self.cb_quality.setMinimumWidth(270)
        self.cb_quality.setToolTip(
            "未查询过清晰度的视频：这里显示默认清晰度预设（默认最高画质）。\n"
            "选中一个已查询（或已恢复查询结果）的视频后：这里会列出该视频查询到的各种格式与预估大小，\n"
            "和表格「清晰度/预估大小*」列的下拉框是同一个选择（改这里等于改该视频的格式）。\n"
            "含音频=单文件直接下载；仅视频=下载视频流后自动合并最佳音频（实际文件略大于所列大小）。")
        self._fill_quality_combo_coarse()
        self.cb_quality.currentIndexChanged.connect(self.on_quality_combo_changed)
        d.addWidget(self.cb_quality, 0, 1)
        d.addWidget(QLabel("字幕:"), 0, 2)
        self.cb_subtitle = QComboBox()
        self.cb_subtitle.addItem("不下载字幕", "none")
        self.cb_subtitle.addItem("中英双语(优先)", "bilingual")
        self.cb_subtitle.addItem("中文优先", "zh")
        self.cb_subtitle.addItem("英文优先", "en")
        self.cb_subtitle.setToolTip("YouTube 自动字幕会被转换为 SRT；无中文字幕时自动用英文。")
        d.addWidget(self.cb_subtitle, 0, 3)
        self.btn_download = QPushButton("下载选中视频")
        self.btn_download.setObjectName("primary")
        self.btn_download.clicked.connect(self.do_download)
        d.addWidget(self.btn_download, 0, 4)
        self.btn_queue = QPushButton("查看下载队列")
        self.btn_queue.setMinimumWidth(118)
        self.btn_queue.setToolTip("打开非模态窗口，实时查看本次/最近一次批量下载的队列（重开软件后仍显示）：\n"
                                  "每项的等待 / 下载中 / 成功 / 失败状态、进度、画质与说明；\n"
                                  "全部结束后可一键「重新运行所有失败任务」。")
        self.btn_queue.clicked.connect(self.show_download_queue)
        d.addWidget(self.btn_queue, 0, 5)
        retry_box = QHBoxLayout()
        retry_box.setContentsMargins(0, 0, 0, 0)
        retry_box.setSpacing(3)
        lbl_retry = QLabel("中断重试:")
        lbl_retry.setToolTip("网络中断/超时/SSL 错误时的自动重试总次数（默认 5 次，可设 1~10 次）；\n"
                             "重试会复用已下载的 .part 文件继续断点续传。")
        retry_box.addWidget(lbl_retry)
        self.sp_retries = QSpinBox()
        self.sp_retries.setRange(1, 10)
        self.sp_retries.setValue(5)
        self.sp_retries.setSuffix(" 次")
        self.sp_retries.setMaximumWidth(72)
        self.sp_retries.setToolTip("下载因网络中断/超时/SSL 错误失败时，自动重试的总尝试次数（默认 5 次，最多 10 次）。\n"
                                   "已有的 .part 分片文件会在重试时继续续传。")
        retry_box.addWidget(self.sp_retries)
        d.addLayout(retry_box, 1, 4)
        self.prog_download = QProgressBar()
        self.prog_download.setValue(0)
        d.addWidget(self.prog_download, 1, 0, 1, 3)
        self.lbl_download = QLabel("")
        self.lbl_download.setMinimumWidth(170)
        d.addWidget(self.lbl_download, 1, 3)
        self.chk_desktop_notify = QCheckBox("桌面通知")
        self.chk_desktop_notify.setChecked(True)
        self.chk_desktop_notify.setToolTip(
            "开启时：下载/上传成功或失败、字幕补传结果会在屏幕右下角弹出通知卡片（跟随浅色/深色主题，不抢焦点）。\n"
            "关闭后不再弹出桌面通知，任务结果仍会显示在状态栏、日志窗口和永久记录里。\n"
            "默认开启；开关状态保存在 data/config.json，下次打开软件自动恢复。")
        self.chk_desktop_notify.toggled.connect(self._on_desktop_notify_toggled)
        d.addWidget(self.chk_desktop_notify, 1, 5)
        lay.addWidget(g_dl)

        return w

    # ---------- 标签页 2：上传 ----------
    def _tab_upload(self):
        w = QWidget()
        # 整页不再使用滚动区：任何列表/文本框自己内部滚动，窗口界面不出现整页滚动条
        lay = QVBoxLayout(w)
        lay.setContentsMargins(8, 6, 8, 6)
        lay.setSpacing(4)

        # 账号区（两行：Cookie + 显示；上传线路 / 指引 / 验证 / 状态同一行）
        g_acc = QGroupBox("B站账号（Cookie 投稿）")
        a = QGridLayout(g_acc)
        a.setContentsMargins(9, 3, 9, 5)
        a.setVerticalSpacing(4)
        a.setHorizontalSpacing(6)
        a.addWidget(QLabel("B站账号 Cookie:"), 0, 0)
        self.ed_cookie = QLineEdit()
        self.ed_cookie.setEchoMode(QLineEdit.Password)
        self.ed_cookie.setPlaceholderText("粘贴完整 Cookie: SESSDATA=...; bili_jct=...; DedeUserID=...")
        a.addWidget(self.ed_cookie, 0, 1, 1, 4)
        self.btn_show_cookie = QPushButton("显示")
        self.btn_show_cookie.setCheckable(True)
        self.btn_show_cookie.toggled.connect(self.toggle_cookie_visible)
        a.addWidget(self.btn_show_cookie, 0, 5)
        a.addWidget(QLabel("上传线路:"), 1, 0)
        self.cb_line = QComboBox()
        self.cb_line.addItems(["AUTO", "bda2", "ws", "qn"])
        self.cb_line.setMaximumWidth(110)
        self.cb_line.setToolTip("投稿的 UPOS 上传线路：AUTO 自动探测可用线路；bda2/ws/qn 为指定线路（不通时程序会回退 AUTO）。\n"
                                "B站接口与视频分片上传始终直连，不需要也不使用代理。")
        a.addWidget(self.cb_line, 1, 1)
        self.btn_api_guide = QPushButton("API / Cookie 获取指引")
        self.btn_api_guide.clicked.connect(self.show_api_guide)
        a.addWidget(self.btn_api_guide, 1, 2)
        self.btn_verify = QPushButton("验证登录")
        self.btn_verify.clicked.connect(self.do_verify)
        a.addWidget(self.btn_verify, 1, 3)
        self.lbl_login = QLabel("未验证（B站接口始终直连，不使用代理）")
        a.addWidget(self.lbl_login, 1, 4, 1, 2)
        a.setColumnStretch(4, 1)
        g_acc.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        lay.addWidget(g_acc)

        # 投稿编辑区（紧凑双列网格：标签/字段两两并排，减少纵向占用）
        g_post = QGroupBox("投稿设置（选择已下载视频后可修改封面/名称/简介/标签/发布时间）")
        f = QGridLayout(g_post)
        f.setContentsMargins(9, 3, 9, 5)
        f.setHorizontalSpacing(8)
        f.setVerticalSpacing(4)

        def _flabel(text):
            x = QLabel(text)
            x.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            return x

        self.cb_downloaded = QComboBox()
        self.cb_downloaded.setMinimumWidth(420)
        self.cb_downloaded.currentIndexChanged.connect(self.on_downloaded_selected)
        f.addWidget(_flabel("已下载视频:"), 0, 0)
        f.addWidget(self.cb_downloaded, 0, 1, 1, 3)

        self.ed_title = QLineEdit()
        self.ed_title.setPlaceholderText("选择已下载视频后自动填入标题，可修改；未选择视频时为空")
        f.addWidget(_flabel("视频名称(标题):"), 1, 0)
        f.addWidget(self.ed_title, 1, 1, 1, 3)

        self.ed_desc = QTextEdit()
        self.ed_desc.setFixedHeight(48)
        self.ed_desc.setPlaceholderText("选择已下载视频后自动填入其 YouTube 地址作为简介，可修改；未选择视频时为空")
        f.addWidget(_flabel("简介:"), 2, 0)
        f.addWidget(self.ed_desc, 2, 1, 1, 3)

        self.ed_tags = QLineEdit()
        self.ed_tags.setPlaceholderText("多个标签用英文逗号分隔，如 d2r,speedrun,暗黑破坏神2")
        f.addWidget(_flabel("标签:"), 3, 0)
        f.addWidget(self.ed_tags, 3, 1)

        self.ed_source = QLineEdit("")
        self.ed_source.setPlaceholderText("转载来源 URL（copyright=转载时填写）")
        f.addWidget(_flabel("转载来源:"), 3, 2)
        f.addWidget(self.ed_source, 3, 3)

        cover_row = QHBoxLayout()
        cover_row.setContentsMargins(0, 0, 0, 0)
        cover_row.setSpacing(4)
        self.ed_cover = QLineEdit()
        self.ed_cover.setPlaceholderText("封面图片路径（可选，留空则 B站自动截取）")
        cover_row.addWidget(self.ed_cover, 1)
        btn_cover = QPushButton("选择封面...")
        btn_cover.clicked.connect(self.pick_cover)
        cover_row.addWidget(btn_cover)
        f.addWidget(_flabel("封面:"), 4, 0)
        f.addLayout(cover_row, 4, 1)

        self.cb_tid = QComboBox()
        for tid, name in COMMON_TIDS:
            self.cb_tid.addItem("%s (tid=%d)" % (name, tid), tid)
        f.addWidget(_flabel("分区:"), 4, 2)
        f.addWidget(self.cb_tid, 4, 3)

        self.chk_schedule = QCheckBox("定时发布")
        self.chk_schedule.toggled.connect(self.on_schedule_toggle)
        self.dt_schedule = QDateTimeEdit()
        self.dt_schedule.setCalendarPopup(True)
        self.dt_schedule.setDateTime(QDateTime.currentDateTime().addSecs(3 * 3600))
        self.dt_schedule.setEnabled(False)
        sched_row = QHBoxLayout()
        sched_row.setContentsMargins(0, 0, 0, 0)
        sched_row.setSpacing(6)
        sched_row.addWidget(self.chk_schedule)
        sched_row.addWidget(self.dt_schedule, 1)
        f.addWidget(_flabel("发布时间:"), 5, 0)
        f.addLayout(sched_row, 5, 1)

        self.chk_copyright = QCheckBox("标记为原创（默认按转载投稿）")
        f.addWidget(_flabel("版权:"), 5, 2)
        f.addWidget(self.chk_copyright, 5, 3)

        f.setColumnStretch(1, 1)
        f.setColumnStretch(3, 1)

        # 可选步骤：投稿成功后把字幕（同名 SRT 或手选 SRT）作为一条字幕轨道上传到B站
        self.chk_subtitle = QCheckBox("同时上传字幕（可选）")
        self.chk_subtitle.setChecked(True)
        self.chk_subtitle.setToolTip(
            "勾选后，投稿成功时上传字幕（整份 SRT 作为一条外挂字幕轨道）：\n"
            "· 下面的「字幕文件」留空 = 自动用视频同目录的同名 .srt（下载字幕时生成的文件）；\n"
            "· 也可以在下面手选任意 .srt 字幕文件（同时勾选「同时上传字幕」才会上传）。\n"
            "中英双语整份放在同一条轨道，语言记为「中文」（纯英文 SRT 记「英语」，纯日文记「日语」）。\n"
            "未找到/失败会自动跳过，不影响视频投稿；B站字幕需经平台审核，可到「创作中心-字幕管理」查看。\n"
            "视频审核中提交字幕可能不生效，可等稿件通过后在下方本地视频列表右键「上传字幕到该视频（补传）」。")
        self.chk_subtitle.toggled.connect(self._update_subtitle_hint)
        self.lbl_subtitle = QLabel("")
        self.lbl_subtitle.setStyleSheet("color: #888; font-size: 11px;")
        self.lbl_subtitle.setToolTip("显示实际将上传的字幕文件（手选优先，其次视频旁同名 .srt）及其将使用的B站字幕语言")
        sub_row = QHBoxLayout()
        sub_row.setContentsMargins(0, 0, 0, 0)
        sub_row.setSpacing(8)
        sub_row.addWidget(self.chk_subtitle)
        sub_row.addWidget(self.lbl_subtitle, 1)
        f.addWidget(_flabel("字幕:"), 6, 0)
        f.addLayout(sub_row, 6, 1, 1, 3)

        file_row = QHBoxLayout()
        file_row.setContentsMargins(0, 0, 0, 0)
        file_row.setSpacing(4)
        self.ed_subtitle_file = QLineEdit()
        self.ed_subtitle_file.setPlaceholderText("留空 = 自动使用视频旁同名 .srt；也可手选其他 .srt 字幕")
        self.ed_subtitle_file.setToolTip("手动指定要上传的字幕文件（.srt）。\n留空 = 自动找视频同目录同名 .srt；\n更换视频时会自动清空手选文件，避免误用上一个视频的字幕。")
        self.ed_subtitle_file.textChanged.connect(self._update_subtitle_hint)
        file_row.addWidget(self.ed_subtitle_file, 1)
        btn_pick_sub = QPushButton("选择字幕...")
        btn_pick_sub.setToolTip("手选一个 .srt 字幕文件作为投稿字幕（整份作为一条轨道）")
        btn_pick_sub.clicked.connect(self.pick_subtitle_file)
        file_row.addWidget(btn_pick_sub)
        btn_clear_sub = QPushButton("清除")
        btn_clear_sub.setToolTip("清除手选字幕文件，恢复自动使用视频旁同名 .srt")
        btn_clear_sub.clicked.connect(self.clear_subtitle_file)
        file_row.addWidget(btn_clear_sub)
        f.addWidget(_flabel("字幕文件:"), 7, 0)
        f.addLayout(file_row, 7, 1, 1, 3)

        g_post.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        lay.addWidget(g_post)

        # 上传控制（两行进度在左，发布按钮在右，省掉一行高度）
        g_up = QGroupBox("上传与发布")
        u = QHBoxLayout(g_up)
        u.setContentsMargins(9, 3, 9, 5)
        u.setSpacing(10)
        prog_col = QVBoxLayout()
        prog_col.setContentsMargins(0, 0, 0, 0)
        prog_col.setSpacing(3)
        row1 = QHBoxLayout()
        row1.setContentsMargins(0, 0, 0, 0)
        row1.setSpacing(6)
        row1.addWidget(QLabel("上传进度:"))
        self.prog_upload = QProgressBar()
        row1.addWidget(self.prog_upload, 1)
        self.lbl_upload = QLabel("")
        self.lbl_upload.setMinimumWidth(240)
        row1.addWidget(self.lbl_upload)
        prog_col.addLayout(row1)
        row2 = QHBoxLayout()
        row2.setContentsMargins(0, 0, 0, 0)
        row2.setSpacing(6)
        row2.addWidget(QLabel("发布进度:"))
        self.prog_publish = QProgressBar()
        row2.addWidget(self.prog_publish, 1)
        self.lbl_publish = QLabel("")
        self.lbl_publish.setMinimumWidth(240)
        row2.addWidget(self.lbl_publish)
        prog_col.addLayout(row2)
        u.addLayout(prog_col, 1)
        self.btn_upload = QPushButton("上传到 B站 并发布")
        self.btn_upload.setObjectName("primary")
        self.btn_upload.setMinimumWidth(190)
        self.btn_upload.setMinimumHeight(50)
        self.btn_upload.clicked.connect(self.do_upload)
        u.addWidget(self.btn_upload)
        g_up.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        lay.addWidget(g_up)

        # 本地视频列表（持久，来自永久记录 + 下载目录）
        g_local = QGroupBox("本地视频列表（下载过的视频，重启后仍保留；新下载会自动更新）")
        lv = QVBoxLayout(g_local)
        lv.setContentsMargins(9, 3, 9, 5)
        lv.setSpacing(3)
        # 搜索栏 + 清除已删除记录 + 刷新
        lbar = QHBoxLayout()
        lbar.setContentsMargins(0, 0, 0, 0)
        lbar.setSpacing(6)
        self.ed_local_search = HistoryComboBox(self.input_history, "local_search", self)
        self.ed_local_search.setClearButtonEnabled(True)
        self.ed_local_search.setPlaceholderText("搜索本地视频列表：标题 / 频道 / 视频ID / BV号 / 地址 / 状态（多个关键词用空格）")
        self.ed_local_search.setToolTip("输入关键词即时筛选下方本地视频列表（不区分大小写，多个关键词需同时匹配）")
        self.ed_local_search.textChanged.connect(self._render_local_table)
        lbar.addWidget(self.ed_local_search, 1)
        btn_clear_deleted = QPushButton("清除已删除记录")
        btn_clear_deleted.setToolTip("从永久记录中清除所有「本地已删除」视频对应的下载记录（不影响上传记录）")
        btn_clear_deleted.clicked.connect(self.clear_deleted_local_entries)
        lbar.addWidget(btn_clear_deleted)
        btn_local_refresh = QPushButton("刷新本地列表")
        btn_local_refresh.clicked.connect(self.refresh_local_videos)
        lbar.addWidget(btn_local_refresh)
        lv.addLayout(lbar)
        self.tbl_local = QTableWidget(0, 9)
        self.tbl_local.setHorizontalHeaderLabels(
            ["标题", "频道", "上传状态", "本地文件", "字幕文件", "BV号", "发布时间", "YouTube地址", "本地路径"])
        make_header_resizable(self.tbl_local, [250, 105, 72, 76, 72, 92, 155, 190, 225])
        self.tbl_local.setMinimumHeight(130)
        self.tbl_local.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.tbl_local.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.tbl_local.setAlternatingRowColors(True)
        self.tbl_local.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tbl_local.customContextMenuRequested.connect(self.show_local_context_menu)
        self.tbl_local.itemDoubleClicked.connect(self.on_local_video_use)
        lv.addWidget(self.tbl_local)
        lrow = QHBoxLayout()
        lrow.setContentsMargins(0, 0, 0, 0)
        lrow.setSpacing(6)
        self.lbl_local_hint = QLabel("双击或右键「填入投稿设置」把该视频填入上方表单（已下载视频/标题/简介自动带上）；"
                                    "右键还可复制地址/标题/频道/本地路径、打开所在文件夹、已删除则重新下载、补传字幕、删除该条目。")
        self.lbl_local_hint.setStyleSheet("color: #888; font-size: 11px;")
        self.lbl_local_hint.setWordWrap(True)
        lrow.addWidget(self.lbl_local_hint, 1)
        lv.addLayout(lrow)
        g_local.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Expanding)
        lay.addWidget(g_local)

        return w

    # ---------- 标签页 3：日志 ----------
    def _tab_history(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(12, 12, 12, 12)

        g_log = QGroupBox("运行日志（实时，并自动写入 data/yt2bili.log）")
        l = QVBoxLayout(g_log)
        self.txt_log = QTextEdit()
        self.txt_log.setReadOnly(True)
        self.txt_log.document().setMaximumBlockCount(5000)
        # 日志白底深字 + 高对比度滚动条（默认滚动条太细几乎看不见）
        self.txt_log.setStyleSheet(
            "QTextEdit { background-color:#FFFFFF; color:#1f1f1f; }"
            "QScrollBar:vertical { background:#E1E6ED; width:16px; margin:0px; }"
            "QScrollBar::handle:vertical { background:#7B8794; min-height:40px; border-radius:6px; margin:2px; }"
            "QScrollBar::handle:vertical:hover { background:#4A5568; }"
            "QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height:0px; }"
            "QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background:none; }"
        )
        l.addWidget(self.txt_log)
        log_box = QVBoxLayout()
        log_box.setSpacing(3)
        log_row = QHBoxLayout()
        lbl_log_file = QLabel("日志文件：" + os.path.join(data_dir(), "yt2bili.log"))
        lbl_log_file.setStyleSheet("color:#888; font-size:11px;")
        log_row.addWidget(lbl_log_file, 1)
        btn_open_log = QPushButton("打开日志文件")
        btn_open_log.setToolTip("用记事本/默认程序打开 data/yt2bili.log")
        btn_open_log.clicked.connect(self.open_log_file)
        log_row.addWidget(btn_open_log)
        log_box.addLayout(log_row)

        opt_row = QHBoxLayout()
        opt_row.setSpacing(8)
        self.chk_auto_shutdown = QCheckBox("任务结束后自动关机（5分钟内可取消）")
        self.chk_auto_shutdown.setChecked(False)
        self.chk_auto_shutdown.setToolTip(
            "默认关闭；勾选后，所有下载 / 上传任务（含下载失败自动重跑）全部结束后，\n"
            "将在 5 分钟后自动关机，倒计时期间可点「取消关机」中止。\n"
            "开关状态保存在 data/config.json，下次打开软件保持上次设置。")
        self.chk_auto_shutdown.toggled.connect(self._on_auto_shutdown_toggled)
        opt_row.addWidget(self.chk_auto_shutdown)
        self.chk_close_to_tray = QCheckBox("关闭窗口后台运行")
        self.chk_close_to_tray.setChecked(True)
        self.chk_close_to_tray.setToolTip(
            "默认开启：点击主窗口右上角 × 时仅隐藏窗口、保留系统托盘图标，\n"
            "下载 / 上传 / 字幕补传等任务继续在后台执行，也不会弹出「有未完成的任务」提示。\n"
            "双击托盘图标或右键「显示主窗口 / 切换到某个标签页」可随时恢复界面；\n"
            "右键托盘「退出」才是真正退出程序。\n"
            "关闭此开关：关闭主窗口即真正退出，同时移除托盘图标（如有未完成任务仍会弹窗确认）。\n"
            "开关状态保存在 data/config.json，下次打开软件保持上次设置。")
        self.chk_close_to_tray.toggled.connect(self._on_close_to_tray_toggled)
        opt_row.addWidget(self.chk_close_to_tray)
        opt_row.addStretch(1)
        log_box.addLayout(opt_row)
        l.addLayout(log_box)
        lay.addWidget(g_log, 1)

        g_hist = QGroupBox("永久记录（SQLite + CSV，程序关闭后仍保留）")
        h = QVBoxLayout(g_hist)
        hsearch = QHBoxLayout()
        hsearch.setContentsMargins(0, 0, 0, 0)
        hsearch.setSpacing(6)
        hsearch.addWidget(QLabel("搜索记录:"))
        self.ed_hist_search = HistoryComboBox(self.input_history, "history_search", self)
        self.ed_hist_search.setClearButtonEnabled(True)
        self.ed_hist_search.setPlaceholderText("按标题 / 视频ID / BV号 / 任务ID / 结果列搜索或筛选（多个关键词用空格）")
        self.ed_hist_search.setToolTip("输入关键字即时筛选永久记录；可在右侧选择只按某一列筛选")
        self.ed_hist_search.textChanged.connect(self._on_history_filter_changed)
        hsearch.addWidget(self.ed_hist_search, 1)
        hsearch.addWidget(QLabel("筛选列:"))
        self.cb_hist_field = QComboBox()
        for label, key in [("全部字段", "all"), ("标题", "title"), ("视频ID", "video_id"),
                           ("BV号", "bvid"), ("结果", "status"), ("动作", "action"),
                           ("详情", "detail"), ("任务ID", "task_id"), ("发布时间", "scheduled")]:
            self.cb_hist_field.addItem(label, key)
        self.cb_hist_field.currentIndexChanged.connect(self._on_history_filter_changed)
        hsearch.addWidget(self.cb_hist_field)
        self.lbl_hist_count = QLabel("")
        self.lbl_hist_count.setStyleSheet("color: #888; font-size: 11px;")
        hsearch.addWidget(self.lbl_hist_count)
        h.addLayout(hsearch)
        self.tbl_history = QTableWidget(0, 9)
        self.tbl_history.setHorizontalHeaderLabels(
            ["时间", "动作", "结果", "视频ID", "标题", "本地路径", "BV号", "发布时间", "任务ID"])
        make_header_resizable(self.tbl_history, [145, 85, 65, 95, 300, 260, 90, 155, 66])
        self.tbl_history.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.tbl_history.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.tbl_history.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.tbl_history.setAlternatingRowColors(True)
        self.tbl_history.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tbl_history.customContextMenuRequested.connect(self.show_history_context_menu)
        h.addWidget(self.tbl_history)
        hbtns = QHBoxLayout()
        btn_refresh = QPushButton("刷新记录")
        btn_refresh.clicked.connect(self._refresh_history)
        hbtns.addWidget(btn_refresh)
        btn_delete = QPushButton("删除选中记录")
        btn_delete.clicked.connect(self.delete_selected_history)
        hbtns.addWidget(btn_delete)
        self.btn_clear_history = QPushButton("清空全部记录")
        self.btn_clear_history.clicked.connect(self.clear_all_history)
        hbtns.addWidget(self.btn_clear_history)
        self._clear_confirm = False
        btn_export = QPushButton("导出 CSV...")
        btn_export.clicked.connect(self.export_csv)
        hbtns.addWidget(btn_export)
        hbtns.addWidget(QLabel("记录文件: data/history.db 与 data/history.csv（选中行可删除；右键：失败重试 / 复制或打开 YouTube、Bilibili 地址 / 复制本地路径 / 打开所在文件夹，CSV 自动同步）"))
        hbtns.addStretch()
        h.addLayout(hbtns)
        lay.addWidget(g_hist, 1)
        return w

    # ---------- 标签页 4：关于 ----------
    def _tab_about(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(16, 16, 16, 16)

        g_info = QGroupBox("关于本软件")
        v = QVBoxLayout(g_info)
        v.setContentsMargins(14, 18, 14, 14)
        v.setSpacing(4)

        # 全部使用调色板默认颜色（不用固定配色），随系统深色/浅色主题自动适配
        title = QLabel("YT → B站 搬运工具")
        tf = QFont(title.font())
        tf.setPointSize(max(tf.pointSize() + 9, 16))
        tf.setBold(True)
        title.setFont(tf)
        v.addWidget(title)

        desc = QLabel("从 YouTube 搜索并下载视频（可选清晰度、双语字幕），一键投稿到 B站。")
        desc.setForegroundRole(QPalette.PlaceholderText)
        v.addWidget(desc)

        # 链接颜色按当前主题的明暗取（深色主题用亮蓝，浅色主题用深蓝）
        dark_theme = self.palette().color(QPalette.Window).lightness() < 128
        link_color = "#82B1FF" if dark_theme else "#1565C0"

        author_row = QHBoxLayout()
        author_row.setContentsMargins(0, 8, 0, 0)
        author_row.setSpacing(0)
        body_font = QFont(title.font())
        body_font.setPointSize(max(title.font().pointSize() - 7, 10))
        body_font.setBold(False)

        lbl_author = QLabel("作者：felix")
        lbl_author.setFont(body_font)
        author_row.addWidget(lbl_author)
        sep = QLabel("　　|　　")
        sep.setFont(body_font)
        sep.setForegroundRole(QPalette.PlaceholderText)
        author_row.addWidget(sep)
        lbl_mail_pre = QLabel("邮箱：")
        lbl_mail_pre.setFont(body_font)
        author_row.addWidget(lbl_mail_pre)

        lbl_mail = QLabel(
            "<a href='mailto:xeroncn@qq.com' style='color:%s; text-decoration:underline;'>xeroncn@qq.com</a>" % link_color)
        lbl_mail.setFont(body_font)
        lbl_mail.setOpenExternalLinks(True)
        lbl_mail.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.LinksAccessibleByMouse)
        author_row.addWidget(lbl_mail)
        author_row.addStretch()
        v.addLayout(author_row)

        githome = "https://github.com/qqtryai/yt2bili"
        website = "https://qqtryai.github.io/p/yt2bili/"
        link_row = QHBoxLayout()
        link_row.setContentsMargins(0, 4, 0, 0)
        link_row.setSpacing(18)
        lbl_github = QLabel(
            "GitHub：<a href='%s' style='color:%s; text-decoration:underline;'>%s</a>"
            % (githome, link_color, githome))
        lbl_github.setFont(body_font)
        lbl_github.setOpenExternalLinks(True)
        lbl_github.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.LinksAccessibleByMouse)
        link_row.addWidget(lbl_github)
        lbl_website = QLabel(
            "网站：<a href='%s' style='color:%s; text-decoration:underline;'>%s</a>"
            % (website, link_color, website))
        lbl_website.setFont(body_font)
        lbl_website.setOpenExternalLinks(True)
        lbl_website.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.LinksAccessibleByMouse)
        link_row.addWidget(lbl_website)
        link_row.addStretch()
        v.addLayout(link_row)
        lay.addWidget(g_info)

        g_env = QGroupBox("运行环境与依赖库版本")
        e = QVBoxLayout(g_env)
        tbl = QTableWidget(0, 2)
        tbl.setHorizontalHeaderLabels(["项目", "版本 / 内容"])
        make_header_resizable(tbl, [200, 860])
        tbl.verticalHeader().setVisible(False)
        tbl.setEditTriggers(QAbstractItemView.NoEditTriggers)
        tbl.setSelectionBehavior(QAbstractItemView.SelectRows)
        tbl.setAlternatingRowColors(True)
        rows = collect_about_rows()
        tbl.setRowCount(len(rows))
        for i, (k, val) in enumerate(rows):
            tbl.setItem(i, 0, make_cell(k, k))
            tbl.setItem(i, 1, make_cell(val, val))
        tbl.resizeRowsToContents()
        e.addWidget(tbl, 1)

        btns = QHBoxLayout()
        btn_copy = QPushButton("复制全部信息")
        btn_copy.setToolTip("把上面的软件与依赖库版本信息复制到剪贴板")
        btn_copy.clicked.connect(lambda: self._copy_about_info(rows))
        btns.addWidget(btn_copy)
        btns.addWidget(QLabel("提示：排查问题时可以把这些版本信息发给作者。"))
        btns.addStretch()
        e.addLayout(btns)
        lay.addWidget(g_env, 1)
        return w

    def _copy_about_info(self, rows):
        text = "\n".join("%s: %s" % (k, v) for k, v in rows)
        self._copy_text(text, "关于信息已复制到剪贴板")

    # ==================== 配置 ====================
    def _load_config(self):
        c = self.cfg
        self.ed_ip.setText(c.get("proxy_ip", "127.0.0.1"))
        self.ed_port.setText(c.get("proxy_port", "10808"))
        no_proxy = str(c.get("no_proxy", "false")).lower() in ("1", "true", "yes")
        self.chk_no_proxy.setChecked(no_proxy)
        self.on_no_proxy_toggled(no_proxy)
        self.ed_keyword.setText(c.get("keyword", "d2r speedrun"))
        self.ed_channel.setText(c.get("channel", ""))
        self.ed_keyword.commit()
        self.ed_channel.commit()
        self.sp_count.setValue(int(c.get("count", 20) or 20))
        self.ed_date.setText(c.get("date_filter", ""))
        self.ed_save_dir.setText(c.get("save_dir", ""))
        self.ed_cookie.setText(c.get("cookie", ""))
        self.ed_cookies_file.setText(c.get("cookies_file", ""))
        saved_browser = c.get("browser", "不使用")
        if saved_browser in ("", "不使用"):
            self.cb_browser.setCurrentIndex(0)
        else:
            bidx = self.cb_browser.findData(saved_browser)
            self.cb_browser.setCurrentIndex(bidx if bidx >= 0 else 0)
        enabled = str(c.get("cookie_enabled", "true")).lower() not in ("0", "false", "no")
        self.chk_cookie.setChecked(enabled)
        self._on_cookie_ui_changed()
        # 旧版配置里 quality 存的是下拉框文字（"best(最高)"/"仅音频"），兼容转换
        q = str(c.get("quality", "best") or "best")
        q = {"best(最高)": "best", "best": "best",
             "仅音频": "audio", "audio": "audio"}.get(q, q)
        if q not in QUALITY_LABEL_BY_KEY:
            q = "best"
        self._quality_key = q
        self._select_quality_coarse()
        idx = self.cb_subtitle.findData(c.get("subtitle_mode", "none"))
        if idx >= 0:
            self.cb_subtitle.setCurrentIndex(idx)
        self.chk_subtitle.setChecked(str(c.get("upload_subtitle", "true")).lower() not in ("0", "false", "no"))
        self.cb_line.setCurrentText(c.get("upload_line", "AUTO"))
        try:
            self.sp_retries.setValue(max(1, min(10, int(c.get("download_retries", 5) or 5))))
        except Exception:
            self.sp_retries.setValue(5)
        try:
            tid = int(c.get("tid", 171))
            idx = self.cb_tid.findData(tid)
            if idx >= 0:
                self.cb_tid.setCurrentIndex(idx)
        except Exception:
            pass
        notify_on = str(c.get("desktop_notify", "true")).lower() not in ("0", "false", "no", "off")
        self.chk_desktop_notify.blockSignals(True)
        self.chk_desktop_notify.setChecked(notify_on)
        self.chk_desktop_notify.blockSignals(False)
        try:
            self._last_task_id = max(0, int(c.get("last_task_id", 0) or 0))
        except Exception:
            self._last_task_id = 0
        auto_shutdown = str(c.get("auto_shutdown", "false")).lower() in ("1", "true", "yes", "on")
        self.chk_auto_shutdown.blockSignals(True)
        self.chk_auto_shutdown.setChecked(auto_shutdown)
        self.chk_auto_shutdown.blockSignals(False)
        close_to_tray = str(c.get("close_to_tray", "true")).lower() not in ("0", "false", "no", "off")
        self.chk_close_to_tray.blockSignals(True)
        self.chk_close_to_tray.setChecked(close_to_tray)
        self.chk_close_to_tray.blockSignals(False)
        tray_animate = str(c.get("tray_animate", "true")).lower() not in ("0", "false", "no", "off")
        if getattr(self, "_tray_status", None) is not None:
            self._tray_status.set_enabled(tray_animate)

    def _on_desktop_notify_toggled(self, on):
        """桌面通知开关切换后立即保存配置（下次打开软件恢复）。"""
        self._save_config()
        try:
            self.log("桌面通知已%s（下次打开软件保持此设置）" % ("开启" if on else "关闭"))
        except Exception:
            pass

    def _on_auto_shutdown_toggled(self, on):
        """自动关机开关切换后立即保存配置（默认关闭，下次打开软件恢复）。"""
        self._save_config()
        try:
            if not on and self._shutdown_deadline:
                self._cancel_shutdown("用户关闭了自动关机开关")
            self.log("任务结束后自动关机已%s（下次打开软件保持此设置）" % ("开启" if on else "关闭"))
        except Exception:
            pass

    def _on_close_to_tray_toggled(self, on):
        """关闭窗口后台运行开关切换后立即保存配置（默认开启，下次打开软件恢复）。"""
        self._save_config()
        try:
            self.log("关闭窗口后台运行已%s（下次打开软件保持此设置）" % ("开启" if on else "关闭"))
        except Exception:
            pass

    def _next_task_id(self):
        """分配并持久化递增任务ID：同一下载队列/同一上传任务共用，重跑队列获得新ID。"""
        self._last_task_id = int(getattr(self, "_last_task_id", 0) or 0) + 1
        self.cfg["last_task_id"] = str(self._last_task_id)
        try:
            self.cfg_store.save(self.cfg)
        except Exception:
            pass
        return self._last_task_id

    def _save_config(self):
        cfg = {
            "proxy_ip": self.ed_ip.text(), "proxy_port": self.ed_port.text(),
            "keyword": self.ed_keyword.text(), "channel": self.ed_channel.text(),
            "count": str(self.sp_count.value()),
            "date_filter": self.ed_date.text(), "save_dir": self.ed_save_dir.text(),
            "cookie": self.ed_cookie.text(), "cookies_file": self.ed_cookies_file.text(),
            "browser": self.cb_browser.currentData() or "",
            "cookie_enabled": "true" if self.chk_cookie.isChecked() else "false",
            "quality": self._quality_key or "best",
            "subtitle_mode": self.cb_subtitle.currentData() or "none",
            "upload_subtitle": "true" if self.chk_subtitle.isChecked() else "false",
            "upload_line": self.cb_line.currentText(),
            "tid": str(self.cb_tid.currentData() or 171),
            "no_proxy": "true" if self.chk_no_proxy.isChecked() else "false",
            "download_retries": str(self.sp_retries.value()),
            "desktop_notify": "true" if self.chk_desktop_notify.isChecked() else "false",
            "auto_shutdown": "true" if self.chk_auto_shutdown.isChecked() else "false",
            "close_to_tray": "true" if self.chk_close_to_tray.isChecked() else "false",
            "tray_animate": "true" if (
                getattr(self, "_tray_status", None) is None
                or self._tray_status.is_enabled()) else "false",
            "last_task_id": str(getattr(self, "_last_task_id", 0)),
        }
        self.cfg_store.save(cfg)
        self.cfg = cfg

    def changeEvent(self, event):
        """系统浅色/深色主题切换时刷新搜索结果的配色。"""
        try:
            if event.type() in (QEvent.PaletteChange, QEvent.ApplicationPaletteChange):
                QTimer.singleShot(0, self._on_palette_changed)
        except Exception:
            pass
        super().changeEvent(event)

    def _on_palette_changed(self):
        try:
            self._refresh_search_theme_colors()
        except Exception:
            pass
        try:
            self._publish_color_state.clear()
            self._local_publish_state.clear()
            self._refresh_publish_columns()
        except Exception:
            pass

    def _has_active_tasks(self):
        """是否仍有下载/上传任务在执行（含下载失败自动重跑链、未完成队列项）。"""
        for w in list(getattr(self, "workers", []) or []):
            if isinstance(w, (DownloadWorker, UploadWorker, SubtitleUploadWorker,
                              PendingSubtitleBatchWorker)):
                try:
                    if w.isRunning():
                        return True
                except RuntimeError:
                    pass
        if getattr(self, "_download_worker_running", False):
            return True
        if getattr(self, "_auto_retry_failed", False):
            return True
        if any((q.get("state") or "等待中") not in ("成功", "失败")
               for q in getattr(self, "_download_queue", []) or []):
            return True
        return False

    def _unfinished_task_summary(self):
        """返回关闭软件时需要提示的未完成任务描述列表。"""
        items = []
        running_dl = 0
        running_up = 0
        for w in list(getattr(self, "workers", []) or []):
            try:
                if not w.isRunning():
                    continue
            except RuntimeError:
                continue
            if isinstance(w, DownloadWorker):
                running_dl += 1
            elif isinstance(w, (UploadWorker, SubtitleUploadWorker, PendingSubtitleBatchWorker)):
                running_up += 1
        if running_dl or getattr(self, "_download_worker_running", False):
            items.append("正在下载（%d 个队列）" % max(1, running_dl))
        queued = sum(1 for q in getattr(self, "_download_queue", []) or []
                     if (q.get("state") or "等待中") not in ("成功", "失败"))
        if queued:
            items.append("下载队列中未完成 %d 项" % queued)
        if running_up:
            items.append("正在上传 / 补传字幕（%d 个任务）" % running_up)
        if getattr(self, "_pending_tasks", []):
            items.append("待补传字幕队列 %d 项（关闭后队列保留，重开自动继续检查）"
                         % len(self._pending_tasks))
        if getattr(self, "_auto_retry_failed", False):
            items.append("「一直重试直到全部成功」自动重跑进行中")
        if getattr(self, "_shutdown_deadline", 0):
            m, s = divmod(max(0, int(self._shutdown_deadline - time.time())), 60)
            items.append("自动关机倒计时剩余 %02d:%02d（退出将取消关机）" % (m, s))
        return items

    def _start_shutdown_countdown(self):
        """所有任务结束后启动 5 分钟自动关机倒计时，期间可取消。"""
        self._shutdown_deadline = time.time() + 300
        # 独立窗口：主窗口隐藏到托盘后倒计时窗口仍可见、可点「取消关机」
        dlg = ShutdownCountdownDialog(None)
        dlg.cancel_requested.connect(lambda: self._cancel_shutdown("用户点击取消关机"))
        dlg.set_remaining(300)
        self._shutdown_dialog = dlg
        dlg.show()
        dlg.raise_()
        self.log("所有下载 / 上传任务已结束，5 分钟后自动关机（倒计时窗口可取消）")
        self.notify("所有任务已结束，5 分钟后自动关机（倒计时窗口可取消）", "warn")
        self.desktop_notify("即将自动关机", "所有任务已结束，5 分钟后自动关机，可点击窗口取消", "warn")

    def _cancel_shutdown(self, reason="", silent=False):
        """取消正在进行的自动关机倒计时。"""
        if not getattr(self, "_shutdown_deadline", 0) and self._shutdown_dialog is None:
            return
        self._shutdown_deadline = 0
        dlg = self._shutdown_dialog
        self._shutdown_dialog = None
        if dlg is not None:
            try:
                dlg.cancel_requested.disconnect()
            except Exception:
                pass
            try:
                dlg.close()
            except Exception:
                pass
        if not silent:
            msg = "已取消自动关机" + ("（%s）" % reason if reason else "")
            self.log(msg)
            self.notify(msg)

    def _execute_shutdown(self):
        self._shutdown_deadline = 0
        dlg = self._shutdown_dialog
        self._shutdown_dialog = None
        if dlg is not None:
            try:
                dlg.cancel_requested.disconnect()
            except Exception:
                pass
            try:
                dlg.close()
            except Exception:
                pass
        self.log("所有任务已结束，执行自动关机...")
        try:
            if os.name == "nt":
                subprocess.Popen(["shutdown", "/s", "/t", "0", "/c",
                                  "YT2Bili：所有任务已结束，自动关机"])
            else:
                subprocess.Popen(["shutdown", "-h", "now"])
        except Exception as e:
            self.log("执行自动关机命令失败: %s" % e, "error")
            self.notify("自动关机命令执行失败: %s" % e, "error")
            return
        self._force_quit = True
        self.close()

    def _on_shutdown_tick(self):
        """每秒检查：任务活跃状态下降沿触发 5 分钟倒计时；倒计时期间可取消或继续执行。"""
        if getattr(self, "_shutdown_deadline", 0):
            if self._has_active_tasks():
                self._cancel_shutdown("检测到新的下载 / 上传任务")
                return
            remain = self._shutdown_deadline - time.time()
            if remain <= 0:
                self._execute_shutdown()
            elif self._shutdown_dialog is not None:
                self._shutdown_dialog.set_remaining(remain)
            return
        if self._has_active_tasks():
            self._had_active_tasks = True
            return
        if self._had_active_tasks:
            self._had_active_tasks = False
            if self.chk_auto_shutdown.isChecked():
                self._start_shutdown_countdown()

    def closeEvent(self, event):
        # 开关开启且托盘可用：仅隐藏主窗口、保留托盘，后台任务/定时器继续运行，不弹窗提示
        if (not getattr(self, "_force_quit", False)
                and getattr(self, "chk_close_to_tray", None) is not None
                and self.chk_close_to_tray.isChecked()
                and getattr(self, "_tray_icon", None) is not None):
            try:
                self._save_config()
            except Exception:
                pass
            self.hide()
            event.ignore()
            return
        self._force_quit = False
        items = self._unfinished_task_summary()
        if items:
            ret = QMessageBox.question(
                self, "有未完成的任务",
                "检测到以下未完成的任务：\n  - %s\n\n"
                "现在退出会中断正在进行的下载 / 上传（下载队列状态会保留，重开后可重跑失败任务）。\n"
                "确定要退出吗？" % "\n  - ".join(items),
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if ret != QMessageBox.Yes:
                event.ignore()
                return
        self._auto_retry_failed = False
        if getattr(self, "_shutdown_deadline", 0):
            self._cancel_shutdown("软件退出", silent=True)
        self._save_config()
        self._save_search_results()
        try:
            self._shutdown_tick.stop()
            self._history_sched_timer.stop()
            if getattr(self, "_tray_status", None) is not None:
                self._tray_status.stop()
        except Exception:
            pass
        try:
            if getattr(self, "_pending_timer", None) is not None:
                self._pending_timer.stop()
        except Exception:
            pass
        try:
            if getattr(self, "_tray_icon", None) is not None:
                self._tray_icon.hide()
                self._tray_icon.deleteLater()
                self._tray_icon = None
        except Exception:
            pass
        try:
            if getattr(self, "_queue_dialog", None) is not None:
                self._queue_dialog.close()
        except Exception:
            pass
        try:
            for _t in list(getattr(self._toasts, "_items", [])):
                _t.close()
        except Exception:
            pass
        try:
            self._write_log_file("[%s] 程序退出" % datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
        except Exception:
            pass
        super().closeEvent(event)
        try:
            QApplication.instance().quit()
        except Exception:
            pass
        # PyInstaller onefile + PySide6 偶发窗口已销毁但进程卡在解释器/Qt 清理阶段，
        # 导致 exe 文件句柄一直被占用（再次打包无法覆盖、单实例误判仍在运行）。
        # 数据与配置均已落盘，启动独立看门狗：2 秒内未正常退出则强制结束进程。
        if getattr(sys, "frozen", False):
            try:
                import threading
                def _hard_exit_watchdog():
                    time.sleep(2.0)
                    os._exit(0)
                threading.Thread(target=_hard_exit_watchdog, daemon=True).start()
            except Exception:
                pass

    # ==================== 视频状态标记 ====================
    def _load_video_status(self):
        """从永久记录建立 video_id -> 下载/上传状态映射。"""
        status = {}
        try:
            rows = self.history.query_with_id(limit=100000)
            for r in rows:
                # r: id,ts,action,status,video_id,title,url,local_path,bvid,detail
                action = r[2] or ""
                vid = r[4] or ""
                if not vid:
                    continue
                entry = status.setdefault(vid, {"downloaded": False, "uploaded": False,
                                                "bvid": "", "local_path": ""})
                if "下载" in action and "上传" not in action and (r[3] or "") == "成功":
                    entry["downloaded"] = True
                    lp = (r[7] or "").strip()
                    if lp and not entry["local_path"]:
                        entry["local_path"] = lp
                if "上传" in action and "字幕" not in action and (r[3] or "") == "成功":
                    entry["uploaded"] = True
                    bvid = (r[8] or "").strip()
                    if bvid:
                        entry["bvid"] = bvid
        except Exception:
            pass
        self._video_status = status

    def _is_dark_theme(self):
        """当前是否深色主题（按窗口调色板判断，与系统浅色/深色一致）。"""
        try:
            return self.palette().color(QPalette.Window).lightness() < 128
        except Exception:
            return False

    def _status_text(self, vid):
        s = self._video_status.get(vid or "", {})
        d, u = s.get("downloaded"), s.get("uploaded")
        dark = self._is_dark_theme()
        if d and u:
            return "已下载+上传", QColor("#C792EA" if dark else "#8E44AD")
        if u:
            return "已上传", QColor("#FF7B7B" if dark else "#C0392B")
        if d:
            return "已下载", QColor("#63B3ED" if dark else "#2980B9")
        return "未处理", QColor("#A0AEC0" if dark else "#888888")

    def _status_tooltip(self, vid):
        """状态列的悬停说明：反映该视频的下载/上传记录。"""
        s = self._video_status.get(vid or "", {})
        d, u = s.get("downloaded"), s.get("uploaded")
        if d and u:
            tip = "已下载过，也已上传到 B站"
            if s.get("bvid"):
                tip += "\nB站 BV号：%s" % s["bvid"]
            return tip
        if u:
            tip = "已上传到 B站"
            if s.get("bvid"):
                tip = "已上传到 B站\nB站 BV号：%s" % s["bvid"]
            return tip
        if d:
            return "已下载到本地（可在「上传到 B站」页下方本地视频列表找到）"
        return "未处理：尚未下载过，也未上传到 B站"

    def _refresh_search_status_cells(self):
        """根据永久记录重画搜索结果「状态」列并重铺勾选行底色（不写日志）。"""
        self._load_video_status()
        if not hasattr(self, "table"):
            return
        for row in range(self.table.rowCount()):
            if row >= len(self.search_results):
                break
            vid = self.search_results[row].get("id", "")
            txt, color = self._status_text(vid)
            self.table.setItem(row, 6, make_cell(txt, self._status_tooltip(vid), color))
            self._apply_search_row_colors(row)
        self.apply_filter()

    def refresh_video_status(self):
        self.begin_log_group("刷新视频状态标记")
        self._refresh_search_status_cells()
        self.notify("已根据永久记录刷新 %d 条视频的状态标记" % self.table.rowCount())

    def _refresh_search_theme_colors(self):
        """浅色/深色主题切换时，同步搜索结果里与主题相关的文字色、状态色和勾选行底色。"""
        if not hasattr(self, "table"):
            return
        dark = self._is_dark_theme()
        for row, v in enumerate(self.search_results):
            if row >= self.table.rowCount():
                break
            date_txt = v.get("upload_date", "—") or "—"
            no_date = (v.get("date_status") in ("need_cookie", "cookie_fail", "quick_mode")
                       or date_txt == "—")
            item = self.table.item(row, 3)
            if item is not None:
                if no_date:
                    item.setForeground(QColor("#A0AEC0" if dark else "#999999"))
                else:
                    item.setData(Qt.ForegroundRole, None)
            url_item = self.table.item(row, 8)
            if url_item is not None:
                url_item.setForeground(QColor("#82B1FF" if dark else "#2b6cb0"))
        self._refresh_search_status_cells()

    # ---- 搜索结果：勾选行整行底色（浅色=浅蓝 / 深色=深蓝，奇偶行深浅不同） ----
    _SEARCH_ROW_TINTS_LIGHT = ("#DCE9FB", "#C9DEF5")
    _SEARCH_ROW_TINTS_DARK = ("#1F3B54", "#274B69")

    def _search_row_tints(self):
        return self._SEARCH_ROW_TINTS_DARK if self._is_dark_theme() else self._SEARCH_ROW_TINTS_LIGHT

    def _apply_search_row_colors(self, row):
        """已勾选行铺整行底色（奇偶两种深浅区分行），未勾选恢复默认交替色。

        底色随浅色/深色主题切换；不给复选框本身设样式表（保留系统原生对勾），
        鼠标选中的行仍由系统高亮色覆盖。
        """
        if not hasattr(self, "table") or not (0 <= row < self.table.rowCount()):
            return
        cb = self.table.cellWidget(row, 0)
        checked = bool(cb.isChecked()) if isinstance(cb, QCheckBox) else False
        color = self._search_row_tints()[row % 2] if checked else None
        for col in range(0, self.table.columnCount()):
            item = self.table.item(row, col)
            if item is None:
                continue
            if color:
                item.setBackground(QBrush(QColor(color)))
            else:
                item.setData(Qt.BackgroundRole, None)
        combo = self._row_format_combo(row)
        if combo is not None:
            if color:
                fg = "#F0F4F8" if self._is_dark_theme() else "#1F1F1F"
                combo.setStyleSheet("QComboBox { background-color: %s; color: %s; }" % (color, fg))
            else:
                combo.setStyleSheet("")

    def _on_search_check_toggled(self, row, checked=False):
        self._apply_search_row_colors(row)
        self._save_search_results()

    def apply_filter(self):
        """按状态筛选显示行（隐藏不匹配的行）。"""
        mode = self.cb_filter.currentData() or "all"
        for row in range(self.table.rowCount()):
            show = True
            if mode != "all" and row < len(self.search_results):
                vid = self.search_results[row].get("id", "")
                s = self._video_status.get(vid, {})
                d, u = s.get("downloaded"), s.get("uploaded")
                if mode == "none":
                    show = not (d or u)
                elif mode == "downloaded":
                    show = bool(d)
                elif mode == "uploaded":
                    show = bool(u)
                elif mode == "both":
                    show = bool(d and u)
            self.table.setRowHidden(row, not show)

    # ==================== 状态栏 / 日志 ====================
    # 统一状态栏文案风格：所有提示都经由此处，带一致的级别前缀
    _STATUS_PREFIX = {
        "info": "· 提示", "success": "✓ 完成", "warn": "! 注意", "error": "× 错误", "busy": "… 进行中",
    }

    def set_status(self, msg, level="info"):
        """统一状态栏文字：所有按钮/后台提示都走这里，风格一致。"""
        prefix = self._STATUS_PREFIX.get(level, "· 提示")
        self.status.showMessage("%s | %s" % (prefix, msg))

    _log_file_lock = threading.Lock()

    def _write_log_file(self, text):
        """把一行/一段日志追加写入 data/yt2bili.log（超过 5MB 自动轮转为 .1）。"""
        try:
            path = os.path.join(data_dir(), "yt2bili.log")
            with self._log_file_lock:
                if os.path.isfile(path) and os.path.getsize(path) > 5 * 1024 * 1024:
                    try:
                        os.replace(path, path + ".1")
                    except Exception:
                        pass
                with open(path, "a", encoding="utf-8") as f:
                    f.write(text + "\n")
        except Exception:
            pass

    def open_log_file(self):
        path = os.path.join(data_dir(), "yt2bili.log")
        if not os.path.isfile(path):
            self.notify("日志文件尚未生成：%s" % path, "warn")
            return
        try:
            if os.name == "nt":
                os.startfile(path)
            else:
                webbrowser.open("file://" + path)
        except Exception as e:
            self.notify("无法打开日志文件: %s" % e, "error")

    def begin_log_group(self, title):
        """开始一个日志组：一次按钮操作产生的多行日志作为整体，双色交替。"""
        import html as _html
        self._log_group_index += 1
        self._log_bg = "#EAF2FB" if self._log_group_index % 2 == 0 else "#FFF6E5"
        now = datetime.now()
        ts = now.strftime("%H:%M:%S")
        self.txt_log.append(
            '<div style="background-color:%s;color:#1f1f1f;padding:2px 4px;">'
            '<b>[%s] %s</b></div>' % (self._log_bg, ts, _html.escape(str(title)))
        )
        self._write_log_file("\n[%s] ===== %s =====" % (
            now.strftime("%Y-%m-%d %H:%M:%S"), str(title)))

    def log(self, msg, level="info"):
        """写一行日志（带当前组背景色），同步到状态栏，并追加写入日志文件。"""
        import html as _html
        now = datetime.now()
        ts = now.strftime("%H:%M:%S")
        prefix = {"info": "", "success": "[完成] ", "warn": "[注意] ", "error": "[错误] "}.get(level, "")
        self.txt_log.append(
            '<div style="background-color:%s;color:#1f1f1f;padding:1px 4px;">[%s] %s</div>'
            % (self._log_bg, ts, _html.escape(prefix + str(msg)))
        )
        self.set_status(msg, level)
        stamp = now.strftime("%Y-%m-%d %H:%M:%S")
        self._write_log_file("\n".join("[%s] %s%s" % (stamp, prefix, ln)
                                       for ln in str(msg).splitlines() or [""]))

    def append_log_block(self, text):
        """写一段多行文本到日志（整块同组背景色，保留换行），并写入日志文件。"""
        import html as _html
        self.txt_log.append(
            '<div style="background-color:%s;color:#1f1f1f;padding:2px 4px;">'
            '<pre style="font-family:inherit;margin:0;color:#1f1f1f;">%s</pre></div>'
            % (self._log_bg, _html.escape(str(text)))
        )
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        body = "\n".join("[%s] %s" % (stamp, ln) for ln in str(text).splitlines())
        self._write_log_file(body)

    def notify(self, msg, level="info"):
        """统一提示：写入日志 + 状态栏，不弹窗。"""
        self.log(msg, level)

    # ==================== 系统桌面通知（不遮挡主窗口） ====================
    def _init_tray(self):
        """创建托盘图标：动态任务状态（箭头/进度/勾叉）、右键菜单与桌面通知兜底。"""
        self._tray_icon = None
        self._tray_status = None
        self._tray_status_action = None
        try:
            if not QSystemTrayIcon.isSystemTrayAvailable():
                return
            icon_path = app_icon_path()
            icon = QIcon(icon_path) if icon_path else self.windowIcon()
            if icon.isNull():
                icon = self.style().standardIcon(QStyle.SP_ArrowDown)
            tray = QSystemTrayIcon(icon, self)
            tray.setToolTip(APP_TITLE)
            menu = QMenu(self)
            act_status = menu.addAction("状态：空闲（无进行中任务）")
            act_status.triggered.connect(self._on_tray_status_clicked)
            menu.addSeparator()
            act_show = menu.addAction("显示主窗口")
            act_show.triggered.connect(self._show_from_tray)
            menu.addSeparator()
            for idx, tab_title in enumerate(("① 搜索与下载", "② 上传到 B站", "③ 日志记录")):
                act_tab = menu.addAction("切换到 " + tab_title)
                act_tab.triggered.connect(
                    lambda _checked=False, i=idx: self._show_tab_from_tray(i))
            menu.addSeparator()
            act_quit = menu.addAction("退出")
            act_quit.triggered.connect(self._quit_from_tray)
            tray.setContextMenu(menu)
            tray.activated.connect(self._on_tray_activated)
            tray.show()
            self._tray_icon = tray
            self._tray_status_action = act_status
            try:
                on = str((self.cfg or {}).get("tray_animate", "true")).lower() not in (
                    "0", "false", "no", "off")
            except Exception:
                on = True
            self._tray_status = TrayStatusController(
                tray, icon, base_title=APP_TITLE,
                menu_action=act_status, enabled=on, parent=self)
        except Exception:
            self._tray_icon = None
            self._tray_status = None
            self._tray_status_action = None

    def _on_tray_status_clicked(self):
        """点击托盘菜单状态行：跳到当前活跃任务所在标签页。"""
        st = getattr(self, "_tray_status", None)
        if st is not None:
            mode = st.current_mode()
            if mode in ("down", "both", "partial", "error"):
                self._show_tab_from_tray(0)
                return
            if mode in ("up", "success"):
                self._show_tab_from_tray(1)
                return
        self._show_from_tray()

    def _show_from_tray(self):
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def _show_tab_from_tray(self, idx):
        """从托盘菜单显示主窗口并切换到指定标签页。"""
        self._show_from_tray()
        try:
            if 0 <= idx < self.tabs.count():
                self.tabs.setCurrentIndex(idx)
        except Exception:
            pass

    def _quit_from_tray(self):
        """托盘菜单「退出」：真正退出程序（不受「关闭窗口后台运行」影响）。"""
        self._force_quit = True
        self.close()

    def _on_tray_activated(self, reason):
        if reason in (QSystemTrayIcon.Trigger, QSystemTrayIcon.DoubleClick):
            self._show_from_tray()

    def desktop_notify(self, title, message, level="info"):
        """桌面通知：程序自绘右下角弹窗（不依赖 Windows 通知开关/托盘气泡，不抢焦点）。

        可在「下载设置与进度」里用「桌面通知」复选框关闭（默认开启，配置持久化到 config.json）。
        点击弹窗会显示主窗口并让它关闭；失败时再退回托盘气泡。
        level: info / success / warn / error（影响色条与停留时长）。
        """
        if hasattr(self, "chk_desktop_notify") and not self.chk_desktop_notify.isChecked():
            return False
        text = str(message or "")
        try:
            self._toasts.show(
                str(title), text, level=level,
                duration=7500 if level in ("error", "warn") else 5500,
                on_click=self._show_from_tray, dark=self._is_dark_theme())
            try:
                QApplication.alert(self, 2000)
            except Exception:
                pass
            return True
        except Exception:
            pass
        try:
            if self._tray_icon is not None:
                try:
                    self._tray_icon.showMessage(str(title), text, QSystemTrayIcon.Information, 6000)
                except TypeError:
                    self._tray_icon.showMessage(str(title), text, self._tray_icon.icon(), 6000)
                return True
        except Exception:
            pass
        return False

    # ==================== 标签页1 逻辑 ====================
    def on_date_preset(self, idx):
        mapping = {1: "today", 2: "week", 3: "month", 4: "year"}
        if idx in mapping:
            self.ed_date.setText(mapping[idx])
        elif idx == 0:
            self.ed_date.clear()

    def on_no_proxy_toggled(self, checked):
        """切换直连模式时，禁用/启用代理输入框。"""
        self.ed_ip.setEnabled(not checked)
        self.ed_port.setEnabled(not checked)

    def current_proxy(self):
        """返回当前应使用的代理地址；勾选「不使用代理」时返回 None（直连）。"""
        if self.chk_no_proxy.isChecked():
            return None
        return proxy_url(self.ed_ip.text(), self.ed_port.text())

    def test_proxy(self):
        import requests
        self.begin_log_group("测试代理连通性")
        if self.chk_no_proxy.isChecked():
            self.log("当前设置为「不使用代理（直连）」，测试直连 YouTube ...")
            try:
                r = requests.get("https://www.youtube.com", timeout=12)
                self.notify("直连可用！YouTube 返回 HTTP %d" % r.status_code)
            except Exception as e:
                self.notify("直连失败: %s" % e, "error")
            return
        p = proxy_url(self.ed_ip.text(), self.ed_port.text())
        if not p:
            self.notify("请填写代理 IP 和端口", "warn")
            return
        self.log("测试代理: " + p)
        try:
            r = requests.get("https://www.youtube.com", proxies={"http": p, "https": p}, timeout=12)
            self.notify("代理可用！YouTube 返回 HTTP %d" % r.status_code)
        except Exception as e:
            self.notify("代理测试失败: %s" % e, "error")

    # ==================== Cookie 开关 / 状态 ====================
    def current_browser(self):
        """当前生效的浏览器 Cookie 来源；关闭总开关或选「不使用」时返回 None。"""
        if not self.chk_cookie.isChecked():
            return None
        return self.cb_browser.currentData() or None

    def current_cookie_file(self):
        """当前生效的 Cookie 文件；关闭总开关时返回空串。"""
        if not self.chk_cookie.isChecked():
            return ""
        return self.ed_cookies_file.text().strip()

    def cookie_mode_info(self):
        """返回 (mode, detail, missing)：mode = file / browser / none。"""
        if not self.chk_cookie.isChecked():
            return "none", "", False
        cf = self.ed_cookies_file.text().strip()
        browser = self.cb_browser.currentData() or None
        if cf and os.path.isfile(cf):
            return "file", cf, False
        missing = bool(cf)
        if browser:
            return "browser", browser, missing
        return "none", "", missing

    def _cookie_mode_text(self):
        mode, detail, missing = self.cookie_mode_info()
        if mode == "file":
            return "当前 Cookie：使用 Cookie 文件（优先）→ %s" % os.path.basename(detail)
        if mode == "browser":
            txt = "当前 Cookie：读取浏览器 %s 的 Cookie" % detail
            if missing:
                txt = "Cookie 文件不存在（已忽略）；" + txt
            return txt
        if missing:
            return "当前 Cookie：不使用（Cookie 文件路径不存在，已忽略）"
        return "当前 Cookie：不使用（未登录状态，下载/查询可能触发机器人验证）"

    def _on_cookie_ui_changed(self, *args):
        if not hasattr(self, "lbl_cookie_mode"):
            return
        mode, detail, missing = self.cookie_mode_info()
        self.lbl_cookie_mode.setText(self._cookie_mode_text())
        dark = self.palette().color(QPalette.Window).lightness() < 128
        if mode == "file":
            color = "#66BB6A" if dark else "#2E7D32"
        elif mode == "browser":
            color = "#82B1FF" if dark else "#1565C0"
        else:
            color = "#EF5350" if dark else "#C0392B"
        self.lbl_cookie_mode.setStyleSheet("color:%s; font-size: 11px;" % color)

    def clear_cookies_file(self):
        self.ed_cookies_file.clear()
        self.notify("已清空 Cookie 文件；" + self._cookie_mode_text())

    def pick_cookies_file(self):
        path, _ = QFileDialog.getOpenFileName(self, "选择 YouTube cookies.txt", "", "文本文件 (*.txt)")
        if path:
            self.ed_cookies_file.setText(path)

    def show_cookie_file_help(self):
        """在日志窗口显示 Cookie 文件导出指引（不弹窗）。"""
        self.begin_log_group("YouTube Cookie 文件说明")
        help_text = (
            "\n===== YouTube cookies.txt 文件说明 =====\n"
            "作用：下载高清视频时用来通过 YouTube 的登录验证（搜索一般不需要）。\n"
            "格式：Netscape cookies.txt，纯文本，每行一个 cookie，包含域名、名称、值等。\n"
            "导出方法（推荐）：\n"
            "  1. 浏览器安装扩展「Get cookies.txt LOCALLY」（Edge/Chrome 都有）；\n"
            "  2. 打开并登录 youtube.com；\n"
            "  3. 点扩展图标 → Export → 保存为 cookies.txt；\n"
            "  4. 在本界面点「浏览...」选中该文件。\n"
            "注意：也可用上面的「YouTube 登录」下拉框直接选 edge/chrome 读取浏览器 Cookie，\n"
            "      但新版 Chrome/Edge 的加密可能导致读取失败，此时请用上面的扩展导出方式。\n"
            "优先级：Cookie 文件 > 浏览器。要完全不用 Cookie：取消勾选「使用 Cookie」，\n"
            "      或「YouTube 登录」选「不使用（关闭 Cookie）」并清空 Cookie 文件。\n"
            "cookies.txt 等同账号凭证，请勿泄露。\n"
            "=====================================\n"
        )
        self.append_log_block(help_text)
        self.notify("Cookie 文件导出方法已显示在下方日志窗口（③ 日志记录标签页）。")

    # ==================== 清晰度/格式下拉框（预估大小列 & 下载设置） ====================
    def _fill_quality_combo_coarse(self):
        self.cb_quality.blockSignals(True)
        self.cb_quality.clear()
        for label, key in COARSE_QUALITIES:
            self.cb_quality.addItem(label, key)
        self.cb_quality.blockSignals(False)
        self._select_quality_coarse()

    def _select_quality_coarse(self):
        self._quality_detail_row = -1
        idx = self.cb_quality.findData(self._quality_key)
        self.cb_quality.blockSignals(True)
        self.cb_quality.setCurrentIndex(idx if idx >= 0 else 0)
        self.cb_quality.blockSignals(False)

    def _default_cell_text(self):
        key = self._quality_key or "best"
        if key == "best":
            return "默认最高画质"
        return "默认 %s" % QUALITY_LABELS.get(key, key)

    @staticmethod
    def _style_combo_popup(combo):
        try:
            combo.view().setMinimumWidth(max(combo.width(), 260))
        except Exception:
            pass

    @staticmethod
    def _format_option_tooltip(f):
        kind = ("含音频：单个文件直接下载" if f.get("has_audio")
                else "仅视频：下载该视频流后自动合并最佳音频（实际文件会略大于所列视频大小）")
        return "%s\n%s\n预估大小按码率×时长估算，仅供参考；实际以 yt-dlp 下载为准。" % (
            format_label(f), kind)

    def _refresh_unprobed_size_cells(self):
        """默认清晰度预设变化后，更新未查询清晰度行（纯文字）的显示。"""
        if not hasattr(self, "table"):
            return
        txt = self._default_cell_text()
        tip = ("尚未查询清晰度：下载时使用「%s」。\n选中后点「查询选中视频的清晰度/预估大小」可展开各种格式/大小。" %
               QUALITY_LABEL_BY_KEY.get(self._quality_key, "最高画质（默认）"))
        for row, v in enumerate(self.search_results):
            if v.get("formats"):
                continue
            self.table.setItem(row, 7, make_cell(txt, tip))
            self._apply_search_row_colors(row)

    def _row_format_combo(self, row):
        w = self.table.cellWidget(row, 7)
        return w if isinstance(w, QComboBox) else None

    def _install_row_format_combo(self, row, v):
        """给已查询到清晰度的行安装「格式/大小」下拉框。"""
        fmts = v.get("formats") or []
        if not fmts:
            return
        combo = QComboBox()
        combo.addItem("默认（跟随下载设置）", "")
        for f in fmts:
            combo.addItem(format_label(f), str(f.get("format_id") or ""))
            combo.setItemData(combo.count() - 1, self._format_option_tooltip(f), Qt.ToolTipRole)
        combo.addItem("仅音频（只下载音频）", "__audio__")
        cur = v.get("selected_fmt_id") or ""
        idx = combo.findData(cur)
        combo.setCurrentIndex(idx if idx >= 0 else 0)
        combo.setToolTip("为该视频单独选择下载格式/大小（点右侧 ▼ 展开）：\n"
                         "选「默认」则跟随下方「下载设置-清晰度」（默认最高画质）。\n"
                         "这里的选择与「下载设置-清晰度」下拉框对当前选中行是同步的。")
        combo.currentIndexChanged.connect(lambda _i, r=row, c=combo: self.on_row_format_changed(r, c))
        self._style_combo_popup(combo)
        self.table.setCellWidget(row, 7, combo)
        self._apply_search_row_colors(row)

    def _sync_row_format_combo(self, row):
        combo = self._row_format_combo(row)
        if combo is None or not (0 <= row < len(self.search_results)):
            return
        v = self.search_results[row]
        idx = combo.findData(v.get("selected_fmt_id") or "")
        combo.blockSignals(True)
        combo.setCurrentIndex(idx if idx >= 0 else 0)
        combo.blockSignals(False)

    def _current_table_row(self):
        rows = self.table.selectionModel().selectedRows()
        return rows[0].row() if rows else -1

    def _update_quality_combo_for_row(self, row):
        """「下载设置-清晰度」跟随当前选中行：已查询 → 该行各种格式/大小；否则 → 默认清晰度预设。"""
        if not hasattr(self, "cb_quality"):
            return
        v = self.search_results[row] if 0 <= row < len(self.search_results) else None
        fmts = (v or {}).get("formats") or []
        self.cb_quality.blockSignals(True)
        try:
            self.cb_quality.clear()
            if v is not None and fmts:
                self._quality_detail_row = row
                self.cb_quality.addItem("默认（跟随下载设置）", "")
                for f in fmts:
                    self.cb_quality.addItem(format_label(f), str(f.get("format_id") or ""))
                    self.cb_quality.setItemData(self.cb_quality.count() - 1,
                                                self._format_option_tooltip(f), Qt.ToolTipRole)
                self.cb_quality.addItem("仅音频（只下载音频）", "__audio__")
                idx = self.cb_quality.findData(v.get("selected_fmt_id") or "")
                self.cb_quality.setCurrentIndex(idx if idx >= 0 else 0)
            else:
                self._quality_detail_row = -1
                for label, key in COARSE_QUALITIES:
                    self.cb_quality.addItem(label, key)
                idx = self.cb_quality.findData(self._quality_key)
                self.cb_quality.setCurrentIndex(idx if idx >= 0 else 0)
            self._style_combo_popup(self.cb_quality)
        finally:
            self.cb_quality.blockSignals(False)

    def on_row_format_changed(self, row, combo):
        """预估大小列的下拉框选择变化：记录该行的格式，并同步「下载设置-清晰度」。"""
        if not (0 <= row < len(self.search_results)):
            return
        v = self.search_results[row]
        v["selected_fmt_id"] = combo.currentData() or ""
        self._save_search_results()
        if self._current_table_row() == row:
            self._update_quality_combo_for_row(row)

    def on_quality_combo_changed(self, idx):
        """「下载设置-清晰度」变化：明细模式改当前选中行的格式；预设模式改默认清晰度。"""
        data = self.cb_quality.currentData()
        if data is None:
            return
        row = self._quality_detail_row
        if 0 <= row < len(self.search_results) and (self.search_results[row].get("formats") or []):
            self.search_results[row]["selected_fmt_id"] = data or ""
            self._sync_row_format_combo(row)
            self._save_search_results()
        else:
            self._quality_key = data if data in QUALITY_LABEL_BY_KEY else "best"
            self._refresh_unprobed_size_cells()
            self._save_search_results()
            self._save_config()

    def _quality_desc(self):
        """当前下载设置清晰度的可读描述（日志/提示）。"""
        row = self._quality_detail_row
        if 0 <= row < len(self.search_results):
            _sel, _qkey, desc = resolve_video_format(self.search_results[row], self._quality_key)
            return desc
        return QUALITY_LABEL_BY_KEY.get(self._quality_key, "最高画质（默认）")

    def on_row_selected(self):
        """选中一行时：更新提示，并让「下载设置-清晰度」显示该行已查询到的各种格式/大小。"""
        rows = self.table.selectionModel().selectedRows()
        if not rows:
            self._update_quality_combo_for_row(-1)
            return
        row = rows[0].row()
        if 0 <= row < len(self.search_results):
            v = self.search_results[row]
            if v.get("size_text"):
                self.lbl_probe.setText("已缓存预估大小: %s（点按钮可刷新并查看各清晰度）" % v["size_text"])
        self._update_quality_combo_for_row(row)

    def do_probe(self):
        """查询选中视频的清晰度与预估大小（支持多选，逐个查询）。"""
        self.begin_log_group("查询清晰度 / 预估大小")
        rows = [idx.row() for idx in self.table.selectionModel().selectedRows()]
        if not rows:
            self.notify("请先在列表中选中视频（可多选），再查询大小", "warn")
            return
        rows = [r for r in rows if r < len(self.search_results)]
        if not rows:
            return
        self._probe_queue = list(rows)      # 待查询的行
        self._probe_total = len(rows)
        self.btn_probe.setEnabled(False)
        self.log("查询网络方式: %s" % ("直连（不使用代理）" if self.chk_no_proxy.isChecked()
                                        else ("代理 " + (self.current_proxy() or "未填写"))))
        self.notify("共选中 %d 个视频，将逐个查询清晰度与预估大小" % len(rows))
        self._start_next_probe()

    def _start_next_probe(self):
        """从队列取下一个视频开始查询。"""
        if not getattr(self, "_probe_queue", None):
            self.btn_probe.setEnabled(True)
            self.lbl_probe.setText("查询完成（明细见日志窗口）")
            return
        row = self._probe_queue.pop(0)
        done_n = self._probe_total - len(self._probe_queue)
        v = self.search_results[row]
        self.lbl_probe.setText("正在查询 [%d/%d] %s ..." % (done_n, self._probe_total, v["title"][:24]))
        proxy = self.current_proxy()
        browser = self.current_browser()
        w = ProbeWorker(v["url"], proxy, self.current_cookie_file(), browser)
        w.log.connect(self.log)
        w.done.connect(lambda res, r=row, ww=w: self.on_probe_done(r, res, ww))
        w.failed.connect(lambda msg, r=row, ww=w: self.on_probe_failed(msg, r, ww))
        self.workers.append(w)
        w.start()

    def _finish_probe_item(self, worker):
        """一个视频查询结束（成功或失败）后，继续查下一个。"""
        if worker in self.workers:
            self.workers.remove(worker)
        QTimer.singleShot(0, self._start_next_probe)

    def on_probe_done(self, row, res, worker=None):
        formats = res.get("formats") or []
        subs = res.get("subs") or {}
        if not formats:
            self.lbl_probe.setText("未获取到信息（可能需要 Cookie）")
            self.notify("《%s》未获取到清晰度信息，请配置浏览器 Cookie 或 cookies.txt 后重试" %
                        self.search_results[row]["title"][:24], "warn")
            if worker:
                self._finish_probe_item(worker)
            return
        # 写入日志窗口（按清晰度列出大小）
        lines = ["\n===== 清晰度与预估大小: %s =====" % res.get("title", "")[:60]]
        for f in formats:
            audio = "含音频" if f.get("has_audio") else "仅视频"
            lines.append("  %dp  %s  %s  %s  %s" % (
                f["height"], f.get("fps") or "", f["size_text"], f.get("ext"), audio))
        lines.append("  可用字幕: %s" % (", ".join(list(subs.keys())[:20]) or "无"))
        lines.append("  注：B站单个视频上限 5GB；以上为估算值，实际以 yt-dlp 下载为准。")
        lines.append("=====================================\n")
        self.append_log_block("\n".join(lines))
        # 表格局部的「清晰度/预估大小」列变成下拉框：列出所有查询到的格式/大小供逐视频选择
        best = formats[0]
        v = self.search_results[row]
        v["formats"] = formats
        v["size_text"] = best["size_text"]
        v["size_bytes"] = best["size_bytes"]
        v["size_height"] = best["height"]
        # 重新查询时保留之前的选择（若该 format_id 仍存在），否则回到默认
        cur_sel = v.get("selected_fmt_id") or ""
        valid_ids = {str(f.get("format_id") or "") for f in formats}
        if cur_sel and cur_sel != "__audio__" and cur_sel not in valid_ids:
            v["selected_fmt_id"] = ""
        self._install_row_format_combo(row, v)
        if self._current_table_row() == row:
            self._update_quality_combo_for_row(row)
        self._save_search_results()
        self.lbl_probe.setText("《%s》查到 %d 个格式，可在「清晰度/预估大小」列下拉选择（最高 %dp 约 %s）" % (
            v["title"][:18], len(formats), best["height"], best["size_text"]))
        self.notify("《%s》查到 %d 个格式/大小，已在表格该列和「下载设置-清晰度」下拉框显示（默认最高画质）。" % (
            v["title"][:20], len(formats)))
        if worker:
            self._finish_probe_item(worker)

    def on_probe_failed(self, msg, row=None, worker=None):
        self.lbl_probe.setText("查询失败（见日志）")
        title = self.search_results[row]["title"][:20] if row is not None and row < len(self.search_results) else ""
        low = msg.lower()
        if "bot" in low or "cookies" in low or "sign in" in low:
            tip = ("YouTube 需要登录验证（机器人检测）。查询清晰度/大小走的是和搜索相同的网络设置"
                   "（当前：%s），但读取视频详情比搜索更容易被风控，请在顶部配置浏览器 Cookie 或 cookies.txt 后重试。"
                   % ("直连" if self.chk_no_proxy.isChecked() else "代理"))
            self.notify("查询失败%s: %s" % ("《%s》" % title if title else "", tip), "error")
        else:
            self.notify("查询失败%s: %s" % ("《%s》" % title if title else "", msg), "error")
        if worker:
            self._finish_probe_item(worker)
        elif getattr(self, "_probe_queue", None):
            self.btn_probe.setEnabled(True)
            self._probe_queue = []

    def pick_save_dir(self):
        d = QFileDialog.getExistingDirectory(self, "选择保存文件夹", self.ed_save_dir.text() or app_dir())
        if d:
            self.ed_save_dir.setText(d)

    def open_link(self, item):
        row = item.row()
        if 0 <= row < len(self.search_results):
            webbrowser.open(self.search_results[row]["url"])

    def show_table_context_menu(self, pos):
        """搜索结果右键菜单：复制地址/标题，按情况提供本地路径与 B站地址操作。"""
        item = self.table.itemAt(pos)
        if not item:
            return
        row = item.row()
        if row < 0 or row >= len(self.search_results):
            return
        v = self.search_results[row]
        vid = (v.get("id") or "").strip()
        self._load_video_status()
        s = self._video_status.get(vid, {})
        path = (s.get("local_path") or "").strip()
        if not path:
            for e in getattr(self, "_local_entries", []):
                if vid and (e.get("video_id") or "") == vid and (e.get("local_path") or "").strip():
                    path = e["local_path"].strip()
                    break
        bi_url = self._bili_video_url(s.get("bvid"))
        menu = QMenu(self)
        act_url = menu.addAction("复制视频地址")
        act_title = menu.addAction("复制标题")
        act_open = menu.addAction("在浏览器打开")
        menu.addSeparator()
        act_copy_all = menu.addAction("复制地址+标题")
        act_copy_path = act_open_dir = act_open_bi = None
        if path:
            menu.addSeparator()
            act_copy_path = menu.addAction("复制本地路径")
            if os.path.isfile(path) or os.path.isdir(os.path.dirname(path)):
                act_open_dir = menu.addAction("打开所在文件夹")
        if bi_url:
            menu.addSeparator()
            act_open_bi = menu.addAction("在浏览器打开Bilibili地址")
        chosen = menu.exec(self.table.viewport().mapToGlobal(pos))
        if chosen is None:
            return
        if chosen == act_url:
            self._copy_text(v.get("url", ""), "已复制视频地址")
        elif chosen == act_title:
            self._copy_text(v.get("title", ""), "已复制标题")
        elif chosen == act_open:
            self._open_url_in_browser(v.get("url", ""), "视频地址")
        elif chosen == act_copy_all:
            self._copy_text("%s\n%s" % (v.get("title", ""), v.get("url", "")), "已复制标题+地址")
        elif chosen == act_copy_path:
            self._copy_text(path, "已复制本地路径")
        elif chosen == act_open_dir:
            self._open_local_folder(path)
        elif chosen == act_open_bi:
            self._open_url_in_browser(bi_url, "Bilibili 地址")

    def select_all(self, checked):
        for row in range(self.table.rowCount()):
            cb = self.table.cellWidget(row, 0)
            if cb:
                cb.blockSignals(True)
                cb.setChecked(checked)
                cb.blockSignals(False)
                self._apply_search_row_colors(row)
        self._save_search_results()

    def do_search(self):
        self.begin_log_group("搜索 YouTube 视频")
        keyword = self.ed_keyword.commit().strip()
        channel = self.ed_channel.commit().strip()
        if not keyword and not channel:
            self.notify("请输入搜索关键词 / 粘贴 YouTube 视频地址，或填写限定频道", "warn")
            return
        ref = parse_video_ref(keyword)
        if ref:
            self.log("检测到 YouTube 视频地址（视频ID: %s），直接加入搜索结果，不执行关键词搜索" % ref["id"])
            if channel:
                self.log("已粘贴视频地址，忽略「限定频道」输入: %s" % channel)
            channel = ""
        elif channel:
            self.log("限定频道搜索: 频道输入「%s」（关键词: %s）" % (channel, keyword or "（空，列出频道最新视频）"))
        proxy = self.current_proxy()
        self.btn_search.setEnabled(False)
        self.btn_search.setText("搜索中...")
        self.table.setRowCount(0)

        browser = self.current_browser()
        w = SearchWorker(keyword, self.sp_count.value(), self.ed_date.text().strip(),
                         proxy, self.current_cookie_file(), browser, channel=channel)
        w.log.connect(self.log)
        w.done.connect(self.on_search_done)
        w.failed.connect(self.on_worker_failed)
        self.workers.append(w)
        w.start()

    def _search_cache_path(self):
        return os.path.join(data_dir(), "last_search.json")

    def _save_search_results(self):
        """把当前搜索结果（含勾选状态、已查到的预估大小）保存到 data/last_search.json。"""
        try:
            items = []
            for row, v in enumerate(self.search_results):
                d = dict(v)
                cb = self.table.cellWidget(row, 0)
                if cb is not None:
                    d["_checked"] = bool(cb.isChecked())
                items.append(d)
            payload = {
                "saved_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "keyword": self.ed_keyword.text().strip(),
                "channel": self.ed_channel.text().strip(),
                "date_filter": self.ed_date.text().strip(),
                "results": items,
            }
            path = self._search_cache_path()
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=1)
            os.replace(tmp, path)
        except Exception:
            pass

    def _restore_last_search(self):
        """启动时恢复上次的搜索结果列表。"""
        path = self._search_cache_path()
        if not os.path.isfile(path):
            return
        try:
            with open(path, encoding="utf-8") as f:
                payload = json.load(f)
            results = payload.get("results") or []
            if not results:
                return
            if "channel" in payload and hasattr(self, "ed_channel"):
                self.ed_channel.setText(payload.get("channel") or "")
            self._render_search_results(results)
            self.log("已恢复上次搜索结果 %d 条（保存于 %s）" % (
                len(results), payload.get("saved_at", "未知")))
        except Exception as e:
            self.log("恢复上次搜索结果失败（已忽略）: %s" % e, "warn")

    def on_search_done(self, results):
        self.btn_search.setEnabled(True)
        self.btn_search.setText("搜索 YouTube")
        self._render_search_results(results)
        self._save_search_results()
        if results:
            self.log("搜索完成，共 %d 条（右键可复制地址/标题/本地路径、打开所在文件夹或Bilibili地址；双击打开浏览器；状态列根据永久记录自动标记）" % len(results))
        else:
            self.notify("没有搜索到视频：请检查关键词、时间过滤器，或查看日志窗口（③ 日志记录）里的提示", "warn")

    def _render_search_results(self, results):
        """把搜索结果填入表格（搜索结果表 9 列）。"""
        # 先清空旧结果与旧行：避免旧行的格式下拉框在销毁时触发信号改到新数据上
        self.search_results = []
        self._load_video_status()
        self.table.setRowCount(0)
        self.search_results = results
        self.table.setRowCount(len(results))
        for i, v in enumerate(results):
            cb = QCheckBox()
            cb.setChecked(bool(v.get("_checked", True)))
            cb.setToolTip("勾选后参与下载（勾选行整行底色，选中行仍是系统高亮色）")
            cb.toggled.connect(lambda checked, r=i: self._on_search_check_toggled(r, checked))
            self.table.setItem(i, 0, QTableWidgetItem(""))
            self.table.setCellWidget(i, 0, cb)
            title = v.get("title", "")
            self.table.setItem(i, 1, make_cell(title, "完整标题：\n" + title))
            self.table.setItem(i, 2, make_cell(v.get("channel", ""), "YouTube 频道：\n" + str(v.get("channel", ""))))
            # 上传时间：无 Cookie 时显示"—"，给出说明
            date_txt = v.get("upload_date", "—") or "—"
            no_date = v.get("date_status") in ("need_cookie", "cookie_fail", "quick_mode") or date_txt == "—"
            if no_date:
                date_tip = "未获取到单条上传时间\n原因：这是 YouTube 快速搜索模式的平台限制（不返回每条视频的精确上传日期）。\n时间过滤器本身已在搜索时由 YouTube 服务端生效。"
            else:
                date_tip = "上传日期：%s" % date_txt
            date_color = QColor("#A0AEC0" if self._is_dark_theme() else "#999999") if no_date else None
            self.table.setItem(i, 3, make_cell(date_txt, date_tip, date_color))
            dur = v.get("duration", "")
            self.table.setItem(i, 4, make_cell(dur, "视频时长：%s" % (dur if dur else "未知")))
            views = "{:,}".format(v.get("view_count", 0))
            self.table.setItem(i, 5, make_cell(views, "%s 次观看" % views))
            # 状态列
            vid = v.get("id", "")
            st_txt, st_color = self._status_text(vid)
            self.table.setItem(i, 6, make_cell(st_txt, self._status_tooltip(vid), st_color))
            # 清晰度/预估大小：查询过 → 下拉框（各种格式/大小）；没查询过 → 默认最高画质
            if v.get("formats"):
                self._install_row_format_combo(i, v)
            else:
                tip = ("尚未查询清晰度：下载时使用「%s」。\n选中后点「查询选中视频的清晰度/预估大小」可展开各种格式/大小。" %
                       QUALITY_LABEL_BY_KEY.get(self._quality_key, "最高画质（默认）"))
                self.table.setItem(i, 7, make_cell(self._default_cell_text(), tip))
            url = v.get("url", "")
            link_color = "#82B1FF" if self._is_dark_theme() else "#2b6cb0"
            self.table.setItem(i, 8, make_cell(url, "视频地址（双击在浏览器打开）：\n%s" % url, QColor(link_color)))
            self._apply_search_row_colors(i)
        self.apply_filter()
        self._update_quality_combo_for_row(self._current_table_row())
        if results:
            self.log("搜索完成，共 %d 条（右键可复制地址/标题/本地路径、打开所在文件夹或Bilibili地址；双击打开浏览器；状态列根据永久记录自动标记）" % len(results))
        else:
            self.notify("没有搜索到视频：请检查关键词、时间过滤器，或查看日志窗口（③ 日志记录）里的提示", "warn")

    def do_download(self):
        self.begin_log_group("下载选中视频")
        selected = []
        for row in range(self.table.rowCount()):
            cb = self.table.cellWidget(row, 0)
            if cb and cb.isChecked() and row < len(self.search_results):
                selected.append(self.search_results[row])
        if not selected:
            self.notify("请先勾选要下载的视频", "warn")
            return

        save_dir = self.ed_save_dir.text().strip() or os.path.join(app_dir(), "downloads")
        prefix = self.ed_filename.text().strip()
        if prefix:
            for v in selected:
                v["title"] = "%s_%s" % (prefix, v["title"])

        proxy = self.current_proxy()
        self.btn_download.setEnabled(False)
        self.prog_download.setValue(0)
        browser = self.current_browser()
        # 每个视频：若在「清晰度/预估大小」列下拉框选了具体格式 → 用该格式；
        # 否则用「下载设置-清晰度」的默认值（未查询过/未单独选择时默认最高画质）。
        default_quality = self._quality_key or "best"
        for v in selected:
            fid = v.get("selected_fmt_id") or ""
            if fid and fid != "__audio__":
                f = next((x for x in (v.get("formats") or [])
                          if str(x.get("format_id") or "") == fid), None)
                if f and (f.get("size_bytes") or 0) > 5 * 1024 ** 3:
                    self.notify("提醒：%s 所选格式约 %s，超过 B站 5GB 上限，建议换更小格式。" % (
                        v["title"][:30], format_label(f)), "warn")
            elif not fid and v.get("size_bytes", 0) > 5 * 1024 ** 3:
                self.notify("提醒：%s 的最高画质约 %s，超过 B站 5GB 上限，建议在预估大小列选更低格式。"
                            % (v["title"][:30], v.get("size_text", "未知")), "warn")
        subtitle_mode = self.cb_subtitle.currentData() or "none"
        w = DownloadWorker(selected, save_dir, proxy, self.current_cookie_file(),
                           browser, quality=default_quality, subtitle_mode=subtitle_mode,
                           max_attempts=self.sp_retries.value(), task_id=self._next_task_id())
        self._bind_download_worker(w)
        w.start()

    def _bind_download_worker(self, w):
        """统一连接 DownloadWorker 信号并初始化下载队列显示。"""
        w.log.connect(self.log)
        w.progress.connect(self.on_download_progress)
        w.item_done.connect(self.on_item_downloaded)
        w.item_failed.connect(self.on_item_download_failed)
        w.failed.connect(self._on_download_worker_failed)
        w.done.connect(lambda r: self.on_download_all_done(r))
        w.queue_changed.connect(self._on_download_queue_changed)
        self._download_fail_count = 0
        self._download_batch_total = len(getattr(w, "videos", []) or [])
        self._download_queue_settings = dict(getattr(w, "settings", {}) or {})
        self._download_worker_running = True
        self.workers.append(w)
        self._set_download_queue(w.queue_snapshot())

    def _on_download_queue_changed(self, queue):
        self._set_download_queue(queue)
        st = getattr(self, "_tray_status", None)
        if st is None:
            return
        active = next((q for q in (queue or []) if q.get("state") == "下载中"), None)
        if active is None:
            st.clear_download()
        else:
            total = len(queue or [])
            seq = "%d/%d" % (active.get("seq", 0), total) if total else ""
            st.set_download(active.get("title") or active.get("id") or "视频",
                            active.get("progress"), seq=seq, detail=active.get("detail", ""))

    def _on_download_worker_failed(self, msg):
        st = getattr(self, "_tray_status", None)
        if st is not None:
            st.mark_error("下载失败", detail=msg)
        self.on_worker_failed(msg)

    def _download_queue_path(self):
        return os.path.join(data_dir(), "download_queue.json")

    def _set_download_queue(self, queue):
        self._download_queue = [dict(x) for x in (queue or [])]
        self._save_download_queue()
        if self._queue_dialog is not None and self._queue_dialog.isVisible():
            self._queue_dialog.set_queue(self._download_queue,
                                         running=self._download_worker_running)
        total = len(self._download_queue)
        if total:
            done = sum(1 for x in self._download_queue
                       if x.get("state") in ("成功", "失败"))
            self.btn_queue.setText("查看下载队列 %d/%d" % (done, total))
        else:
            self.btn_queue.setText("查看下载队列")

    def _save_download_queue(self):
        """把最后一次下载队列快照与运行参数保存到 data/download_queue.json。"""
        try:
            payload = {
                "saved_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "settings": dict(getattr(self, "_download_queue_settings", {}) or {}),
                "queue": self._download_queue,
            }
            path = self._download_queue_path()
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=1)
            os.replace(tmp, path)
        except Exception:
            pass

    def _restore_download_queue(self):
        """启动时恢复最后一次下载队列；上次关闭时未完成的任务标为失败，便于一键重跑。"""
        path = self._download_queue_path()
        if not os.path.isfile(path):
            return
        try:
            with open(path, encoding="utf-8") as f:
                payload = json.load(f)
            queue = payload.get("queue") or []
            if not queue:
                return
            self._download_queue_settings = dict(payload.get("settings") or {})
            interrupted = 0
            for q in queue:
                if q.get("state") not in ("成功", "失败"):
                    prev = q.get("state") or "未知"
                    q["state"] = "失败"
                    q["detail"] = ("%s；软件关闭时任务未完成（原状态：%s），可重新运行失败任务"
                                   % (str(q.get("detail") or "").strip(), prev))[:220]
                    interrupted += 1
            self._download_worker_running = False
            self._set_download_queue(queue)
            self.log("已恢复上次下载队列 %d 项（保存于 %s%s）" % (
                len(queue), payload.get("saved_at", "未知"),
                ("；其中 %d 项因软件关闭中断，已标为失败" % interrupted) if interrupted else ""))
        except Exception as e:
            self.log("恢复上次下载队列失败（已忽略）: %s" % e, "warn")

    def show_download_queue(self):
        if self._queue_dialog is None:
            self._queue_dialog = DownloadQueueDialog(self)
            self._queue_dialog.retry_failed_requested.connect(self.retry_failed_downloads)
            self._queue_dialog.chk_retry_until_done.toggled.connect(self._on_auto_retry_toggled)
        if getattr(self, "_auto_retry_failed", False):
            self._queue_dialog.chk_retry_until_done.blockSignals(True)
            self._queue_dialog.chk_retry_until_done.setChecked(True)
            self._queue_dialog.chk_retry_until_done.blockSignals(False)
        self._queue_dialog.set_queue(getattr(self, "_download_queue", []),
                                     running=self._download_worker_running)
        self._queue_dialog.show()
        self._queue_dialog.raise_()
        self._queue_dialog.activateWindow()

    def _on_auto_retry_toggled(self, on):
        """取消「一直重试直到全部成功」勾选时，停止后续自动重跑。"""
        if not on and getattr(self, "_auto_retry_failed", False):
            self._auto_retry_failed = False
            self.log("已取消「一直重试直到全部成功」：本轮结束后不再自动重跑")

    def _auto_retry_next_batch(self):
        """自动重跑链：上一轮结束后若仍有失败项，用新的任务ID继续重跑。"""
        if not getattr(self, "_auto_retry_failed", False) or self._download_worker_running:
            return
        if not any(q.get("state") == "失败" for q in getattr(self, "_download_queue", [])):
            self._auto_retry_failed = False
            return
        self.retry_failed_downloads(auto_repeat=True)

    def retry_failed_downloads(self, auto_repeat=False):
        """把最后一次队列中失败的条目组成新的下载队列执行，并同步刷新队列窗口。

        auto_repeat=True 时启用「一直重试直到全部成功」：每轮结束后自动重跑剩余失败项。
        """
        if self._download_worker_running:
            self.notify("当前下载队列正在运行，请等待结束后再重跑失败任务", "warn")
            return
        failed = [q for q in getattr(self, "_download_queue", [])
                  if q.get("state") == "失败"]
        if not failed:
            self._auto_retry_failed = False
            self.notify("当前队列没有失败任务", "warn")
            return
        self._auto_retry_failed = bool(auto_repeat)
        # 自动重跑链中本轮成功了部分条目，未成功的条目会继续以新任务ID重试
        videos = []
        for q in failed:
            v = dict(q.get("video") or {})
            v["id"] = v.get("id") or q.get("id", "")
            v["title"] = v.get("title") or q.get("title") or v["id"] or "视频"
            v["url"] = v.get("url") or q.get("url", "")
            v["channel"] = v.get("channel") or q.get("channel", "")
            videos.append(v)
        st = dict(getattr(self, "_download_queue_settings", {}) or {})
        save_dir = st.get("save_dir") or self.ed_save_dir.text().strip() or os.path.join(app_dir(), "downloads")
        proxy = st.get("proxy", self.current_proxy())
        cookies_file = st.get("cookies_file", self.current_cookie_file())
        browser = st.get("cookies_from_browser", self.current_browser())
        quality = st.get("quality") or self._quality_key or "best"
        subtitle_mode = st.get("subtitle_mode") or self.cb_subtitle.currentData() or "none"
        max_attempts = int(st.get("max_attempts") or self.sp_retries.value())
        new_task_id = self._next_task_id()
        suffix = "（一直重试直到全部成功已开启）" if self._auto_retry_failed else ""
        self.begin_log_group("重新运行下载失败任务 #%d（%d 个）%s" % (new_task_id, len(videos), suffix))
        for v in videos:
            self.log("重新运行失败任务: 《%s》 %s" % (v["title"][:40], v["url"]))
        self.log("保存目录: %s | 清晰度: %s | 字幕: %s | 重试: %d 次 | 网络方式: %s" % (
            save_dir, QUALITY_LABELS.get(quality, quality), subtitle_mode, max_attempts,
            "直连" if not proxy else ("代理 " + proxy)))
        self.btn_download.setEnabled(False)
        self.prog_download.setValue(0)
        w = DownloadWorker(videos, save_dir, proxy, cookies_file, browser,
                           quality=quality, subtitle_mode=subtitle_mode,
                           max_attempts=max_attempts, task_id=new_task_id)
        self._bind_download_worker(w)
        w.start()

    def on_download_progress(self, pct, txt):
        self.prog_download.setValue(max(0, pct))
        self.lbl_download.setText(txt)

    def on_item_downloaded(self, res):
        self.downloaded_files.append(res)
        self._refresh_downloaded_combo()
        qdesc = res.get("format_desc") or ""
        val = "大小 %d 字节%s" % (res.get("size", 0), ("（画质 %s）" % qdesc) if qdesc else "")
        self.history.add("下载", "成功", res.get("video_id", ""), res.get("title", ""),
                         res.get("url", ""), res["path"], detail=val,
                         channel=res.get("channel", ""), task_id=res.get("task_id", ""))
        self.log("已记录下载: %s（画质: %s）" % (os.path.basename(res["path"]), qdesc or "默认"))
        self._refresh_history()   # 同步永久记录列表、本地列表、搜索结果状态列
        title = res.get("title") or res.get("video_id") or os.path.basename(res["path"])
        self.desktop_notify("下载成功", "《%s》\n已保存: %s" % (title, os.path.basename(res["path"])), "success")

    def on_item_download_failed(self, info):
        """单个视频下载失败：写入永久记录 + 桌面通知，不影响同批其余视频。"""
        title = info.get("title") or info.get("id") or "视频"
        err = info.get("error") or "未知错误"
        self._download_fail_count = getattr(self, "_download_fail_count", 0) + 1
        self.history.add("下载", "失败", info.get("id", ""), title, info.get("url", ""),
                         "", detail=err, channel=info.get("channel", ""),
                         task_id=info.get("task_id", ""))
        self.log("已记录下载失败: 《%s》 %s" % (title, err), "error")
        self._refresh_history()
        self.desktop_notify("下载失败", "《%s》\n%s" % (title, err[:300]), "error")

    def on_download_all_done(self, results):
        self.btn_download.setEnabled(True)
        self.prog_download.setValue(100)
        self._download_worker_running = False
        self._set_download_queue(self._download_queue)
        failed = getattr(self, "_download_fail_count", 0)
        total = getattr(self, "_download_batch_total", 0)
        st = getattr(self, "_tray_status", None)
        if st is not None:
            if not failed:
                st.mark_success("下载完成：成功 %d 个" % len(results))
            elif not results:
                st.mark_error("下载失败：%d 个" % failed)
            else:
                st.mark_partial("下载结束：成功 %d，失败 %d" % (len(results), failed))
        if failed:
            self.lbl_download.setText("结束：成功 %d，失败 %d" % (len(results), failed))
            self._refresh_history()
            self.notify("下载结束：成功 %d 个视频，失败 %d 个（失败原因见日志与桌面通知）"
                        % (len(results), failed), "warn" if not results else "info")
        else:
            self.lbl_download.setText("完成 %d 个视频" % len(results))
            self._refresh_history()
            self.notify("下载完成：成功 %d 个视频。可切换到「② 上传到 B站」标签页投稿。" % len(results))
        if total > 1:
            self.desktop_notify("下载批次结束",
                                "共 %d 个任务：成功 %d，失败 %d" % (total, len(results), failed),
                                "success" if not failed else "warn")
        if getattr(self, "_auto_retry_failed", False):
            if any(q.get("state") == "失败" for q in getattr(self, "_download_queue", [])):
                if self._queue_dialog is not None:
                    self._queue_dialog.btn_retry_failed.setEnabled(False)
                    self._queue_dialog.btn_retry_failed.setToolTip("即将自动重跑剩余失败任务…")
                self.log("「一直重试直到全部成功」已开启，1 秒后将用新任务ID重跑剩余失败项")
                QTimer.singleShot(1200, self._auto_retry_next_batch)
            else:
                self._auto_retry_failed = False
                self.log("自动重试结束：所有下载任务已成功")

    def _lookup_video_meta(self, path="", video_id=""):
        """从本地视频列表/永久记录里按路径或视频ID找回 url/title/id/channel/bvid。"""
        want_path = os.path.abspath(path) if path else ""
        target_id = str(video_id or "").strip()
        candidates = list(getattr(self, "_local_entries", []) or [])
        try:
            candidates += list(self.history.local_video_list())
        except Exception:
            pass
        for e in candidates:
            if want_path and e.get("local_path") and os.path.abspath(e["local_path"]) == want_path:
                return e
        for e in candidates:
            if target_id and str(e.get("video_id") or "").strip() == target_id:
                return e
        return {}

    def _refresh_downloaded_combo(self):
        current = self.cb_downloaded.currentData()
        current_path = current.get("path", "") if isinstance(current, dict) else ""
        # 重建下拉项时屏蔽信号，避免 clear() 触发「未选择」把正在编辑的标题/简介/手选字幕清空
        self.cb_downloaded.blockSignals(True)
        try:
            self.cb_downloaded.clear()
            self.cb_downloaded.addItem("请选择已下载的视频...", None)
            # 从磁盘扫描下载目录中的视频文件（含程序重启后的历史文件）
            save_dir = self.ed_save_dir.text().strip() or os.path.join(app_dir(), "downloads")
            seen = set()
            all_files = []
            for f in self.downloaded_files:
                all_files.append(f)
                seen.add(os.path.abspath(f["path"]))
            if os.path.isdir(save_dir):
                for name in os.listdir(save_dir):
                    if name.lower().endswith((".mp4", ".mkv", ".flv", ".webm", ".mov")):
                        full = os.path.join(save_dir, name)
                        if os.path.abspath(full) not in seen:
                            all_files.append({"path": full, "title": os.path.splitext(name)[0],
                                              "id": "", "url": "", "size": os.path.getsize(full)})
            for f in all_files:
                # 补齐 YouTube 地址/视频ID/频道（磁盘扫描条目或旧下载记录可能缺 URL）
                meta = self._lookup_video_meta(f.get("path", ""), f.get("id", ""))
                if meta:
                    for src_key, dst_key in (("url", "url"), ("video_id", "id"), ("channel", "channel")):
                        cur_val = f.get(dst_key)
                        if not (str(cur_val).strip() if cur_val is not None else ""):
                            if meta.get(src_key):
                                f[dst_key] = meta.get(src_key)
                    if not (f.get("title") or "").strip() and meta.get("title"):
                        f["title"] = meta["title"]
                self.cb_downloaded.addItem("%s  [%s]" % (f["title"], os.path.basename(f["path"])), f)
            if current_path:
                want = os.path.abspath(current_path)
                for i in range(1, self.cb_downloaded.count()):
                    d = self.cb_downloaded.itemData(i)
                    if isinstance(d, dict) and os.path.abspath(d.get("path", "")) == want:
                        self.cb_downloaded.setCurrentIndex(i)
                        break
        finally:
            self.cb_downloaded.blockSignals(False)
        self._update_subtitle_hint()

    def _update_subtitle_hint(self, *args):
        """上传页字幕设置提示：未勾选 / 手选文件 / 自动同名 SRT，并显示会挂到哪个B站语言轨道。"""
        if not hasattr(self, "ed_subtitle_file"):
            return
        manual = self.ed_subtitle_file.text().strip()
        if not self.chk_subtitle.isChecked():
            extra = "（已手选: %s）" % os.path.basename(manual) if manual else ""
            self.lbl_subtitle.setText("未勾选「同时上传字幕」→ 不会上传字幕" + extra)
            return
        if manual:
            if not os.path.isfile(manual):
                self.lbl_subtitle.setText("手选字幕: %s（文件不存在！请重新选择或清除）" % os.path.basename(manual))
                return
            if not manual.lower().endswith(".srt"):
                self.lbl_subtitle.setText("手选字幕: %s（注意：B站只支持 .srt，上传会失败）" % os.path.basename(manual))
                return
            lan = detect_subtitle_lan(manual)
            self.lbl_subtitle.setText("手选字幕: %s → 语言「%s」" % (
                os.path.basename(manual), SUBTITLE_LAN_DOCS.get(lan, lan)))
            return
        data = self.cb_downloaded.currentData()
        if not isinstance(data, dict) or not data.get("path"):
            self.lbl_subtitle.setText("未手选字幕文件；选择视频后会自动找视频旁同名 .srt")
            return
        srt = find_srt_for_video(data.get("path", ""))
        if not srt:
            self.lbl_subtitle.setText("同目录未找到同名 .srt，且未手选字幕文件 → 不会上传字幕（可点「选择字幕...」手选）")
            return
        lan = detect_subtitle_lan(srt)
        self.lbl_subtitle.setText("自动找到同名字幕: %s → 语言「%s」" % (
            os.path.basename(srt), SUBTITLE_LAN_DOCS.get(lan, lan)))

    def pick_subtitle_file(self):
        data = self.cb_downloaded.currentData()
        start_dir = app_dir()
        if isinstance(data, dict) and data.get("path"):
            start_dir = os.path.dirname(data["path"])
        path, _ = QFileDialog.getOpenFileName(self, "选择要上传的字幕文件（SRT）", start_dir,
                                              "SRT 字幕 (*.srt);;所有文件 (*.*)")
        if not path:
            return
        if not path.lower().endswith(".srt"):
            self.notify("B站字幕仅支持 .srt 文件，请选择 .srt 字幕", "warn")
            return
        self.ed_subtitle_file.setText(path)
        self.notify("已选择字幕文件: %s" % os.path.basename(path))

    def clear_subtitle_file(self):
        self.ed_subtitle_file.clear()
        self._update_subtitle_hint()
        self.notify("已清除手选字幕文件，恢复自动使用视频旁同名 .srt")

    def _reset_upload_form(self):
        """未选择已下载视频时，把投稿设置全部复原为初始状态（不留上一个视频的内容）。"""
        self.ed_title.clear()
        self.ed_desc.clear()
        self.ed_tags.clear()
        self.ed_source.clear()
        self.ed_cover.clear()
        self.chk_schedule.setChecked(False)
        self.dt_schedule.setDateTime(QDateTime.currentDateTime().addSecs(3 * 3600))
        self.chk_copyright.setChecked(False)
        try:
            tid = int(self.cfg.get("tid", 171))
        except Exception:
            tid = 171
        tidx = self.cb_tid.findData(tid)
        if tidx >= 0:
            self.cb_tid.setCurrentIndex(tidx)
        if hasattr(self, "ed_subtitle_file") and self.ed_subtitle_file.text():
            self.ed_subtitle_file.blockSignals(True)
            self.ed_subtitle_file.clear()
            self.ed_subtitle_file.blockSignals(False)
        self._subtitle_video_path = ""
        self._update_subtitle_hint()

    def on_downloaded_selected(self, idx):
        data = self.cb_downloaded.itemData(idx)
        # 切换到另一个视频（或切回「请选择已下载的视频...」）时清空手选字幕，避免误用上一个视频的字幕
        path = data.get("path", "") if isinstance(data, dict) else ""
        if path != getattr(self, "_subtitle_video_path", ""):
            self._subtitle_video_path = path
            if hasattr(self, "ed_subtitle_file") and self.ed_subtitle_file.text().strip():
                self.ed_subtitle_file.blockSignals(True)
                self.ed_subtitle_file.clear()
                self.ed_subtitle_file.blockSignals(False)
        if not isinstance(data, dict):
            # 未选择视频：标题、简介、标签、转载来源、封面、字幕、定时/原创/分区全部复原为初始状态
            self._reset_upload_form()
            return
        title = data.get("title", "")
        if not title:
            meta = self._lookup_video_meta(path, data.get("id", ""))
            title = meta.get("title", "") or ""
        self.ed_title.setText(title[:80])
        # 简介 & 转载来源都自动填入所选视频的 YouTube 地址（可手动修改）
        url = (data.get("url") or "").strip()
        if not url:
            meta = self._lookup_video_meta(path, data.get("id", ""))
            url = (meta.get("url") or "").strip()
            if url:
                data["url"] = url
            if not data.get("id") and meta.get("video_id"):
                data["id"] = meta.get("video_id")
        self.ed_desc.setPlainText(url)
        self.ed_tags.setText("d2r,speedrun,暗黑破坏神2")
        if url:
            self.ed_source.setText(url)
        else:
            self.ed_source.clear()
        self._update_subtitle_hint()

    # ==================== 本地视频列表（上传页下方） ====================
    def refresh_local_videos(self):
        """根据永久记录 + 下载目录，刷新本地视频列表（保留搜索栏当前关键字）。"""
        entries = list(self.history.local_video_list())
        known = set()
        for e in entries:
            if e.get("local_path"):
                known.add(os.path.abspath(e["local_path"]))
        # 补上下载目录里存在但永久记录没有的视频文件
        save_dir = self.ed_save_dir.text().strip() or os.path.join(app_dir(), "downloads")
        if os.path.isdir(save_dir):
            for name in os.listdir(save_dir):
                if not name.lower().endswith((".mp4", ".mkv", ".flv", ".webm", ".mov")):
                    continue
                full = os.path.abspath(os.path.join(save_dir, name))
                if full in known:
                    continue
                known.add(full)
                entries.append({
                    "title": os.path.splitext(name)[0], "channel": "（本地文件，无下载记录）",
                    "url": "", "video_id": "", "local_path": full, "downloaded": True,
                    "uploaded": False, "bvid": "", "publish_time": 0,
                    "publish_source": "", "local_exists": True,
                })
        self._local_entries = entries
        self._render_local_table()

    def _match_local_entry(self, e, tokens):
        fields = [
            e.get("title"), e.get("channel"), e.get("video_id"), e.get("bvid"),
            e.get("url"),
            "已上传" if e.get("uploaded") else "未上传",
            "存在" if e.get("local_exists") else "已本地删除",
            "有字幕" if e.get("subtitle_exists") else "无字幕",
            HistoryStore.format_scheduled_time(e.get("publish_time") or 0),
        ]
        hay = " ".join(str(x or "") for x in fields).lower()
        return all(t in hay for t in tokens)

    def _render_local_table(self, *args):
        """按搜索栏过滤并渲染本地视频列表。"""
        q = self.ed_local_search.text().strip().lower() if hasattr(self, "ed_local_search") else ""
        tokens = q.split()
        all_entries = getattr(self, "_local_entries", [])
        # 过滤前先为全部条目刷新字幕文件状态（搜索「有字幕/无字幕」及隐藏行状态才准确）
        for e in all_entries:
            srt = find_srt_for_video((e.get("local_path") or "").strip())
            e["subtitle_path"] = srt
            e["subtitle_exists"] = bool(srt)
        entries = [e for e in all_entries
                   if not tokens or self._match_local_entry(e, tokens)]
        self._local_visible = entries
        self._local_publish_state = {}
        self.tbl_local.setRowCount(0)
        self.tbl_local.setRowCount(len(entries))
        for i, e in enumerate(entries):
            title = e.get("title", "") or "（无标题）"
            vid = e.get("video_id", "") or ""
            title_tip = "标题：\n%s" % title + ("\n视频ID：%s" % vid if vid else "")
            self.tbl_local.setItem(i, 0, make_cell(title, title_tip))
            ch = e.get("channel", "") or "—"
            if e.get("channel"):
                ch_tip = "YouTube 频道：%s" % ch
            else:
                ch_tip = "无频道信息（该条目是直接从本地下载目录扫描到的文件，没有下载记录）"
            self.tbl_local.setItem(i, 1, make_cell(ch, ch_tip))
            # 上传状态
            uploaded = bool(e.get("uploaded"))
            bvid = (e.get("bvid", "") or "").strip()
            up_txt = "已上传" if uploaded else "未上传"
            if uploaded:
                up_tip = "已上传到 B站" + ("\nBV号：%s" % bvid if bvid else "\n（记录里没有 BV号）")
            else:
                up_tip = "尚未上传到 B站"
            self.tbl_local.setItem(i, 2, make_cell(up_txt, up_tip, QColor("#C0392B") if uploaded else QColor("#888888")))
            # 本地文件
            exists = bool(e.get("local_exists"))
            path = (e.get("local_path", "") or "").strip()
            ex_txt = "存在" if exists else "已本地删除"
            if exists:
                ex_tip = "本地文件存在：\n%s" % path
            else:
                ex_tip = ("本地文件已被删除或移动\n原路径：\n%s\n右键可选「重新下载（本地文件已删除）」" % path) if path \
                    else "本地文件不存在，且没有记录路径"
            self.tbl_local.setItem(i, 3, make_cell(ex_txt, ex_tip, QColor("#1E8449") if exists else QColor("#C0392B")))
            # 字幕文件（视频同目录同名 .srt 是否存在）
            srt = find_srt_for_video(path)
            e["subtitle_path"] = srt
            e["subtitle_exists"] = bool(srt)
            if srt:
                sub_tip = "存在同名字幕文件：\n%s\n\n投稿时可自动作为「字幕轨道」上传；也可在右键菜单补传字幕。" % srt
                self.tbl_local.setItem(i, 4, make_cell("有", sub_tip, QColor("#1E8449")))
            else:
                sub_tip = ("同目录未找到同名 .srt 字幕文件。\n可在「② 上传到 B站」投稿设置里点「选择字幕...」手选其他 SRT；\n"
                           "或下载时把「字幕」设为中英双语/中文/英文后重新下载同名视频。")
                self.tbl_local.setItem(i, 4, make_cell("无", sub_tip, QColor("#888888")))
            # BV号
            self.tbl_local.setItem(i, 5, make_cell(bvid or "—",
                ("B站稿件 BV号：%s" % bvid) if bvid else "尚未上传到 B站，还没有 BV号"))
            # 发布时间（定时=计划时间，实时=投稿/B站实际发布时间；未到红字、已到绿字）
            pub_ts = int(e.get("publish_time") or 0)
            self._local_publish_state[i] = None if not pub_ts else (pub_ts <= time.time())
            self.tbl_local.setItem(i, 6, self._publish_time_cell(
                pub_ts, bvid=bvid, uploaded=uploaded,
                source=e.get("publish_source", "")))
            # YouTube地址
            url = (e.get("url", "") or "").strip()
            self.tbl_local.setItem(i, 7, make_cell(url or "—",
                ("原始 YouTube 地址（双击行可填入投稿表单）：\n%s" % url) if url else "无记录（这个条目没有关联的 YouTube 地址）"))
            # 本地路径
            self.tbl_local.setItem(i, 8, make_cell(path or "—",
                ("本地路径：\n%s" % path) if path else "无本地路径"))

    def _local_entry_at_row(self, row):
        entries = getattr(self, "_local_visible", [])
        if 0 <= row < len(entries):
            return entries[row]
        return None

    def fill_upload_form_from_local(self, e):
        """把本地视频列表条目填入上方投稿设置：已下载视频下拉选中该项，标题/简介（YouTube 地址）自动填上。"""
        if not e:
            return
        if not e.get("local_exists"):
            self.notify("该视频本地文件已删除，无法投稿；请先右键「重新下载」: %s" % (
                (e.get("title") or "")[:30]), "warn")
            return
        path = (e.get("local_path") or "").strip()
        if not path or not os.path.isfile(path):
            self.notify("该视频本地文件不存在，无法填入投稿设置: %s" % ((e.get("title") or "")[:30]), "warn")
            return
        url = (e.get("url") or "").strip()
        if not url:
            meta = self._lookup_video_meta(path, e.get("video_id", ""))
            url = (meta.get("url") or "").strip()
        data = {"path": path, "title": e.get("title", ""),
                "id": e.get("video_id", ""), "url": url,
                "channel": e.get("channel", ""), "size": 0}
        idx = -1
        for i in range(self.cb_downloaded.count()):
            d = self.cb_downloaded.itemData(i)
            if isinstance(d, dict) and os.path.abspath(d.get("path", "")) == os.path.abspath(path):
                idx = i
                break
        if idx < 0:
            self.cb_downloaded.addItem("%s  [%s]" % (data["title"] or data["path"],
                                                     os.path.basename(data["path"])), data)
            idx = self.cb_downloaded.count() - 1
        if self.cb_downloaded.currentIndex() == idx:
            # 已经是当前项时不会触发 currentIndexChanged，手动填充一次
            self.on_downloaded_selected(idx)
        else:
            self.cb_downloaded.setCurrentIndex(idx)
        self.notify("已把该视频填入投稿设置: %s（已下载视频 / 标题 / 简介 / 转载来源已自动填入）"
                    % ((e.get("title") or "")[:30]))

    def on_local_video_use(self, item):
        """双击本地列表行：填入上方投稿表单。"""
        self.fill_upload_form_from_local(self._local_entry_at_row(item.row()))

    def delete_local_entry_record(self, e):
        """删除单条「本地已删除」视频记录（移除其下载成功记录，上传/字幕记录保留）。"""
        if not e:
            return
        if e.get("local_exists"):
            self.notify("该视频本地文件仍存在，不能这样删除记录（仅「本地已删除」条目可删）", "warn")
            return
        n = self.history.delete_download_records_for_entries([e])
        self.log("删除本地已删除条目: 《%s》 移除 %d 条下载记录" % (e.get("title", ""), n))
        self._refresh_history()
        self.notify("已删除条目「%s」（移除 %d 条下载记录）" % ((e.get("title") or "")[:30], n))

    def clear_deleted_local_entries(self):
        """清除全部「本地已删除」视频对应的下载记录。"""
        deleted = [e for e in getattr(self, "_local_entries", []) if not e.get("local_exists")]
        if not deleted:
            self.notify("没有「本地已删除」的视频记录可清除")
            return
        n = self.history.delete_download_records_for_entries(deleted)
        self.log("清除全部本地已删除记录: %d 个条目，移除 %d 条下载记录" % (len(deleted), n))
        self._refresh_history()
        self.notify("已清除 %d 个本地已删除条目（移除 %d 条下载记录；上传记录保留）" % (len(deleted), n), "success")

    def show_local_context_menu(self, pos):
        item = self.tbl_local.itemAt(pos)
        if not item:
            return
        e = self._local_entry_at_row(item.row())
        if not e:
            return
        menu = QMenu(self)
        act_fill = menu.addAction("填入投稿设置（已下载视频 / 标题 / 简介 / 转载来源）")
        if not e.get("local_exists"):
            act_fill.setEnabled(False)
            act_fill.setToolTip("本地文件已删除，无法填入投稿设置；请先「重新下载」")
        menu.addSeparator()
        act_url = menu.addAction("复制 YouTube 地址")
        act_title = menu.addAction("复制标题")
        act_channel = menu.addAction("复制频道名")
        act_open = menu.addAction("在浏览器打开 YouTube 地址")
        path = (e.get("local_path") or "").strip()
        act_copy_path = act_open_dir = None
        if path:
            act_copy_path = menu.addAction("复制本地路径")
            if os.path.isfile(path) or os.path.isdir(os.path.dirname(path)):
                act_open_dir = menu.addAction("打开所在文件夹")
        bvid = (e.get("bvid") or "").strip()
        bi_url = self._bili_video_url(bvid)
        act_bi_open = act_bi_copy = None
        if bi_url:
            act_bi_open = menu.addAction("在浏览器打开Bilibili地址")
            act_bi_copy = menu.addAction("复制Bilibili地址")
        menu.addSeparator()
        act_redl = None
        if not e.get("local_exists"):
            act_redl = menu.addAction("重新下载（本地文件已删除，跳到「① 搜索与下载」）")
            if not (e.get("url") or "").strip():
                act_redl.setEnabled(False)
                act_redl.setToolTip("该条目没有 YouTube 地址，无法重新下载")
        act_sub = menu.addAction("上传字幕到该视频（补传，视频旁同名 SRT）")
        act_sub_pick = menu.addAction("选择字幕文件上传到该视频（补传）...")
        act_del = None
        if not e.get("local_exists"):
            menu.addSeparator()
            act_del = menu.addAction("删除该条目（移除本地已删除记录）")
        chosen = menu.exec(self.tbl_local.viewport().mapToGlobal(pos))
        if chosen is None:
            return
        if chosen == act_fill:
            self.fill_upload_form_from_local(e)
        elif chosen == act_url:
            self._copy_text(e.get("url", ""), "已复制 YouTube 地址")
        elif chosen == act_title:
            self._copy_text(e.get("title", ""), "已复制标题")
        elif chosen == act_channel:
            self._copy_text(e.get("channel", ""), "已复制频道名")
        elif chosen == act_open:
            self._open_url_in_browser(e.get("url", ""), "YouTube 地址")
        elif act_copy_path is not None and chosen == act_copy_path:
            self._copy_text(path, "已复制本地路径")
        elif act_open_dir is not None and chosen == act_open_dir:
            self._open_local_folder(path)
        elif act_bi_open is not None and chosen == act_bi_open:
            self._open_url_in_browser(bi_url, "Bilibili 地址")
        elif act_bi_copy is not None and chosen == act_bi_copy:
            self._copy_text(bi_url, "已复制Bilibili地址: %s" % bi_url)
        elif act_redl is not None and chosen == act_redl:
            self.redownload_local_entry(e)
        elif chosen == act_sub:
            self.reupload_subtitle_for_entry(e)
        elif chosen == act_sub_pick:
            start_dir = app_dir()
            path = (e.get("local_path") or "").strip()
            if path:
                start_dir = os.path.dirname(path)
            srt, _ = QFileDialog.getOpenFileName(self, "选择要补传的字幕文件（SRT）", start_dir,
                                                 "SRT 字幕 (*.srt);;所有文件 (*.*)")
            if srt:
                if not srt.lower().endswith(".srt"):
                    self.notify("B站字幕仅支持 .srt 文件，请选择 .srt 字幕", "warn")
                else:
                    self.reupload_subtitle_for_entry(e, srt_path=srt)
        elif act_del is not None and chosen == act_del:
            self.delete_local_entry_record(e)

    def redownload_local_entry(self, e):
        """本地视频列表右键：把已删除的视频重新下载。

        与「① 搜索与下载」的关联方式：直接复用同一套下载设置（保存目录、默认清晰度、字幕设置、
        网络代理/Cookie）和同一个下载进度区/日志组/DownloadWorker，切到①页显示进度；
        不要求视频出现在当前搜索结果里，下载完成后按相同 video_id 自动更新本列表与状态标记。
        """
        url = (e.get("url") or "").strip()
        if not url:
            self.notify("该条目没有 YouTube 地址，无法重新下载", "warn")
            return
        if not self.btn_download.isEnabled():
            self.notify("当前已有下载任务在进行，请等它结束后再重新下载", "warn")
            return
        self.begin_log_group("重新下载（本地文件已删除）")
        if hasattr(self, "tabs"):
            self.tabs.setCurrentIndex(0)        # 切到「① 搜索与下载」，让下载进度条可见
        save_dir = self.ed_save_dir.text().strip() or os.path.join(app_dir(), "downloads")
        title = e.get("title") or e.get("video_id") or "视频"
        v = {"id": e.get("video_id", ""), "title": title, "url": url,
             "channel": e.get("channel", ""), "duration": "", "duration_sec": 0,
             "view_count": 0, "upload_date": "—", "description": ""}
        prefix = self.ed_filename.text().strip()
        if prefix:
            v["title"] = "%s_%s" % (prefix, title)
        proxy = self.current_proxy()
        browser = self.current_browser()
        subtitle_mode = self.cb_subtitle.currentData() or "none"
        self.btn_download.setEnabled(False)
        self.prog_download.setValue(0)
        self.log("重新下载: 《%s》 %s" % (title, url))
        self.log("保存目录: %s | 默认清晰度: %s | 字幕: %s | 网络方式: %s" % (
            save_dir, self._quality_desc(), self.cb_subtitle.currentText(),
            "直连" if self.chk_no_proxy.isChecked() else ("代理 " + (proxy or "未填写"))))
        w = DownloadWorker([v], save_dir, proxy, self.current_cookie_file(), browser,
                           quality=self._quality_key or "best", subtitle_mode=subtitle_mode,
                           max_attempts=self.sp_retries.value(), task_id=self._next_task_id())
        self._bind_download_worker(w)
        self.notify("已切换到「① 搜索与下载」开始重新下载: %s" % title[:30])
        w.start()

    def reupload_subtitle_for_entry(self, e, srt_path=""):
        """右键本地视频列表：给已上传的稿件补传字幕（默认视频旁同名 SRT，也可手选 SRT）。"""
        self.begin_log_group("补传字幕到 B站")
        bvid = (e.get("bvid") or "").strip()
        if not bvid:
            self.notify("该视频还没有上传到 B站（没有 BV 号），无法补传字幕", "warn")
            return
        path = (e.get("local_path") or "").strip()
        if srt_path:
            srt = srt_path
            if not os.path.isfile(srt):
                self.notify("选择的字幕文件不存在: %s" % srt, "warn")
                return
            if not srt.lower().endswith(".srt"):
                self.notify("B站字幕仅支持 .srt 文件", "warn")
                return
        else:
            srt = find_srt_for_video(path)
        if not srt:
            self.notify("视频同目录下没有同名 .srt 字幕文件，无法补传: %s（可右键选择「选择字幕文件上传到该视频」）" % (
                os.path.basename(path) if path else "（无本地路径）"), "warn")
            return
        cookie = self.ed_cookie.text().strip()
        if not cookie:
            self.notify("请先在「B站账号」处粘贴 Cookie", "warn")
            return
        lan = detect_subtitle_lan(srt)
        self.log("补传字幕: %s → BV %s（语言 %s %s）" % (
            os.path.basename(srt), bvid, lan, SUBTITLE_LAN_DOCS.get(lan, lan)))
        proxy = self.current_proxy()
        w = SubtitleUploadWorker(bvid, srt, cookie, proxy, self.cb_line.currentText(), lan,
                                 task_id=self._next_task_id())
        w.log.connect(self.log)
        w.done.connect(lambda res, entry=e: self.on_subtitle_reupload_done(res, entry))
        w.failed.connect(self.on_subtitle_worker_failed)
        st = getattr(self, "_tray_status", None)
        if st is not None:
            st.set_upload(e.get("title") or bvid or "字幕", None, stage="上传字幕")
        self.workers.append(w)
        w.start()

    def on_subtitle_reupload_done(self, res, e):
        ok = bool(res.get("ok"))
        msg = res.get("msg", "")
        bvid = res.get("bvid") or e.get("bvid", "")
        title = e.get("title") or bvid or "字幕"
        st = getattr(self, "_tray_status", None)
        if res.get("pending"):
            if st is not None:
                st.clear_upload()
            # 稿件还在审核中/等待定时发布：加入待补传队列，结束后自动重试
            srt = res.get("path") or ""
            existing = self._find_pending_task(bvid, srt)
            hid = None
            if existing and existing.get("history_id"):
                hid = existing["history_id"]
                self.history.update_record(
                    hid, status="等待", detail=msg,
                    ts=datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
            else:
                hid = self.history.add("上传字幕/B站", "等待", e.get("video_id", ""), e.get("title", ""),
                                       e.get("url", ""), e.get("local_path", ""), bvid=bvid,
                                       detail=msg, channel=e.get("channel", ""),
                                       task_id=res.get("task_id", ""))
            self._enqueue_pending_subtitle(
                bvid, srt, res.get("lan", ""), title=e.get("title", ""),
                video_id=e.get("video_id", ""), url=e.get("url", ""),
                local_path=e.get("local_path", ""), channel=e.get("channel", ""),
                lan_doc=res.get("lan_doc", ""), reason=res.get("state_desc", "") or msg,
                history_id=hid, task_id=res.get("task_id", ""))
            self._refresh_history()
            self.log("补传字幕待稿件审核通过后自动上传: " + msg)
            self.notify("字幕暂不能上传（%s），已加入自动补传队列，审核通过后会自动上传" % msg, "warn")
            return
        self.history.add("上传字幕/B站", "成功" if ok else "失败", e.get("video_id", ""),
                         e.get("title", ""), e.get("url", ""), e.get("local_path", ""),
                         bvid=bvid, detail=msg, channel=e.get("channel", ""),
                         task_id=res.get("task_id", ""))
        self._refresh_history()
        self.log(("补传字幕成功: " if ok else "补传字幕失败: ") + msg)
        self.notify(("补传字幕成功: " if ok else "补传字幕失败: ") + msg, "success" if ok else "error")
        if st is not None:
            if ok:
                st.mark_success("字幕上传成功：《%s》" % title, detail=bvid)
            else:
                st.mark_error("字幕上传失败：《%s》" % title, detail=msg)

    def on_subtitle_worker_failed(self, msg):
        self.log("补传字幕异常: " + msg)
        self.notify("补传字幕失败: " + msg, "error")
        st = getattr(self, "_tray_status", None)
        if st is not None:
            st.mark_error("字幕上传失败", detail=msg)

    # ==================== 待稿件审核通过后自动补传字幕 ====================
    def _pending_file(self):
        return os.path.join(data_dir(), "pending_subtitles.json")

    def _save_pending_tasks(self):
        try:
            with open(self._pending_file(), "w", encoding="utf-8") as f:
                json.dump(self._pending_tasks, f, ensure_ascii=False, indent=2)
        except Exception as e:
            self.log("保存待补传字幕队列失败: %s" % e, "warn")

    def _init_pending_subtitles(self):
        tasks = []
        dropped = 0
        try:
            if os.path.isfile(self._pending_file()):
                with open(self._pending_file(), "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, list):
                    for t in data:
                        if (isinstance(t, dict) and (t.get("bvid") or "").strip()
                                and (t.get("subtitle_path") or "").strip()
                                and os.path.isfile(t.get("subtitle_path", ""))):
                            tasks.append(t)
                        else:
                            dropped += 1
        except Exception as e:
            self.log("读取待补传字幕队列失败: %s" % e, "warn")
        # 旧队列任务没有记录 history_id：按 bvid 找到对应的「等待」字幕记录并绑定，
        # 这样完成/失败时可以原地更新那一条记录，不再残留一条永远「等待」的记录。
        backfilled = False
        try:
            hist_rows = self.history.query_with_id(limit=100000)
        except Exception:
            hist_rows = []
        for t in tasks:
            if t.get("history_id"):
                continue
            bvid = (t.get("bvid") or "").strip()
            for r in hist_rows:
                action = r[2] or ""
                if "字幕" in action and "上传" in action and (r[8] or "") == bvid and (r[3] or "") == "等待":
                    t["history_id"] = r[0]
                    backfilled = True
                    break
        self._pending_tasks = tasks
        if dropped or backfilled:
            self._save_pending_tasks()
        if dropped:
            self.log("待补传字幕队列中有 %d 个任务因字幕文件已不存在被丢弃" % dropped, "warn")
        if tasks:
            self.log("发现 %d 个待补传字幕任务（稿件审核通过后会自动上传字幕）" % len(tasks))
        timer = QTimer(self)
        timer.setInterval(15000)
        timer.timeout.connect(self._poll_pending_subtitles)
        timer.start()
        self._pending_timer = timer
        if tasks:
            QTimer.singleShot(2500, self._poll_pending_subtitles)

    def _find_pending_task(self, bvid, srt=""):
        want = os.path.abspath(srt) if srt else ""
        for t in self._pending_tasks:
            if (t.get("bvid") or "") != (bvid or ""):
                continue
            if not want or os.path.abspath(t.get("subtitle_path", "")) == want:
                return t
        return None

    def _remove_pending_task(self, task):
        want_b = task.get("bvid", "")
        want_p = os.path.abspath(task.get("subtitle_path", ""))
        self._pending_tasks = [t for t in self._pending_tasks
                               if not ((t.get("bvid") or "") == want_b and
                                       os.path.abspath(t.get("subtitle_path", "")) == want_p)]

    def _enqueue_pending_subtitle(self, bvid, subtitle_path, lan="", title="", video_id="",
                                  url="", local_path="", channel="", lan_doc="", reason="",
                                  history_id=None, task_id=""):
        """字幕因稿件未过审不能立即上传时，加入待补传队列（持久化到 data/pending_subtitles.json）。"""
        bvid = (bvid or "").strip()
        srt = (subtitle_path or "").strip()
        if not bvid or not srt:
            return None
        existing = self._find_pending_task(bvid, srt)
        now = time.time()
        if existing:
            existing["next_check"] = now + 20
            if history_id:
                existing["history_id"] = history_id
            self._save_pending_tasks()
            return existing
        lan = (lan or "").strip() or detect_subtitle_lan(srt)
        task = {
            "bvid": bvid, "subtitle_path": srt, "lan": lan,
            "lan_doc": lan_doc or SUBTITLE_LAN_DOCS.get(lan, lan),
            "title": title or "", "video_id": video_id or "", "url": url or "",
            "local_path": local_path or "", "channel": channel or "",
            "created_ts": now, "next_check": now + 20, "attempts": 0,
            "last_state": reason or "", "history_id": history_id,
            "task_id": str(task_id or ""),
        }
        self._pending_tasks.append(task)
        self._save_pending_tasks()
        self.log("字幕已加入自动补传队列: BV %s ← %s（%s）；稿件审核通过后将自动上传字幕"
                 % (bvid, os.path.basename(srt), task["lan_doc"]))
        return task

    def _resolve_pending_history(self, task, status, detail, dtime=0):
        """待补传任务结束（成功/完成/失败）时：优先原地更新原「等待」记录，找不到才新增。

        dtime 为查询稿件状态拿到的 B站实际定时时间戳，写入 meta 供永久记录定时列使用。
        """
        hid = task.get("history_id")
        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        meta = {"dtime_effective": int(dtime)} if dtime else None
        if hid:
            try:
                if self.history.update_record(hid, status=status, detail=detail, ts=ts, meta=meta):
                    return True
            except Exception as e:
                self.log("更新待补传字幕记录失败（改为新增记录）: %s" % e, "warn")
        title = task.get("title") or task.get("video_id") or task.get("bvid") or "视频"
        self.history.add("上传字幕/B站", status, task.get("video_id", ""), title,
                         task.get("url", ""), task.get("local_path", ""),
                         bvid=task.get("bvid", ""), detail=detail,
                         channel=task.get("channel", ""),
                         meta=meta or "", task_id=task.get("task_id", ""))
        return False

    def _update_pending_wait_detail(self, task, detail):
        """稿件还在等待时，更新原「等待」记录的详情（例如审核中 → 通过审核，等待发布）。"""
        hid = task.get("history_id")
        if hid:
            try:
                self.history.update_record(hid, detail=detail)
                return
            except Exception:
                pass
        self._resolve_pending_history(task, "等待", detail)

    def _poll_pending_subtitles(self):
        if self._pending_polling or not getattr(self, "_pending_tasks", None):
            return
        cookie = self.ed_cookie.text().strip()
        if not cookie:
            return
        now = time.time()
        due = [dict(t) for t in self._pending_tasks
               if now >= float(t.get("next_check") or 0)]
        if not due:
            return
        self._pending_polling = True
        w = PendingSubtitleBatchWorker(due, cookie, self.cb_line.currentText())
        w.log.connect(self.log)
        w.done.connect(self.on_pending_subtitles_checked)
        w.failed.connect(self.on_pending_worker_failed)
        self.workers.append(w)
        w.start()

    def _pending_terminal_fail(self, task, msg):
        title = task.get("title") or task.get("video_id") or task.get("bvid") or "视频"
        bvid = task.get("bvid", "")
        self._resolve_pending_history(task, "失败", msg)
        self.log("字幕自动补传失败: 《%s》 BV %s %s" % (title[:30], bvid, msg), "error")
        self.notify("字幕自动补传失败: 《%s》 BV %s %s" % (title[:24], bvid, msg), "error")
        self.desktop_notify("字幕上传失败", "《%s》\nBV号: %s\n%s" % (title, bvid, str(msg)[:200]), "error")

    def on_pending_subtitles_checked(self, results):
        self._pending_polling = False
        now = time.time()
        changed = False
        need_refresh = False
        for res in results or []:
            task = res.get("task") or {}
            bvid = res.get("bvid") or task.get("bvid") or ""
            srt = task.get("subtitle_path") or res.get("path") or ""
            cur = self._find_pending_task(bvid, srt)
            if not cur:
                continue
            title = cur.get("title") or cur.get("video_id") or bvid or "视频"
            if res.get("ok"):
                self._remove_pending_task(cur)
                status = "完成" if res.get("scheduled") else "成功"
                detail = res.get("msg", "")
                self._resolve_pending_history(cur, status, detail,
                                              dtime=res.get("dtime") or 0)
                self.log("自动补传字幕%s: 《%s》 BV %s %s" % (
                    "完成（等待定时开放浏览）" if res.get("scheduled") else "成功",
                    title[:30], bvid, detail))
                if res.get("scheduled"):
                    self.notify("字幕已上传完成，等待定时开放浏览: 《%s》 BV %s" % (title[:24], bvid), "success")
                    self.desktop_notify("字幕已上传（等待开放）", "《%s》\nBV号: %s\n%s" % (
                        title, bvid, detail), "success")
                else:
                    self.notify("字幕已自动补传成功: 《%s》 BV %s" % (title[:24], bvid), "success")
                    self.desktop_notify("字幕上传成功", "《%s》\nBV号: %s\n%s" % (
                        title, bvid, detail), "success")
                changed = True
                need_refresh = True
                continue
            if res.get("pending"):
                cur["attempts"] = int(cur.get("attempts") or 0) + 1
                delays = [20, 30, 60, 120, 180, 300]
                wait = delays[min(cur["attempts"] - 1, len(delays) - 1)]
                cur["next_check"] = now + wait
                state_desc = res.get("state_desc") or ""
                scheduled = bool(res.get("scheduled"))
                dtime = float(res.get("dtime") or 0)
                if state_desc and state_desc != cur.get("last_state"):
                    cur["last_state"] = state_desc
                    wait_detail = res.get("msg") or ("稿件状态：%s" % state_desc)
                    self._update_pending_wait_detail(cur, wait_detail)
                    self.log("字幕待补传: 《%s》 BV %s 稿件状态: %s（%s）"
                             % (title[:30], bvid, state_desc,
                                "等待定时开放浏览" if scheduled else "审核通过后自动上传字幕"))
                    need_refresh = True
                changed = True
                # 定时发布稿件可能排在 15 天内的未来时间：等待期按定时时间放宽，不因 24h 被误判超时
                created = float(cur.get("created_ts") or now)
                if scheduled:
                    expire = max(24 * 3600, (dtime - created + 24 * 3600) if dtime else 15 * 24 * 3600)
                else:
                    expire = 24 * 3600
                if now - created > expire:
                    self._remove_pending_task(cur)
                    self._pending_terminal_fail(cur, "等待稿件审核/定时开放超过时限，字幕未自动上传: %s"
                                               % (res.get("msg") or state_desc))
                    need_refresh = True
                continue
            # 非等待类失败（通过审核后上传仍出错）：按次数重试，5 次后放弃并记录失败
            cur["attempts"] = int(cur.get("attempts") or 0) + 1
            if cur["attempts"] >= 5:
                self._remove_pending_task(cur)
                self._pending_terminal_fail(cur, res.get("msg") or "字幕上传失败")
                need_refresh = True
            else:
                waits = [20, 60, 120, 300]
                cur["next_check"] = now + waits[min(cur["attempts"] - 1, len(waits) - 1)]
                if cur.get("last_state") != res.get("msg"):
                    cur["last_state"] = res.get("msg")
                    self.log("字幕补传失败（将稍后自动重试）: 《%s》 BV %s %s"
                             % (title[:30], bvid, res.get("msg")))
            changed = True
        if changed:
            self._save_pending_tasks()
        if need_refresh:
            self._refresh_history()

    def on_pending_worker_failed(self, msg):
        self._pending_polling = False
        self.log("字幕自动补传检查异常（稍后重试）: " + str(msg), "warn")
        now = time.time()
        for t in self._pending_tasks:
            t["next_check"] = now + 60
        if self._pending_tasks:
            self._save_pending_tasks()

    # ==================== 标签页2 逻辑 ====================
    def toggle_cookie_visible(self, on):
        self.ed_cookie.setEchoMode(QLineEdit.Normal if on else QLineEdit.Password)
        self.btn_show_cookie.setText("隐藏" if on else "显示")

    def show_api_guide(self):
        import re as _re
        self.begin_log_group("B站 API / Cookie 获取指引")
        plain = _re.sub(r"<[^>]+>", "", COOKIE_GUIDE)
        plain = plain.replace("&nbsp;", " ").replace("&amp;", "&")
        self.append_log_block("\n===== API / Cookie 获取指引 =====\n" + plain + "\n=============================\n")
        self.notify("Cookie 获取指引已显示在下方日志窗口，B站官方 API 仅对企业开放，个人请用 Cookie 投稿。")

    def pick_cover(self):
        path, _ = QFileDialog.getOpenFileName(self, "选择封面图片", "", "图片 (*.jpg *.jpeg *.png *.webp)")
        if path:
            self.ed_cover.setText(path)

    def on_schedule_toggle(self, on):
        self.dt_schedule.setEnabled(on)

    def do_verify(self):
        self.begin_log_group("验证 B站登录")
        cookie = self.ed_cookie.text().strip()
        if not cookie:
            self.notify("请先粘贴 B站 Cookie", "warn")
            return
        proxy = self.current_proxy()
        self.btn_verify.setEnabled(False)
        self.lbl_login.setText("验证中...")
        w = VerifyWorker(cookie, proxy, self.cb_line.currentText())
        w.log.connect(self.log)
        w.done.connect(self.on_verify_done)
        w.failed.connect(self.on_worker_failed)
        self.workers.append(w)
        w.start()

    def on_verify_done(self, result):
        self.btn_verify.setEnabled(True)
        ok, uname, msg = result
        self.lbl_login.setText(msg)
        self.lbl_login.setStyleSheet("color: green;" if ok else "color: red;")
        if ok:
            self.log("B站登录验证成功: " + uname)

    def do_upload(self):
        self.begin_log_group("上传并发布到 B站")
        data = self.cb_downloaded.currentData()
        if not isinstance(data, dict):
            self.notify("请先选择一个已下载的视频", "warn")
            return
        cookie = self.ed_cookie.text().strip()
        if not cookie:
            self.notify("请先粘贴 B站 Cookie", "warn")
            return
        if not self.ed_title.text().strip():
            self.notify("请填写视频标题", "warn")
            return
        manual_sub = self.ed_subtitle_file.text().strip() if hasattr(self, "ed_subtitle_file") else ""
        if self.chk_subtitle.isChecked() and manual_sub:
            if not os.path.isfile(manual_sub):
                self.notify("手选的字幕文件不存在，请重新选择或点「清除」: %s" % manual_sub, "warn")
                return
            if not manual_sub.lower().endswith(".srt"):
                self.notify("B站字幕仅支持 .srt 文件，请重新选择字幕文件", "warn")
                return
        dtime = None
        if self.chk_schedule.isChecked():
            dt = self.dt_schedule.dateTime().toPython()
            dtime = int(dt.timestamp())

        meta = {
            "title": self.ed_title.text().strip(),
            "desc": self.ed_desc.toPlainText().strip(),
            "tags": self.ed_tags.text().strip(),
            "source": self.ed_source.text().strip(),
            "cover": self.ed_cover.text().strip(),
            "tid": self.cb_tid.currentData(),
            "copyright": 1 if self.chk_copyright.isChecked() else 2,
            "dtime": dtime,
            # 供「永久记录右键重新上传」恢复：是否同时传字幕、手选字幕路径
            "want_subtitle": bool(self.chk_subtitle.isChecked()),
            "subtitle_path": (manual_sub if self.chk_subtitle.isChecked() else ""),
        }
        proxy = self.current_proxy()
        self.btn_upload.setEnabled(False)
        self.prog_upload.setValue(0)
        self.prog_publish.setValue(0)
        self._upload_title = meta["title"]
        data["task_id"] = self._next_task_id()
        self._upload_ctx = dict(data)
        self._upload_meta = dict(meta)
        w = UploadWorker(data["path"], cookie, meta, proxy, self.cb_line.currentText(),
                         want_subtitle=self.chk_subtitle.isChecked(),
                         subtitle_path=manual_sub if self.chk_subtitle.isChecked() else "",
                         task_id=data["task_id"])
        w.log.connect(self.log)
        w.upload_progress.connect(self.on_upload_progress)
        w.publish_progress.connect(self.on_publish_progress)
        w.done.connect(lambda r: self.on_upload_done(r, data))
        w.failed.connect(self.on_upload_failed)
        self.workers.append(w)
        w.start()

    def on_upload_progress(self, pct, txt):
        self.prog_upload.setValue(max(0, pct))
        self.lbl_upload.setText(txt)
        st = getattr(self, "_tray_status", None)
        if st is not None:
            st.set_upload(self._upload_title or "视频", pct, stage="上传视频")

    def on_publish_progress(self, pct, txt):
        self.prog_publish.setValue(max(0, pct))
        self.lbl_publish.setText(txt)
        st = getattr(self, "_tray_status", None)
        if st is not None:
            st.set_upload(self._upload_title or "视频", None,
                          stage=str(txt or "投稿处理").replace("...", "").strip())

    def on_upload_done(self, result, data):
        self.btn_upload.setEnabled(True)
        bvid = ""
        try:
            bvid = (result.get("data") or {}).get("bvid", "")
        except Exception:
            pass
        title = (getattr(self, "_upload_title", "") or self.ed_title.text().strip() or "视频")
        st = getattr(self, "_tray_status", None)
        if st is not None:
            st.mark_success("上传成功：《%s》" % title,
                            detail=("BV号: %s" % bvid) if bvid else "")
        task_id = result.get("task_id") or data.get("task_id", "")
        up_meta = dict(getattr(self, "_upload_meta", {}) or {})
        if "_dtime_effective" in result:
            # B站实际生效的定时时间（超出 2小时~15天 会改成立即发布=0）
            up_meta["dtime_effective"] = int(result.get("_dtime_effective") or 0)
        sched_txt = HistoryStore.format_scheduled_time(up_meta.get("dtime_effective") or 0)
        detail = "投稿成功（定时发布时间 %s）" % sched_txt if sched_txt else "投稿成功"
        rec_id = self.history.add("上传/B站", "成功", data.get("id", ""), title,
                                  data.get("url", ""), data["path"], bvid=bvid, detail=detail,
                                  channel=data.get("channel", ""), meta=up_meta, task_id=task_id)
        # 实时发布：投稿接口不返回发布时间，后台查 B站 pubdate 校准「发布时间」列
        if bvid and not (up_meta.get("dtime_effective") or 0):
            self._start_publish_time_calibrate(rec_id, bvid)
        # 可选字幕步骤的结果（失败不影响视频投稿成功）
        sub = result.get("_subtitle") or {}
        sub_note = ""
        if sub:
            if sub.get("skipped"):
                self.log("字幕: " + (sub.get("msg") or "未上传字幕"))
                sub_note = "；字幕未上传（未找到同名 SRT）"
            elif sub.get("pending"):
                # 稿件刚提交还在审核中：先不当作失败，加入队列等审核通过后自动补传
                smsg = sub.get("msg") or "稿件审核中，暂不能绑定字幕"
                state_desc = sub.get("state_desc") or "审核中"
                srt = sub.get("path") or ""
                hid = self.history.add("上传字幕/B站", "等待", data.get("id", ""), title,
                                       data.get("url", ""), data["path"], bvid=bvid,
                                       detail=smsg, channel=data.get("channel", ""),
                                       task_id=task_id)
                task = self._enqueue_pending_subtitle(
                    bvid, srt, sub.get("lan", ""), title=title,
                    video_id=data.get("id", ""), url=data.get("url", ""),
                    local_path=data["path"], channel=data.get("channel", ""),
                    lan_doc=sub.get("lan_doc", ""), reason=state_desc, history_id=hid,
                    task_id=task_id)
                if task:
                    self.log("字幕待补传: " + smsg)
                    sub_note = "；字幕：稿件%s，通过审核后自动补传" % state_desc
                else:
                    sub_note = "；字幕未上传（未找到字幕文件路径）"
            else:
                ok_sub = bool(sub.get("ok"))
                smsg = sub.get("msg") or ""
                self.history.add("上传字幕/B站", "成功" if ok_sub else "失败",
                                 data.get("id", ""), title, data.get("url", ""), data["path"],
                                 bvid=bvid, detail="%s %s" % (sub.get("lan") or "", smsg),
                                 channel=data.get("channel", ""), task_id=task_id)
                self.log(("字幕上传成功: " if ok_sub else "字幕上传失败: ") + smsg)
                sub_note = "；字幕：" + smsg
        self._refresh_history()
        self.refresh_local_videos()
        self._load_video_status()
        self.log("投稿成功！BV号: %s%s" % (
            bvid or "见 B站创作中心",
            ("；定时发布时间 %s" % sched_txt) if sched_txt else ""))
        self.notify("发布成功！视频已提交到 B站，BV号: %s（审核通过后将公开可见）%s" % (bvid or "-", sub_note))
        self.desktop_notify("上传成功", "《%s》\nBV号: %s%s" % (
            title or "视频", bvid or "见 B站创作中心",
            ("\n字幕：" + sub_note.lstrip("；")) if sub_note else ""), "success")

    def _start_publish_time_calibrate(self, rec_id, bvid):
        """实时发布后异步查询 B站真实发布时间 pubdate，回填到该投稿记录的 meta。"""
        cookie = self.ed_cookie.text().strip()
        if not rec_id or not bvid or not cookie:
            return
        w = PublishTimeWorker(bvid, cookie, self.cb_line.currentText())
        w.done.connect(lambda r, rid=rec_id: self._on_publish_time_calibrated(
            rid, r.get("bvid") or "", int(r.get("pubdate") or 0)))
        self.workers.append(w)
        w.start()

    def _on_publish_time_calibrated(self, rec_id, bvid, pubdate):
        """用 B站公开接口返回的 pubdate 校准投稿记录的发布时间（失败则保留本地投稿时间兜底）。"""
        if not rec_id or not pubdate:
            return
        cur_meta = ""
        for r in self.history.query_with_id(limit=100000):
            if r[0] == rec_id:
                cur_meta = r[11] if len(r) > 11 else ""
                break
        try:
            d = json.loads(cur_meta) if isinstance(cur_meta, str) and cur_meta else {}
            if not isinstance(d, dict):
                d = {}
        except Exception:
            d = {}
        if int(d.get("pubdate") or 0) == int(pubdate):
            return
        d["pubdate"] = int(pubdate)
        if self.history.update_record(rec_id, meta=d):
            self.log("已校准稿件 %s 的 B站实际发布时间: %s" % (
                bvid, HistoryStore.format_scheduled_time(pubdate)))
            self._refresh_history()

    def on_upload_failed(self, msg):
        self.btn_upload.setEnabled(True)
        self.lbl_upload.setText("上传中止")
        self.lbl_publish.setText("失败")
        ctx = getattr(self, "_upload_ctx", {}) or {}
        title = getattr(self, "_upload_title", "") or self.ed_title.text().strip() or "视频"
        meta_text = ""
        try:
            um = getattr(self, "_upload_meta", {}) or {}
            meta_text = json.dumps(um, ensure_ascii=False) if um else ""
        except Exception:
            meta_text = ""
        self.history.add("上传/B站", "失败", ctx.get("id", ""), title,
                         ctx.get("url", ""), ctx.get("path", ""),
                         detail=msg, channel=ctx.get("channel", ""), meta=meta_text,
                         task_id=ctx.get("task_id", ""))
        self._refresh_history()
        self.refresh_local_videos()
        self._load_video_status()
        self.log("上传/发布失败: " + msg)
        self.notify("上传失败: 《%s》 %s" % (title, msg), "error")
        self.desktop_notify("上传失败", "《%s》\n%s" % (title, str(msg)[:300]), "error")
        st = getattr(self, "_tray_status", None)
        if st is not None:
            st.mark_error("上传失败：《%s》" % title, detail=msg)

    # ==================== 标签页3 逻辑 ====================
    def _on_history_filter_changed(self, *args):
        if hasattr(self, "tbl_history"):
            self._render_history()

    def _history_matches(self, values, key, tokens):
        bvid = (values[7] if len(values) > 7 else "") or ""
        pub_txt = HistoryStore.format_scheduled_time(self._publish_time(values)) if bvid else ""
        mapping = {
            "title": values[4] or "",
            "video_id": values[3] or "",
            "bvid": values[7] or "",
            "status": values[2] or "",
            "action": values[1] or "",
            "detail": values[8] if len(values) > 8 else "",
            "task_id": values[11] if len(values) > 11 else "",
            "scheduled": pub_txt,
        }
        if key in mapping:
            hay = str(mapping[key]).lower()
        else:
            # 全部字段：时间/动作/结果/视频ID/标题/链接/本地路径/BV号/详情/频道/任务ID/发布时间
            hay = " ".join(str(values[i] or "") for i in (0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 11)
                           if i < len(values)).lower()
            if pub_txt:
                hay += " " + pub_txt
        return all(t in hay for t in tokens)

    def _refresh_history(self):
        self._history_rows = self.history.query_with_id(limit=5000)
        self._render_history()
        # 记录变化后同步刷新本地视频列表与搜索结果状态
        if hasattr(self, "tbl_local"):
            self.refresh_local_videos()
        self._refresh_search_status_cells()

    def _build_bvid_dtime_map(self, rows):
        """同 BV 号跨记录兜底：从字幕补传等记录中提取 B站实际定时时间，供旧投稿记录复用。"""
        return HistoryStore.dtime_map([r[1:] for r in rows if r])

    def _render_history(self):
        rows = getattr(self, "_history_rows", [])
        self._bvid_dtime_map = self._build_bvid_dtime_map(rows)
        q = self.ed_hist_search.text().strip().lower() if hasattr(self, "ed_hist_search") else ""
        tokens = q.split()
        key = self.cb_hist_field.currentData() if hasattr(self, "cb_hist_field") else "all"
        if tokens:
            rows = [r for r in rows if self._history_matches(r[1:], key, tokens)]
        self._history_view_rows = rows
        total = len(getattr(self, "_history_rows", []))
        if hasattr(self, "lbl_hist_count"):
            self.lbl_hist_count.setText("显示 %d / 共 %d 条" % (len(rows), total))
        self.tbl_history.setRowCount(0)
        self.tbl_history.setRowCount(len(rows))
        self._history_ids = []
        self._publish_color_state = {}
        for i, row in enumerate(rows):
            rec_id = row[0]
            values = row[1:]   # id 之后：ts,action,status,video_id,title,url,local_path,bvid,detail,channel,meta,task_id
            self._history_ids.append(rec_id)
            # 表格显示 9 列：时间,动作,结果,视频ID,标题,本地路径,BV号,发布时间,任务ID
            task_id = values[11] if len(values) > 11 else ""
            display = [values[0], values[1], values[2], values[3], values[4], values[6], values[7], "", task_id]
            detail = values[8] if len(values) > 8 else ""
            tips = [
                "记录时间：%s" % (values[0] or ""),
                "动作：%s" % (values[1] or ""),
                "结果：%s" % (values[2] or "") + ("\n详情：%s" % detail if detail else ""),
                ("YouTube 视频ID：%s" % values[3]) if values[3] else "无视频ID（该记录没有关联 YouTube 视频）",
                ("标题：\n%s" % values[4]) if values[4] else "无标题",
                ("本地路径：\n%s" % values[6]) if values[6] else "无本地路径",
                ("B站稿件 BV号：%s" % values[7]) if values[7] else "无 BV号",
                "",   # 第 8 列由 _publish_cell() 自带 tooltip
                ("批次任务ID：#%s（同一次下载队列/同一上传任务共用，重跑为新ID）" % task_id)
                if task_id else "无任务ID（旧版本记录）",
            ]
            self._publish_color_state[rec_id] = self._publish_state(values)
            for j, val in enumerate(display):
                if j == 7:
                    self.tbl_history.setItem(i, j, self._publish_cell(values))
                    continue
                color = None
                if j == 2:
                    if val in ("成功", "完成"):
                        color = QColor("green")
                    elif val == "等待":
                        color = QColor("#B7791F")
                    else:
                        color = QColor("red")
                self.tbl_history.setItem(i, j, make_cell(val, tips[j], color))

    def _publish_time(self, values):
        """从永久记录行（去掉 id）取发布时间戳；无 BV 号返回 0。

        定时发布取计划发布时间（B站实际生效 dtime），实时发布取 B站实际 pubdate
        或本地投稿成功时间；同 BV 号跨记录可兜底定时时间。
        """
        bvid = (values[7] if len(values) > 7 else "") or ""
        if not bvid:
            return 0
        meta = values[10] if len(values) > 10 else ""
        detail = values[8] if len(values) > 8 else ""
        ts = HistoryStore.publish_time(
            meta, detail,
            values[0] if len(values) > 0 else "",
            values[1] if len(values) > 1 else "",
            values[2] if len(values) > 2 else "")
        if ts:
            return ts
        # 旧记录投稿条目往往只有「投稿成功」，同 BV 号的字幕补传记录里带有实际定时时间
        return (getattr(self, "_bvid_dtime_map", None) or {}).get(bvid, 0)

    def _publish_source(self, values):
        """返回发布时间的来源说明（用于单元格 tooltip）。"""
        bvid = (values[7] if len(values) > 7 else "") or ""
        meta = values[10] if len(values) > 10 else ""
        ts, src = HistoryStore.publish_source(
            meta, values[8] if len(values) > 8 else "",
            values[0] if len(values) > 0 else "",
            values[1] if len(values) > 1 else "",
            values[2] if len(values) > 2 else "")
        if src:
            return src
        if (getattr(self, "_bvid_dtime_map", None) or {}).get(bvid):
            return "定时计划发布时间"
        return ""

    def _publish_state(self, values):
        """返回发布时间是否已到（True/False）；无有效发布时间返回 None。"""
        ts = self._publish_time(values)
        return None if not ts else (ts <= time.time())

    def _publish_time_cell(self, ts, bvid="", uploaded=True, source=""):
        """构造「发布时间」单元格：未到时间红字，已到/已过绿字；无时间灰色「—」。"""
        text = HistoryStore.format_scheduled_time(ts)
        if not text:
            if uploaded:
                tip = ("已获取 BV 号，但尚未拿到发布时间（稿件审核通过后会自动校准）"
                       if bvid else "无 BV 号（未投稿成功），不显示发布时间")
            else:
                tip = "尚未上传到 B站，没有发布时间"
            return make_cell("—", tip, QColor("#888888"))
        dark = self._is_dark_theme()
        if ts > time.time():
            color = QColor("#E05A5A" if dark else "#C0392B")
            state_txt = "未到计划发布时间（红字）"
        else:
            color = QColor("#3DBE7A" if dark else "#1E7B45")
            state_txt = "已到或已过发布时间（绿字）"
        src_txt = ("\n来源：%s" % source) if source else ""
        tip = "发布时间：%s%s\n%s（按本机当前时间对比；实际发布以 B站 为准）" % (
            text, src_txt, state_txt)
        return make_cell(text, tip, color)

    def _publish_cell(self, values):
        """永久记录的「发布时间」单元格（含来源说明）。"""
        return self._publish_time_cell(
            self._publish_time(values),
            bvid=(values[7] if len(values) > 7 else "") or "",
            uploaded=True, source=self._publish_source(values))

    def _refresh_publish_columns(self):
        """每 30 秒只重绘状态发生变化的「发布时间」单元格（永久记录 + 本地视频列表）。"""
        now = time.time()
        if hasattr(self, "tbl_history"):
            rows = getattr(self, "_history_view_rows", [])
            for i, row in enumerate(rows):
                if i >= self.tbl_history.rowCount():
                    break
                values = row[1:]
                ts = self._publish_time(values)
                if not ts:
                    continue
                state = ts <= now
                if self._publish_color_state.get(row[0]) == state:
                    continue
                self._publish_color_state[row[0]] = state
                self.tbl_history.setItem(i, 7, self._publish_cell(values))
        if hasattr(self, "tbl_local"):
            entries = getattr(self, "_local_visible", [])
            states = getattr(self, "_local_publish_state", {})
            for i, e in enumerate(entries):
                if i >= self.tbl_local.rowCount():
                    break
                ts = int(e.get("publish_time") or 0)
                if not ts:
                    continue
                state = ts <= now
                if states.get(i) == state:
                    continue
                states[i] = state
                self.tbl_local.setItem(i, 6, self._publish_time_cell(
                    ts, bvid=e.get("bvid", ""), uploaded=bool(e.get("uploaded")),
                    source=e.get("publish_source", "")))
            self._local_publish_state = states

    # 兼容旧调用名
    _refresh_scheduled_column = _refresh_publish_columns

    # ---- 永久记录右键：失败任务重新下载 / 重新上传（区分视频与字幕） ----
    def _history_row_dict(self, row):
        rows = getattr(self, "_history_view_rows", [])
        if not (0 <= row < len(rows)):
            return {}
        r = rows[row]
        return {
            "id": r[0], "ts": r[1], "action": r[2] or "", "status": r[3] or "",
            "video_id": r[4] or "", "title": r[5] or "", "url": r[6] or "",
            "local_path": r[7] or "", "bvid": r[8] or "", "detail": r[9] or "",
            "channel": (r[10] if len(r) > 10 else "") or "",
            "meta": (r[11] if len(r) > 11 else "") or "",
            "task_id": (r[12] if len(r) > 12 else "") or "",
        }

    @staticmethod
    def _is_failed_download(rec):
        a = rec.get("action") or ""
        return "下载" in a and "上传" not in a and (rec.get("status") or "") == "失败"

    @staticmethod
    def _is_failed_video_upload(rec):
        a = rec.get("action") or ""
        return "上传" in a and "字幕" not in a and (rec.get("status") or "") == "失败"

    @staticmethod
    def _is_failed_subtitle(rec):
        a = rec.get("action") or ""
        return "上传" in a and "字幕" in a and (rec.get("status") or "") == "失败"

    @staticmethod
    def _bili_video_url(bvid):
        """由 BV 号构造 B站稿件地址；无 BV 号返回空串。"""
        bvid = (bvid or "").strip()
        return ("https://www.bilibili.com/video/%s" % bvid) if bvid else ""

    def _copy_text(self, text, ok_msg="已复制到剪贴板"):
        """所有右键菜单统一的剪贴板复制动作；内容为空时给出提醒。"""
        text = str(text or "")
        if not text.strip():
            self.notify("没有可复制的内容", "warn")
            return False
        QApplication.clipboard().setText(text)
        self.notify(ok_msg)
        return True

    def _open_url_in_browser(self, url, label="地址"):
        """所有右键菜单统一的浏览器打开动作（带日志与状态栏提示）。"""
        url = (url or "").strip()
        if not url:
            self.notify("没有可打开的%s" % label, "warn")
            return False
        webbrowser.open(url)
        self.log("已在浏览器打开 %s: %s" % (label, url))
        self.notify("已在浏览器打开 %s" % label)
        return True

    def _history_links(self, rec):
        """取一条永久记录里可用的链接/路径：YouTube 地址、本地路径、B站地址。"""
        url = (rec.get("url") or "").strip()
        if not url and (rec.get("video_id") or "").strip():
            url = "https://www.youtube.com/watch?v=" + rec["video_id"].strip()
        path = (rec.get("local_path") or "").strip()
        bi_url = self._bili_video_url(rec.get("bvid"))
        return url, path, bi_url

    def _open_local_folder(self, path):
        """在资源管理器中打开本地文件所在文件夹（文件存在时顺便选中该文件）。"""
        path = os.path.abspath((path or "").strip())
        if not path:
            return False
        try:
            if os.name == "nt":
                if os.path.isfile(path):
                    subprocess.Popen('explorer /select,"%s"' % os.path.normpath(path))
                    target = os.path.dirname(path)
                elif os.path.isdir(path):
                    os.startfile(path)
                    target = path
                elif os.path.isdir(os.path.dirname(path)):
                    target = os.path.dirname(path)
                    os.startfile(target)
                else:
                    self.notify("本地路径不存在（文件/文件夹可能已被删除或移动）: %s" % path, "warn")
                    return False
            else:
                target = os.path.dirname(path) if os.path.isfile(path) else path
                if not os.path.exists(target):
                    self.notify("本地路径不存在: %s" % path, "warn")
                    return False
                webbrowser.open("file://" + target)
            self.notify("已打开所在文件夹: %s" % target)
            return True
        except Exception as e:
            self.notify("打开文件夹失败: %s" % e, "error")
            return False

    def _handle_history_link_action(self, chosen, acts, url, path, bi_url):
        """处理永久记录右键菜单里复制/打开的菜单项（复用通用动作）；命中返回 True。"""
        if not chosen or not acts:
            return False
        if chosen == acts.get("copy_yt"):
            return self._copy_text(url, "已复制 YouTube 地址")
        if chosen == acts.get("open_yt"):
            return self._open_url_in_browser(url, "YouTube 地址")
        if chosen == acts.get("copy_path"):
            return self._copy_text(path, "已复制本地路径")
        if chosen == acts.get("open_dir"):
            self._open_local_folder(path)
            return True
        if chosen == acts.get("copy_bi"):
            return self._copy_text(bi_url, "已复制Bilibili地址: %s" % bi_url)
        if chosen == acts.get("open_bi"):
            return self._open_url_in_browser(bi_url, "B站地址")
        return False

    def show_history_context_menu(self, pos):
        item = self.tbl_history.itemAt(pos)
        if item is None:
            return
        row = item.row()
        rows = getattr(self, "_history_view_rows", [])
        if not (0 <= row < len(rows)):
            return
        clicked = self._history_row_dict(row)
        sel_rows = sorted({i.row() for i in self.tbl_history.selectedIndexes()})
        if row not in sel_rows:
            sel_rows = [row]
        sel_recs = [self._history_row_dict(r) for r in sel_rows if 0 <= r < len(rows)]
        menu = QMenu(self)
        retry_acts = []
        if self._is_failed_download(clicked):
            dl = [r for r in sel_recs if self._is_failed_download(r)]
            if clicked not in dl:
                dl = [clicked]
            if len(dl) > 1:
                act = menu.addAction("重新下载选中的 %d 个失败下载任务" % len(dl))
            else:
                act = menu.addAction("重新下载该视频（失败任务重试）")
            act.triggered.connect(lambda *_, rs=dl: self._retry_download_records(rs))
            retry_acts.append(act)
        if self._is_failed_video_upload(clicked):
            act = menu.addAction("重新上传该视频（使用当时保存的投稿设置）")
            act.triggered.connect(lambda *_, rec=clicked: self._retry_upload_record(rec))
            retry_acts.append(act)
        if self._is_failed_subtitle(clicked):
            rec = clicked
            path = (rec.get("local_path") or "").strip()
            srt = find_srt_for_video(path) if path else ""
            act1 = menu.addAction("重新上传字幕（视频旁同名 SRT）")
            if not srt or not (rec.get("bvid") or "").strip():
                act1.setEnabled(False)
                act1.setToolTip("未找到视频旁同名 .srt 字幕，或该记录没有 BV 号；可改用下面「选择字幕文件」")
            act1.triggered.connect(lambda *_, r=rec, s=srt: self._retry_subtitle_record(r, srt_path=s))
            retry_acts.append(act1)
            act2 = menu.addAction("选择字幕文件重新上传字幕...")
            if not (rec.get("bvid") or "").strip():
                act2.setEnabled(False)
                act2.setToolTip("该记录没有 BV 号，无法补传字幕")
            act2.triggered.connect(lambda *_, r=rec: self._retry_subtitle_record(r, pick=True))
            retry_acts.append(act2)

        # 通用：复制/打开 YouTube 地址、本地路径、Bilibili 地址（按条目实际有的字段显示）
        url, path, bi_url = self._history_links(clicked)
        link_acts = {}
        if retry_acts:
            menu.addSeparator()
        if url:
            link_acts["copy_yt"] = menu.addAction("复制 YouTube 地址")
            link_acts["open_yt"] = menu.addAction("在浏览器打开 YouTube 地址")
        if path:
            link_acts["copy_path"] = menu.addAction("复制本地路径")
            link_acts["open_dir"] = menu.addAction("打开所在文件夹")
        if bi_url:
            link_acts["copy_bi"] = menu.addAction("复制 Bilibili 地址")
            link_acts["open_bi"] = menu.addAction("在浏览器打开 Bilibili 地址")
        if not retry_acts and not link_acts:
            act = menu.addAction("该记录没有可重试的失败任务，也没有可复制的地址/路径")
            act.setEnabled(False)
        chosen = menu.exec(self.tbl_history.viewport().mapToGlobal(pos))
        if chosen is None:
            return
        self._handle_history_link_action(chosen, link_acts, url, path, bi_url)

    def _retry_download_records(self, records):
        """永久记录右键：重新下载失败任务（支持多选；沿用「① 搜索与下载」当前设置）。"""
        recs = [r for r in (records or []) if (r.get("url") or "").strip()]
        if not recs:
            self.notify("选中的失败记录没有 YouTube 地址，无法重新下载", "warn")
            return
        if not self.btn_download.isEnabled():
            self.notify("当前已有下载任务在进行，请等它结束后再重试", "warn")
            return
        self.begin_log_group("重新下载（永久记录失败任务）")
        self.tabs.setCurrentIndex(0)
        save_dir = self.ed_save_dir.text().strip() or os.path.join(app_dir(), "downloads")
        proxy = self.current_proxy()
        browser = self.current_browser()
        subtitle_mode = self.cb_subtitle.currentData() or "none"
        prefix = self.ed_filename.text().strip()
        videos = []
        for rec in recs:
            title = (rec.get("title") or rec.get("video_id") or "视频").strip()
            v = {"id": rec.get("video_id", ""), "title": title,
                 "url": (rec.get("url") or "").strip(), "channel": rec.get("channel", ""),
                 "duration": "", "duration_sec": 0, "view_count": 0,
                 "upload_date": "—", "description": ""}
            if prefix:
                v["title"] = "%s_%s" % (prefix, title)
            videos.append(v)
        self.btn_download.setEnabled(False)
        self.prog_download.setValue(0)
        for v in videos:
            self.log("重新下载失败任务: 《%s》 %s" % (v["title"][:40], v["url"]))
        self.log("保存目录: %s | 默认清晰度: %s | 字幕: %s | 网络方式: %s" % (
            save_dir, self._quality_desc(), self.cb_subtitle.currentText(),
            "直连" if self.chk_no_proxy.isChecked() else ("代理 " + (proxy or "未填写"))))
        w = DownloadWorker(videos, save_dir, proxy, self.current_cookie_file(), browser,
                           quality=self._quality_key or "best", subtitle_mode=subtitle_mode,
                           max_attempts=self.sp_retries.value(), task_id=self._next_task_id())
        self._bind_download_worker(w)
        w.start()

    def _retry_upload_record(self, rec):
        """永久记录右键：重新上传失败的视频稿件（恢复当时保存的投稿设置）。"""
        path = (rec.get("local_path") or "").strip()
        if not path or not os.path.isfile(path):
            self.notify("该记录对应的本地视频文件不存在，无法重新上传: %s" % (
                path or "（记录没有本地路径）"), "warn")
            return
        if not self.btn_upload.isEnabled():
            self.notify("当前已有上传任务在进行，请等它结束再重试", "warn")
            return
        cookie = self.ed_cookie.text().strip()
        if not cookie:
            self.notify("请先在「② 上传到 B站」页粘贴 B站账号 Cookie，再右键重新上传", "warn")
            self.tabs.setCurrentIndex(1)
            return
        meta = {}
        raw_meta = rec.get("meta") or ""
        if raw_meta:
            try:
                parsed = json.loads(raw_meta)
                if isinstance(parsed, dict):
                    meta = dict(parsed)
            except Exception:
                meta = {}
        used_saved = bool(meta)
        if not meta:
            url = rec.get("url") or ""
            meta = {
                "title": rec.get("title") or "",
                "desc": self.ed_desc.toPlainText().strip() or url,
                "tags": self.ed_tags.text().strip(),
                "source": self.ed_source.text().strip(),
                "cover": self.ed_cover.text().strip(),
                "tid": self.cb_tid.currentData(),
                "copyright": 1 if self.chk_copyright.isChecked() else 2,
                "dtime": None,
                "want_subtitle": bool(self.chk_subtitle.isChecked()),
                "subtitle_path": (self.ed_subtitle_file.text().strip()
                                  if self.chk_subtitle.isChecked() else ""),
            }
        title = str(meta.get("title") or rec.get("title") or "").strip() or "视频"
        meta["title"] = title
        want_subtitle = bool(meta.get("want_subtitle", False))
        subtitle_path = str(meta.get("subtitle_path") or "")
        self.begin_log_group("重新上传视频（永久记录失败任务）")
        self.tabs.setCurrentIndex(1)
        self._upload_title = title
        self._upload_meta = dict(meta)
        data = {"id": rec.get("video_id", ""), "url": rec.get("url", ""), "path": path,
                "channel": rec.get("channel", ""), "title": title,
                "task_id": self._next_task_id()}
        self._upload_ctx = dict(data)
        self.btn_upload.setEnabled(False)
        self.prog_upload.setValue(0)
        self.prog_publish.setValue(0)
        self.lbl_upload.setText("")
        self.lbl_publish.setText("")
        if not used_saved:
            self.log("该失败记录未保存当时投稿设置，已套用当前界面设置重传，请留意标题/简介/标签/分区", "warn")
        self.log("重新上传: 《%s》 %s" % (title, path))
        w = UploadWorker(path, cookie, meta, self.current_proxy(), self.cb_line.currentText(),
                         want_subtitle=want_subtitle, subtitle_path=subtitle_path,
                         task_id=data["task_id"])
        w.log.connect(self.log)
        w.upload_progress.connect(self.on_upload_progress)
        w.publish_progress.connect(self.on_publish_progress)
        w.done.connect(lambda r, d=data: self.on_upload_done(r, d))
        w.failed.connect(self.on_upload_failed)
        self.workers.append(w)
        w.start()

    def _retry_subtitle_record(self, rec, srt_path="", pick=False):
        """永久记录右键：给对应 BV 稿件补传字幕（复用本地列表的补传逻辑）。"""
        bvid = (rec.get("bvid") or "").strip()
        if not bvid:
            self.notify("该记录没有 BV 号，无法重新上传字幕", "warn")
            return
        path = (rec.get("local_path") or "").strip()
        if pick:
            start_dir = os.path.dirname(path) if path else app_dir()
            f, _ = QFileDialog.getOpenFileName(self, "选择要重新上传的字幕文件（SRT）", start_dir,
                                               "SRT 字幕 (*.srt);;所有文件 (*.*)")
            if not f:
                return
            if not f.lower().endswith(".srt"):
                self.notify("B站字幕仅支持 .srt 文件", "warn")
                return
            srt_path = f
        if not srt_path:
            srt_path = find_srt_for_video(path)
        if not srt_path:
            self.notify("视频同目录下没有同名 .srt 字幕文件，请右键选择「选择字幕文件重新上传字幕...」", "warn")
            return
        if not os.path.isfile(srt_path):
            self.notify("字幕文件不存在: %s" % srt_path, "warn")
            return
        e = {
            "bvid": bvid,
            "local_path": path,
            "title": rec.get("title") or "",
            "video_id": rec.get("video_id") or "",
            "url": rec.get("url") or "",
            "channel": rec.get("channel") or "",
        }
        self.reupload_subtitle_for_entry(e, srt_path=srt_path)

    def delete_selected_history(self):
        """删除选中的永久记录（支持多选）。"""
        self.begin_log_group("删除永久记录")
        rows = sorted({idx.row() for idx in self.tbl_history.selectedIndexes()})
        if not rows:
            self.notify("请先在记录表中选中要删除的行（可多选）", "warn")
            return
        ids = [self._history_ids[r] for r in rows if 0 <= r < len(self._history_ids)]
        n = self.history.delete_many(ids)
        self._refresh_history()
        self.notify("已删除 %d 条永久记录（数据库与 CSV 已同步）" % n, "success")

    def clear_all_history(self):
        """清空全部记录：需二次点击确认，避免误删。"""
        self.begin_log_group("清空永久记录")
        if not self._clear_confirm:
            self._clear_confirm = True
            self.btn_clear_history.setText("确认清空？再点一次")
            self.notify("再次点击「确认清空」按钮将删除全部永久记录，请确认。", "warn")
            QTimer.singleShot(5000, self._reset_clear_confirm)
            return
        self._reset_clear_confirm()
        self.history.clear()
        self._refresh_history()
        self.notify("已清空全部永久记录（数据库与 CSV 已同步）", "success")

    def _reset_clear_confirm(self):
        self._clear_confirm = False
        self.btn_clear_history.setText("清空全部记录")

    def export_csv(self):
        path, _ = QFileDialog.getSaveFileName(self, "导出记录 CSV", os.path.join(data_dir(), "history_export.csv"),
                                              "CSV (*.csv)")
        if path:
            self.history.export_csv(path)
            self.notify("记录已导出到: " + path)

    def on_worker_failed(self, msg):
        self._download_worker_running = False
        self._auto_retry_failed = False
        self._set_download_queue(self._download_queue)
        self.btn_search.setEnabled(True)
        self.btn_search.setText("搜索 YouTube")
        self.btn_download.setEnabled(True)
        self.btn_verify.setEnabled(True)
        self.btn_upload.setEnabled(True)
        # 下载/查询失败时恢复进行中的按钮文字
        try:
            self.lbl_download.setText("下载失败（详见日志）")
            self.btn_probe.setEnabled(True)
            self.lbl_probe.setText("查询失败（详见日志）")
        except Exception:
            pass
        self.notify("操作失败: " + msg, "error")
