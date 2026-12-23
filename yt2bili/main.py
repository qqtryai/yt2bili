# -*- coding: utf-8 -*-
"""YT → B站 搬运工具 入口。

同时兼容三种运行方式：
  1. 作为包运行：python -m yt2bili.main
  2. 直接运行源码：python yt2bili/main.py
  3. PyInstaller 打包（由顶层 run.py 调用 main()）
"""
import hashlib
import os
import sys
import traceback

# 禁用外部 yt-dlp 插件（第三方 POT 插件可能阻塞/失败），改用内置 EJS + 随包 QuickJS
os.environ["YTDLP_NO_PLUGINS"] = "1"


def _diag(msg):
    """写启动诊断日志到 exe 同目录，便于排查打包后的问题。"""
    try:
        exe_dir = os.path.dirname(os.path.abspath(sys.executable))
        with open(os.path.join(exe_dir, "_startup.log"), "a", encoding="utf-8") as f:
            f.write(msg + "\n")
    except Exception:
        pass


if getattr(sys, "frozen", False):
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(sys.executable)))
    os.environ["PATH"] = os.path.join(base, "vendor") + os.pathsep + os.environ.get("PATH", "")


def _import_main_window():
    """兼容相对/绝对导入，避免 'attempted relative import with no known parent package'。"""
    try:
        from .ui.main_window import MainWindow
        return MainWindow
    except ImportError:
        # 直接运行源码时 __package__ 为空，退回绝对导入
        here = os.path.dirname(os.path.abspath(__file__))
        parent = os.path.dirname(here)
        for p in (parent, here):
            if p not in sys.path:
                sys.path.insert(0, p)
        from yt2bili.ui.main_window import MainWindow
        return MainWindow


def _set_windows_app_id():
    """让 Windows 任务栏使用本软件自己的图标/分组，而不是 Python 默认图标。"""
    if os.name != "nt":
        return
    try:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("YT2Bili.TransferTool.1")
    except Exception:
        pass


def _find_app_icon():
    """定位随包/随源码的 app.ico（资源目录 assets/）。"""
    if getattr(sys, "frozen", False):
        base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(sys.executable)))
        roots = [os.path.join(base, "assets"), base]
    else:
        here = os.path.dirname(os.path.abspath(__file__))
        roots = [os.path.join(here, "assets"), here]
    for root in roots:
        for name in ("app.ico", "app.png"):
            p = os.path.join(root, name)
            if os.path.isfile(p):
                return p
    return ""


class SingleInstanceGuard:
    """单实例守卫：同一用户同时只允许运行一个 YT2Bili。

    基于 QLocalServer/QLocalSocket（Windows 上为命名管道），进程崩溃后
    系统自动回收，不会留下需要手工清理的锁文件。再次双击 exe 时，
    新进程向已运行实例发送 activate 消息（唤起主窗口）后直接退出。
    """

    def __init__(self):
        tag = hashlib.md5(os.path.expanduser("~").encode("utf-8", "ignore")).hexdigest()[:8]
        self.name = "YT2Bili_SingleInstance_" + tag
        self.server = None
        self.on_activate = None

    def _ping_existing(self, timeout=300):
        from PySide6.QtNetwork import QLocalSocket
        sock = QLocalSocket()
        sock.connectToServer(self.name)
        if sock.waitForConnected(timeout):
            # 连接本身即代表“再次启动”，无需依赖数据送达（避免快速断开丢包）
            sock.write(b"activate")
            sock.flush()
            sock.disconnectFromServer()
            return True
        return False

    def try_acquire(self):
        """返回 True 表示抢到唯一实例；False 表示已有实例在运行。"""
        from PySide6.QtNetwork import QLocalServer
        # 已有实例 -> 通知它显示主窗口，本进程退出
        if self._ping_existing():
            return False
        self.server = QLocalServer()
        self.server.newConnection.connect(self._on_new_connection)
        if self.server.listen(self.name):
            return True
        # listen 失败：可能是上一个进程残留的管道，也可能是两个实例同时启动
        self.server.close()
        if self._ping_existing():
            return False
        QLocalServer.removeServer(self.name)
        if self.server.listen(self.name):
            return True
        # 极端情况下仍无法监听，保守起见让它启动，避免完全打不开软件
        _diag("single instance server unavailable, allow launch")
        self.server = None
        return True

    def _on_new_connection(self):
        conn = self.server.nextPendingConnection()
        if conn is not None:
            conn.disconnected.connect(conn.deleteLater)
            conn.disconnectFromServer()
        if self.on_activate is not None:
            self.on_activate()


def main():
    _diag("=== start ===")
    _set_windows_app_id()
    try:
        from PySide6.QtWidgets import QApplication
        _diag("PySide6 imported")
        MainWindow = _import_main_window()
        _diag("main_window imported")
    except Exception:
        _diag("IMPORT FATAL:\n" + traceback.format_exc())
        raise

    app = QApplication(sys.argv)
    app.setApplicationName("YT2Bili")
    guard = SingleInstanceGuard()
    if not guard.try_acquire():
        _diag("another instance already running; activated it and exit")
        return 0
    try:
        icon_path = _find_app_icon()
        if icon_path:
            from PySide6.QtGui import QIcon
            app.setWindowIcon(QIcon(icon_path))
            _diag("icon: " + icon_path)
        else:
            _diag("icon: not found")
    except Exception:
        _diag("icon load failed:\n" + traceback.format_exc())
    _diag("QApplication created")
    win = MainWindow()
    guard.on_activate = win._show_from_tray
    _diag("MainWindow created")
    win.show()
    _diag("shown, entering event loop")
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
