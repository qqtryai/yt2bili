# -*- coding: utf-8 -*-
"""系统托盘状态可视化：动态上下箭头、进度 tooltip、绿勾/红叉终态与菜单状态行。

设计要点：
- 完全基于现有软件图标 app.ico/app.png 用 QPainter 动态叠加徽标，不新增图片资源，
  保持 PyInstaller onefile 单 exe 结构不变。
- 单个 QTimer 驱动动画；终态图标常驻不自动恢复，重启后回到默认图标。
- 图标帧按 QIcon 缓存（16/20/24/32/48 多尺寸），避免高 DPI 下发虚和每帧重绘。
- Windows 托盘 tooltip 受 NOTIFYICONDATA.szTip[128] 限制，统一裁剪到 120 字符以内。
"""
from PySide6.QtCore import QObject, QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QBrush, QColor, QIcon, QPainter, QPen, QPixmap, QPolygonF

# 徽标配色：底图是蓝底白双箭头，因此用高对比色+白色描边与底图区分
COLOR_UPLOAD = "#C026D3"     # 洋红紫：上传 ↑（与蓝底明显区分）
COLOR_DOWNLOAD = "#F97316"   # 橙：下载 ↓
COLOR_SUCCESS = "#16A34A"    # 绿：成功 ✓
COLOR_ERROR = "#DC2626"      # 红：失败 ✕
COLOR_PARTIAL = "#EAB308"    # 黄：部分成功 !

ICON_SIZES = (16, 20, 24, 32, 48)
ANIM_FRAMES = 4
TOOLTIP_MAX = 120            # Windows szTip 上限 127 字符，留 7 字符余量


def clip_text(text, limit):
    """按字符截断长文本，超长加省略号。"""
    text = "" if text is None else str(text).replace("\r", " ").replace("\n", " ")
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    return text[:max(0, limit - 1)] + "…"


def clip_multiline(text, limit=TOOLTIP_MAX):
    """保证多行 tooltip 总字符数不超过 limit（含换行符）。"""
    lines = [str(x or "").rstrip() for x in str(text or "").splitlines()]
    lines = [x for x in lines if x]
    if not lines:
        return ""
    out = "\n".join(lines)
    if len(out) <= limit:
        return out
    # 逐行删减，优先保留最前面的行（活动/结果摘要）
    while len(out) > limit and len(lines) > 1:
        lines.pop()
        out = "\n".join(lines)
    if len(out) > limit:
        out = out[:max(0, limit - 1)] + "…"
    return out


