# -*- coding: utf-8 -*-
"""路径工具：兼容源码运行与 PyInstaller 打包后的运行环境。"""
import os
import sys


def app_dir():
    """返回程序所在目录（打包后为 exe 所在目录，源码下为项目根目录）。"""
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def resource_dir():
    """返回只读资源目录（vendor/ffmpeg 等随包资源）。"""
    if getattr(sys, "frozen", False):
        base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(sys.executable)))
        return base
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def vendor_ffmpeg():
    """返回内置 ffmpeg 可执行文件绝对路径。"""
    candidates = [
        os.path.join(resource_dir(), "vendor", "ffmpeg.exe"),
        os.path.join(resource_dir(), "ffmpeg.exe"),
    ]
    for p in candidates:
        if os.path.isfile(p):
            return p
    return candidates[0]


def vendor_js_runtime():
    """返回内置 JS 运行时（QuickJS）路径，用于 YouTube JS 挑战求解（EJS）。

    找不到内置文件时回退到系统 PATH 中的 node。返回空字符串表示都不可用。
    """
    for name in ("qjs.exe", "qjs", "node.exe"):
        for base in (os.path.join(resource_dir(), "vendor"), resource_dir()):
            p = os.path.join(base, name)
            if os.path.isfile(p):
                return p
    import shutil
    return shutil.which("node") or ""


def data_dir():
    """返回可写数据目录（配置、日志、数据库），永远位于程序目录旁。"""
    d = os.path.join(app_dir(), "data")
    os.makedirs(d, exist_ok=True)
    return d


def app_icon_path():
    """返回软件图标（两个箭头：下载/上传）的绝对路径；找不到返回空字符串。"""
    for name in ("app.ico", "app.png"):
        for base in (os.path.join(resource_dir(), "assets"),
                     resource_dir(),
                     os.path.join(app_dir(), "assets")):
            p = os.path.join(base, name)
            if os.path.isfile(p):
                return p
    return ""


def ensure_dir(path):
    os.makedirs(path, exist_ok=True)
    return path
