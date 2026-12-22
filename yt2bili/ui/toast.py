# -*- coding: utf-8 -*-
"""桌面通知弹窗（自绘，屏幕右下角，不抢焦点）。

Windows 上 QSystemTrayIcon.showMessage 依赖系统通知开关与 AUMID 注册，
在部分机器上会静默不显示（点了下载/上传却看不到系统通知）。
这里改为程序自己的悬浮通知窗，保证下载/上传成功与失败提示一定可见。
"""
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QGuiApplication, QPalette
from PySide6.QtWidgets import QApplication, QWidget, QVBoxLayout, QLabel


# 深色/浅色主题下各自的强调色（标题色条与标题文字）
DARK_ACCENTS = {
    "info": "#5B9BD5",
    "success": "#3DBE7A",
    "warn": "#E0A83C",
    "error": "#E05A5A",
}
LIGHT_ACCENTS = {
    "info": "#1565C0",
    "success": "#1E7B45",
    "warn": "#B45309",
    "error": "#C0392B",
}


def _is_dark_palette():
    try:
        return QApplication.palette().color(QPalette.Window).lightness() < 128
    except Exception:
        return False


class ToastPopup(QWidget):
    """单条通知：卡片 + 左侧级别色条，鼠标点击可聚焦主窗口并关闭。

    dark=True 使用深色卡片+浅色文字；dark=False 使用白色卡片+深色文字，
    跟随主程序当前深色/浅色主题。
    """

    def __init__(self, title, message, level="info", duration=6000,
                 on_click=None, on_closed=None, dark=None):
        super().__init__(
            None,
            Qt.FramelessWindowHint | Qt.Tool | Qt.WindowStaysOnTopHint
            | Qt.WindowDoesNotAcceptFocus,
        )
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WA_DeleteOnClose, True)
        self.setAttribute(Qt.WA_StyledBackground, True)
        self._on_click = on_click
        self._on_closed = on_closed
        self._closed = False
        if dark is None:
            dark = _is_dark_palette()
        accent = (DARK_ACCENTS if dark else LIGHT_ACCENTS).get(level, LIGHT_ACCENTS["info"])
        if dark:
            bg, border, msg_color = "#1F2733", "#3B4758", "#E6ECF5"
        else:
            bg, border, msg_color = "#FFFFFF", "#C9D3DF", "#2D3748"
        self.setFixedWidth(360)
        self.setStyleSheet(
            "QWidget#toastCard { background-color:%s; border:1px solid %s;"
            " border-left:4px solid %s; border-radius:7px; }" % (bg, border, accent)
        )
        self.setObjectName("toastCard")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 10, 14, 12)
        lay.setSpacing(5)
        self.lbl_title = QLabel(str(title or "提示"))
        self.lbl_title.setStyleSheet(
            "color:%s; font-weight:700; font-size:13px; background:transparent;" % accent)
        lay.addWidget(self.lbl_title)
        text = str(message or "").strip()
        if len(text) > 700:
            text = text[:700] + "…"
        self.lbl_msg = QLabel(text)
        self.lbl_msg.setWordWrap(True)
        self.lbl_msg.setTextInteractionFlags(Qt.NoTextInteraction)
        self.lbl_msg.setStyleSheet(
            "color:%s; font-size:12px; background:transparent;" % msg_color)
        lay.addWidget(self.lbl_msg)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.close)
        self._timer.start(max(1500, int(duration)))

    def mousePressEvent(self, event):
        try:
            if self._on_click is not None:
                self._on_click()
        except Exception:
            pass
        self.close()

    def closeEvent(self, event):
        if not self._closed:
            self._closed = True
            try:
                if self._on_closed is not None:
                    self._on_closed(self)
            except Exception:
                pass
        super().closeEvent(event)


class ToastManager:
    """管理右下角通知的堆叠位置，最多同时显示 max_count 条。"""

    def __init__(self, max_count=4):
        self._max = max_count
        self._items = []

    def show(self, title, message, level="info", duration=6000, on_click=None, dark=None):
        toast = ToastPopup(title, message, level=level, duration=duration,
                           on_click=on_click, on_closed=self._remove, dark=dark)
        self._items.append(toast)
        while len(self._items) > self._max:
            old = self._items.pop(0)
            try:
                old.close()
            except Exception:
                pass
        toast.show()
        toast.adjustSize()
        self._relayout()

    def _remove(self, toast):
        try:
            self._items.remove(toast)
        except ValueError:
            pass
        self._relayout()

    def _relayout(self):
        screen = QGuiApplication.primaryScreen()
        if screen is None:
            return
        geo = screen.availableGeometry()
        y = geo.bottom() - 14
        for t in reversed(self._items):
            try:
                t.adjustSize()
                h = t.height()
                w = t.width()
                t.move(geo.right() - w - 14, y - h)
                y -= h + 8
            except Exception:
                pass