class TrayStatusController(QObject):
    """聚合下载/上传状态，驱动托盘图标、tooltip 与右键菜单状态行。"""

    def __init__(self, tray, base_icon, base_title="YT → B站 搬运工具",
                 menu_action=None, enabled=True,
                 frame_interval_ms=250, parent=None):
        super().__init__(parent)
        self._tray = tray
        self._base_icon = base_icon if base_icon is not None else QIcon()
        self._base_title = base_title or "YT → B站 搬运工具"
        self._menu_action = menu_action
        self._enabled = bool(enabled)

        self._download = None   # {"title", "pct", "seq", "detail"}
        self._upload = None     # {"title", "pct", "stage"}
        self._terminal = None   # {"kind": success/error/partial, "text", "detail"}
        self._frame = 0
        self._last_icon_key = None
        self._last_tooltip = None
        self._last_status_line = None
        self._icon_cache = {}

        self._timer = QTimer(self)
        self._timer.setInterval(max(50, int(frame_interval_ms)))
        self._timer.timeout.connect(self._tick)
        self.render()

    # ---------- 状态上报 API ----------
    def set_download(self, title, pct=None, seq="", detail=""):
        """上报当前正在下载的视频（由下载队列快照驱动）。"""
        self._terminal = None
        self._download = {
            "title": title or "视频",
            "pct": self._norm_pct(pct),
            "seq": str(seq or ""),
            "detail": detail or "",
        }
        self.render()

    def clear_download(self):
        if self._download is not None:
            self._download = None
            self.render()

    def set_upload(self, title, pct=None, stage=""):
        """上报当前上传/投稿阶段（pct 可为 None，表示只有阶段文字）。"""
        self._terminal = None
        self._upload = {
            "title": title or "视频",
            "pct": self._norm_pct(pct),
            "stage": stage or "",
        }
        self.render()

    def clear_upload(self):
        if self._upload is not None:
            self._upload = None
            self.render()

    def mark_success(self, text, detail=""):
        self._mark_terminal("success", text, detail)

    def mark_error(self, text, detail=""):
        self._mark_terminal("error", text, detail)

    def mark_partial(self, text, detail=""):
        self._mark_terminal("partial", text, detail)

    def _mark_terminal(self, kind, text, detail=""):
        self._download = None
        self._upload = None
        self._terminal = {
            "kind": kind,
            "text": clip_text(text, 60),
            "detail": clip_text(detail, 80),
        }
        self.render()

    def set_enabled(self, on):
        """托盘动态图标开关；关闭时恢复基础图标与静态说明。"""
        self._enabled = bool(on)
        self._last_icon_key = None
        self.render()

    def is_enabled(self):
        return self._enabled

    def stop(self):
        """退出前停止定时器，避免与托盘销毁竞争。"""
        try:
            self._timer.stop()
        except Exception:
            pass

    # ---------- 供测试/界面读取 ----------
    def current_mode(self):
        if not self._enabled:
            return "idle"
        if self._download and self._upload:
            return "both"
        if self._download:
            return "down"
        if self._upload:
            return "up"
        if self._terminal:
            return self._terminal["kind"]
        return "idle"

    def tooltip_text(self):
        if not self._enabled:
            return self._base_title
        lines = []
        if self._download:
            d = self._download
            pct = "" if d["pct"] is None else (" %d%%" % d["pct"])
            seq = ("  队列 %s" % d["seq"]) if d["seq"] else ""
            lines.append("↓ 下载中 《%s》%s%s" % (clip_text(d["title"], 24), pct, seq))
        if self._upload:
            u = self._upload
            pct = "" if u["pct"] is None else (" %d%%" % u["pct"])
            stage = (" · %s" % clip_text(u["stage"], 16)) if u["stage"] else ""
            lines.append("↑ 上传中 《%s》%s%s" % (clip_text(u["title"], 24), pct, stage))
        if self._terminal:
            t = self._terminal
            mark = {"success": "✓", "error": "✕", "partial": "!"}.get(t["kind"], "")
            lines.append("%s %s" % (mark, t["text"]))
            if t["detail"]:
                lines.append(clip_text(t["detail"], 48))
        if not lines:
            lines.append("%s · 无进行中任务" % self._base_title)
        return clip_multiline("\n".join(lines), TOOLTIP_MAX)

    def status_line(self):
        """右键菜单顶部的动态状态行文本。"""
        if not self._enabled:
            return "状态：托盘动态图标已关闭"
        parts = []
        if self._download:
            d = self._download
            pct = "" if d["pct"] is None else (" %d%%" % d["pct"])
            seq = ("（%s）" % d["seq"]) if d["seq"] else ""
            parts.append("↓ 下载%s%s" % (pct, seq))
        if self._upload:
            u = self._upload
            pct = "" if u["pct"] is None else (" %d%%" % u["pct"])
            stage = (" · %s" % clip_text(u["stage"], 10)) if u["stage"] else ""
            parts.append("↑ 上传%s%s" % (pct, stage))
        if self._terminal:
            t = self._terminal
            mark = {"success": "✓", "error": "✕", "partial": "!"}.get(t["kind"], "")
            parts.append("%s %s" % (mark, clip_text(t["text"], 26)))
        if not parts:
            return "状态：空闲（无进行中任务）"
        return "状态：" + " ｜ ".join(parts)

    # ---------- 内部渲染 ----------
    @staticmethod
    def _norm_pct(pct):
        if pct is None or pct == "":
            return None
        try:
            return max(0, min(100, int(float(pct))))
        except (TypeError, ValueError):
            return None

    def _tick(self):
        """仅驱动活动状态的动画帧；终态/空闲不触发。"""
        if self._download or self._upload:
            self._frame = (self._frame + 1) % ANIM_FRAMES
            self.render()

    def render(self):
        """按当前状态刷新托盘图标、tooltip 与菜单状态行（只在内容变化时写入）。"""
        mode = self.current_mode()
        if mode in ("down", "up", "both"):
            if not self._timer.isActive():
                self._timer.start()
            icon_key = (mode, self._frame)
        elif mode in ("success", "error", "partial"):
            if self._timer.isActive():
                self._timer.stop()
            icon_key = (mode,)
        else:
            if self._timer.isActive():
                self._timer.stop()
            icon_key = ("idle",)

        if icon_key != self._last_icon_key:
            icon = self._icon_for(icon_key)
            try:
                if self._tray is not None:
                    self._tray.setIcon(icon)
            except Exception:
                pass
            self._last_icon_key = icon_key

        tip = self.tooltip_text()
        if tip != self._last_tooltip:
            try:
                if self._tray is not None:
                    self._tray.setToolTip(tip)
            except Exception:
                pass
            self._last_tooltip = tip

        line = self.status_line()
        if self._menu_action is not None and line != self._last_status_line:
            try:
                self._menu_action.setText(line)
            except Exception:
                pass
            self._last_status_line = line

    def _icon_for(self, key):
        icon = self._icon_cache.get(key)
        if icon is not None:
            return icon
        icon = QIcon()
        for size in ICON_SIZES:
            pm = self._make_pixmap(size, key)
            icon.addPixmap(pm)
        self._icon_cache[key] = icon
        return icon

    def _make_pixmap(self, size, key):
        base = self._base_icon.pixmap(size, size)
        if base.isNull():
            base = QPixmap(size, size)
            base.fill(QColor("#2563EB"))
        pm = QPixmap(base)
        painter = QPainter(pm)
        painter.setRenderHint(QPainter.Antialiasing, True)
        try:
            mode = key[0]
            frame = key[1] if len(key) > 1 else 0
            if mode == "idle":
                return pm
            if mode in ("down", "up", "both"):
                if mode == "down":
                    self._draw_badge(painter, size, 0.74, 0.74, 0.28,
                                     COLOR_DOWNLOAD, "down", frame)
                elif mode == "up":
                    self._draw_badge(painter, size, 0.74, 0.74, 0.28,
                                     COLOR_UPLOAD, "up", frame)
                else:
                    # 同时下载+上传：右下主徽标 ↑，左下次徽标 ↓，各自跳动
                    self._draw_badge(painter, size, 0.74, 0.74, 0.25,
                                     COLOR_UPLOAD, "up", frame)
                    self._draw_badge(painter, size, 0.26, 0.74, 0.22,
                                     COLOR_DOWNLOAD, "down", frame)
            else:
                color = {"success": COLOR_SUCCESS, "error": COLOR_ERROR,
                         "partial": COLOR_PARTIAL}.get(mode, COLOR_SUCCESS)
                self._draw_badge(painter, size, 0.74, 0.74, 0.28, color, mode, 0)
        finally:
            painter.end()
        return pm

    def _draw_badge(self, painter, size, cx_ratio, cy_ratio, r_ratio, color_hex, kind, frame):
        cx, cy = size * cx_ratio, size * cy_ratio
        r = size * r_ratio
        # 白色描边隔离底图，深浅任务栏都清晰
        pen_w = max(1.0, size / 16.0)
        painter.setPen(QPen(QColor("#FFFFFF"), pen_w))
        painter.setBrush(QBrush(QColor(color_hex)))
        painter.drawEllipse(QPointF(cx, cy), r, r)

        # 动画：箭头随帧上下浮动 + 亮度呼吸
        phase = (frame % ANIM_FRAMES) / float(ANIM_FRAMES)
        dy = ((0.14 - 0.28 * phase) if kind == "up" else (-0.14 + 0.28 * phase)) * r
        alpha = int(200 + 55 * (1.0 - abs(2.0 * phase - 1.0)))
        fg = QColor("#FFFFFF")
        fg.setAlpha(min(255, alpha))
        painter.setPen(_pen(fg, max(1.0, size * 0.075)))
        painter.setBrush(QBrush(fg))

        if kind in ("up", "down"):
            self._draw_arrow(painter, cx, cy + dy, r * 0.66, kind)
        elif kind == "success":
            painter.setBrush(Qt.NoBrush)
            painter.setPen(_pen(fg, max(1.4, size * 0.095)))
            painter.drawLine(QPointF(cx - 0.40 * r, cy + 0.02 * r),
                             QPointF(cx - 0.10 * r, cy + 0.32 * r))
            painter.drawLine(QPointF(cx - 0.10 * r, cy + 0.32 * r),
                             QPointF(cx + 0.44 * r, cy - 0.34 * r))
        elif kind == "error":
            painter.setBrush(Qt.NoBrush)
            painter.setPen(_pen(fg, max(1.4, size * 0.095)))
            d = 0.34 * r
            painter.drawLine(QPointF(cx - d, cy - d), QPointF(cx + d, cy + d))
            painter.drawLine(QPointF(cx + d, cy - d), QPointF(cx - d, cy + d))
        elif kind == "partial":
            painter.setPen(Qt.NoPen)
            painter.drawEllipse(QPointF(cx, cy - 0.20 * r), max(0.8, r * 0.10), max(0.8, r * 0.10))
            painter.drawRect(QRectF(cx - 0.10 * r, cy - 0.02 * r,
                                    0.20 * r, 0.52 * r))

    @staticmethod
    def _draw_arrow(painter, cx, cy, r, direction):
        """绘制实心箭头（direction: up / down）。"""
        # 以向上箭头为基准，向下时把 y 相对 cy 取反
        sgn = 1.0 if direction == "up" else -1.0
        pts = [
            (0.00, -0.95), (-0.88, -0.05), (-0.36, -0.05),
            (-0.36, 0.95), (0.36, 0.95), (0.36, -0.05), (0.88, -0.05),
        ]
        poly = QPolygonF([QPointF(cx + x * r, cy + sgn * y * r) for x, y in pts])
        painter.drawPolygon(poly)


def _pen(color, width):
    """圆头圆角实线画笔，勾/叉看起来更柔和。"""
    return QPen(color, width, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
