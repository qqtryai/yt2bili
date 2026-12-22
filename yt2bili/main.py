# -*- coding: utf-8 -*-
"""YT → B站 搬运工具 入口。

同时兼容三种运行方式：
  1. 作为包运行：python -m yt2bili.main
  2. 直接运行源码：python yt2bili/main.py
  3. PyInstaller 打包（由顶层 run.py 调用 main()）
"""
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
    _diag("MainWindow created")
    win.show()
    _diag("shown, entering event loop")
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
