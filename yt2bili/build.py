# -*- coding: utf-8 -*-
"""打包脚本：把 yt2bili 打包成免安装 exe（单文件 onefile）。

用法：
    python yt2bili/build.py

产物（唯一位置）：
    <项目根目录>/dist/YT2Bili.exe   <- 拷贝这个 exe 到任何 Windows 电脑即可运行
    <项目根目录>/dist/使用说明.txt
    <项目根目录>/dist/README.md

注意：onefile 单文件约 90MB（内含 PySide6 + ffmpeg），首次启动会解压到临时目录，
启动稍慢（约 5~15 秒）属正常现象。数据（配置/日志/数据库）保存在 exe 同目录的 data 文件夹。
"""
import os
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))       # yt2bili 目录
WORKDIR = os.path.dirname(ROOT)                          # 项目根目录
DIST = os.path.join(WORKDIR, "dist")                     # 唯一产物目录
BUILD = os.path.join(ROOT, "build")
NAME = "YT2Bili"


def main():
    # 清理旧产物（保留 dist/data 与 dist/downloads：里面是用户的配置、永久记录和已下载视频，不能删）
    if os.path.isdir(BUILD):
        shutil.rmtree(BUILD, ignore_errors=True)
    if os.path.isdir(DIST):
        for name in os.listdir(DIST):
            if name in ("data", "downloads"):
                continue
            p = os.path.join(DIST, name)
            try:
                if os.path.isdir(p):
                    shutil.rmtree(p, ignore_errors=True)
                else:
                    os.remove(p)
            except OSError:
                pass

    icon_file = os.path.join(ROOT, "assets", "app.ico")
    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm", "--clean",
        "--onefile",
        "--windowed",                 # 不显示控制台黑框
        "--name", NAME,
        "--distpath", DIST,           # 直接输出到项目根目录 dist/
        "--workpath", BUILD,
        "--specpath", BUILD,
        "--icon", icon_file if os.path.isfile(icon_file) else "NONE",
        # 隐藏导入：PySide6 插件与后端模块
        "--hidden-import", "PySide6.QtCore",
        "--hidden-import", "PySide6.QtWidgets",
        "--hidden-import", "PySide6.QtGui",
        "--hidden-import", "yt_dlp",
        "--hidden-import", "requests",
        "--hidden-import", "PIL",
        "--collect-submodules", "yt2bili",
        # yt-dlp 的 YouTube JS 挑战求解脚本（EJS）必须完整收集，否则 YouTube 只返回缩略图
        "--collect-all", "yt_dlp_ejs",
        # 排除用不到的大模块，显著减小体积
        "--exclude-module", "PySide6.QtWebEngineCore",
        "--exclude-module", "PySide6.QtWebEngineWidgets",
        "--exclude-module", "PySide6.QtWebEngineQuick",
        "--exclude-module", "PySide6.QtPdf",
        "--exclude-module", "PySide6.QtPdfWidgets",
        "--exclude-module", "PySide6.QtQml",
        "--exclude-module", "PySide6.QtQuick",
        "--exclude-module", "PySide6.Qt3DCore",
        "--exclude-module", "PySide6.QtMultimedia",
        "--exclude-module", "tkinter",
        "--exclude-module", "numpy",
        "--exclude-module", "curl_cffi",
        # 内置 ffmpeg 与 JS 运行时（QuickJS，用于 YouTube 挑战求解）
        "--add-data", os.path.join(ROOT, "vendor", "ffmpeg.exe") + os.pathsep + "vendor",
        "--add-data", os.path.join(ROOT, "vendor", "qjs.exe") + os.pathsep + "vendor",
        # 软件图标（运行时窗口/托盘/桌面通知用）
        "--add-data", os.path.join(ROOT, "assets") + os.pathsep + "assets",
        # 源码入口（顶层 run.py，保证 yt2bili 作为包导入）
        os.path.join(WORKDIR, "run.py"),
    ]
    print("执行打包命令:\n" + " ".join(cmd))
    subprocess.check_call(cmd, cwd=WORKDIR)

    exe = os.path.join(DIST, NAME + ".exe")
    # 说明文档放进产物目录（优先取项目根目录 README，其次 yt2bili/ 下）
    docs = [("README.md", [os.path.join(WORKDIR, "README.md"), os.path.join(ROOT, "README.md")]),
            ("使用说明.txt", [os.path.join(WORKDIR, "使用说明.txt"), os.path.join(ROOT, "使用说明.txt")])]
    for dst_name, srcs in docs:
        for src in srcs:
            if os.path.isfile(src):
                shutil.copy2(src, os.path.join(DIST, dst_name))
                break

    if os.path.isfile(exe):
        size_mb = os.path.getsize(exe) / 1024 / 1024
        print("\n打包成功: %s (%.1f MB)" % (exe, size_mb))
    else:
        print("\n打包似乎未生成 exe，请检查上方日志。", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
