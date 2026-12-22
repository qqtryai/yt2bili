# -*- coding: utf-8 -*-
"""PyInstaller 打包入口：以包方式导入 yt2bili，保证相对导入正常。"""
import os
import sys

# 项目根目录（本文件所在目录）加入 sys.path
ROOT = os.path.dirname(os.path.abspath(__file__))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from yt2bili.main import main

if __name__ == "__main__":
    main()
