# -*- coding: utf-8 -*-
"""打包脚本：把 yt2bili 打包成免安装 exe（单文件 onefile）。

用法：
    python yt2bili/build.py

产物（唯一位置）：
    <项目根目录>/dist/YT2Bili.exe   <- 拷贝这个 exe 到任何 Windows 电脑即可运行
    <项目根目录>/dist/使用说明.txt
    <项目根目录>/dist/README.md

注意：onefile 单文件约 44MB（内含 PySide6 + 最小化 LGPL ffmpeg/ffprobe + QuickJS），首次启动会解压到临时目录，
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

# 用不到但会被 PySide6 / Pillow hook 重新收集进来的大体积二进制（小写文件名）
# 仅做 QWidget 表格界面，不需要软件 OpenGL、QML/Quick、PDF、AVIF 与多余的插件
DROP_BINARIES = {
    "opengl32sw.dll", "qt6quick.dll", "qt6qml.dll", "qt6qmlmodels.dll",
    "qt6qmlworkerscript.dll", "qt6pdf.dll", "qt6opengl.dll",
    "qdirect2d.dll", "qtiff.dll", "qwebp.dll",
    "_avif.cp313-win_amd64.pyd", "_webp.cp313-win_amd64.pyd",
}


def _write_spec(spec_path):
    """生成 PyInstaller spec：在 Analysis 之后剔除用不到的二进制，减小单文件体积。"""
    icon_file = os.path.join(ROOT, "assets", "app.ico")
    spec = '''# -*- mode: python ; coding: utf-8 -*-
import os
from PyInstaller.building.datastruct import TOC
from PyInstaller.utils.hooks import collect_submodules, collect_all

ROOT = {root!r}
WORKDIR = {workdir!r}
DROP_BINARIES = {drop!r}

datas = [
    (os.path.join(ROOT, "vendor", "ffmpeg.exe"), "vendor"),
    (os.path.join(ROOT, "vendor", "ffprobe.exe"), "vendor"),
    (os.path.join(ROOT, "vendor", "qjs.exe"), "vendor"),
    (os.path.join(ROOT, "assets"), "assets"),
]
binaries = []
hiddenimports = [
    "PySide6.QtCore", "PySide6.QtWidgets", "PySide6.QtGui", "PySide6.QtNetwork",
    "yt_dlp", "requests", "PIL",
]
hiddenimports += collect_submodules("yt2bili")
# yt-dlp 的 YouTube JS 挑战求解脚本（EJS）必须完整收集，否则 YouTube 只返回缩略图
_tmp_datas, _tmp_bins, _tmp_imports = collect_all("yt_dlp_ejs")
datas += _tmp_datas
binaries += _tmp_bins
hiddenimports += _tmp_imports

a = Analysis(
    [os.path.join(WORKDIR, "run.py")],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={{}},
    runtime_hooks=[],
    excludes=[
        "PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets",
        "PySide6.QtWebEngineQuick", "PySide6.QtPdf", "PySide6.QtPdfWidgets",
        "PySide6.QtQml", "PySide6.QtQuick", "PySide6.Qt3DCore",
        "PySide6.QtMultimedia", "tkinter", "numpy", "curl_cffi",
    ],
    noarchive=False,
    optimize=0,
)

# PySide6 / Pillow 的 hook 会绕过 excludes 把大 DLL 作为二进制重新收集，这里统一过滤
_removed = []
for _toc_name in ("binaries", "datas"):
    _items = getattr(a, _toc_name)
    _kept = []
    for _item in _items:
        if os.path.basename(_item[0]).lower() in DROP_BINARIES:
            _removed.append(_item[0])
        else:
            _kept.append(_item)
    setattr(a, _toc_name, TOC(_kept))
if _removed:
    print("已从打包中剔除未使用的二进制 (%d): %s" % (len(_removed), ", ".join(_removed)))

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name={name!r},
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon={icon!r} if os.path.isfile({icon!r}) else None,
)
'''.format(root=ROOT, workdir=WORKDIR, drop=DROP_BINARIES, name=NAME, icon=icon_file)
    with open(spec_path, "w", encoding="utf-8") as f:
        f.write(spec)
    return spec_path


def main():
    # 清理旧产物（保留 dist/data 与 dist/downloads：里面是用户的配置、永久记录和已下载视频，不能删）
    if os.path.isdir(BUILD):
        shutil.rmtree(BUILD, ignore_errors=True)
    os.makedirs(BUILD, exist_ok=True)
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
    else:
        os.makedirs(DIST, exist_ok=True)

    spec_file = _write_spec(os.path.join(BUILD, NAME + ".spec"))
    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm", "--clean",
        "--distpath", DIST,
        "--workpath", BUILD,
        spec_file,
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
