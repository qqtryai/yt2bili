# -*- coding: utf-8 -*-
"""可编辑输入框的历史输入下拉（4 处搜索框共用一套实现与存储）。

删除策略：
- 每处输入框独立保存，最多 15 条，按最近使用（MRU）排序；
- 空白不记录，超过 200 字符截断；
- 重复输入（忽略大小写/首尾空格）自动去重并提升到最前；
- 超过上限自动淘汰最旧的一条；
- 支持在输入框右键清空该处历史、在下拉项右键删除单条。
"""
import json
import os
import threading

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QComboBox, QCompleter, QMenu, QStyledItemDelegate

MAX_ITEMS = 15
MAX_LEN = 200


class _HistoryItemDelegate(QStyledItemDelegate):
    """下拉项超长时截断显示，避免长链接把下拉列表撑得过宽（悬停仍可看完整值）。"""

    def displayText(self, value, locale):
        s = str(value)
        return s if len(s) <= 90 else s[:45] + " … " + s[-42:]


class InputHistoryStore:
    """历史输入持久化：data/input_history.json，按 key 分组保存。"""

    def __init__(self, path):
        self.path = path
        self._lock = threading.Lock()
        self._data = self._load()

    def _load(self):
        try:
            if os.path.isfile(self.path):
                with open(self.path, encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    return {str(k): self._sanitize_list(v) for k, v in data.items()}
        except Exception:
            pass
        return {}

    @staticmethod
    def _sanitize_list(items):
        if not isinstance(items, list):
            return []
        out, seen = [], set()
        for item in items:
            if not isinstance(item, str):
                continue
            val = " ".join(item.strip().splitlines())[:MAX_LEN].strip()
            if not val:
                continue
            k = val.casefold()
            if k in seen:
                continue
            seen.add(k)
            out.append(val)
            if len(out) >= MAX_ITEMS:
                break
        return out

    def _save(self):
        try:
            d = os.path.dirname(self.path)
            if d:
                os.makedirs(d, exist_ok=True)
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self._data, f, ensure_ascii=False, indent=1)
            os.replace(tmp, self.path)
        except Exception:
            pass

    def get(self, key):
        with self._lock:
            return list(self._data.get(key, []))

    def record(self, key, text):
        """记录一条输入（MRU 去重、限量）；返回是否发生变化。"""
        val = " ".join(str(text or "").strip().splitlines())[:MAX_LEN].strip()
        if not val:
            return False
        with self._lock:
            cur = self._data.get(key, [])
            k = val.casefold()
            new = [x for x in cur if x.casefold() != k]
            new.insert(0, val)
            new = new[:MAX_ITEMS]
            if new == cur:
                return False
            self._data[key] = new
            self._save()
            return True

    def remove(self, key, text):
        with self._lock:
            cur = self._data.get(key, [])
            k = str(text or "").casefold()
            new = [x for x in cur if x.casefold() != k]
            if new == cur:
                return False
            self._data[key] = new
            self._save()
            return True

    def clear(self, key):
        with self._lock:
            if not self._data.get(key):
                return False
            self._data[key] = []
            self._save()
            return True


class HistoryComboBox(QComboBox):
    """像 QLineEdit 一样可自由输入，右侧 ▼ 展开最近历史输入。

    对外兼容 QLineEdit 的 text()/setText()/textChanged/placeholderText 等接口，
    因此可以直接替换原来的搜索输入框，不影响既有调用逻辑。
    """

    textChanged = Signal(str)
    editingFinished = Signal()
    returnPressed = Signal()

    def __init__(self, store, key, parent=None, initial=""):
        super().__init__(parent)
        self._store = store
        self._key = key
        self.setEditable(True)
        self.setInsertPolicy(QComboBox.NoInsert)
        self.setDuplicatesEnabled(False)
        le = self.lineEdit()
        le.setContextMenuPolicy(Qt.CustomContextMenu)
        le.customContextMenuRequested.connect(self._show_line_menu)
        le.textChanged.connect(self.textChanged)
        le.editingFinished.connect(self._on_editing_finished)
        le.returnPressed.connect(self.returnPressed)
        self.view().setContextMenuPolicy(Qt.CustomContextMenu)
        self.view().customContextMenuRequested.connect(self._show_view_menu)
        self.view().setItemDelegate(_HistoryItemDelegate(self.view()))
        self.activated.connect(self._on_activated)
        comp = self.completer()
        if comp is not None:
            comp.setCaseSensitivity(Qt.CaseInsensitive)
            comp.setFilterMode(Qt.MatchContains)
            comp.setCompletionMode(QCompleter.PopupCompletion)
        self._reload()
        self.setText(initial)

    # ---- QLineEdit 兼容接口 ----
    def text(self):
        return self.currentText()

    def setText(self, text):
        self.setCurrentText(str(text or ""))

    def setPlaceholderText(self, text):
        self.lineEdit().setPlaceholderText(text)

    def setClearButtonEnabled(self, on):
        self.lineEdit().setClearButtonEnabled(on)

    def setToolTip(self, text):
        super().setToolTip(text)
        self.lineEdit().setToolTip(text)

    def showPopup(self):
        try:
            self.view().setMinimumWidth(max(self.width(), 260))
        except Exception:
            pass
        super().showPopup()

    # ---- 历史记录 ----
    def _reload(self, keep_text=True):
        cur = self.currentText() if keep_text else ""
        self.blockSignals(True)
        try:
            self.clear()
            for item in self._store.get(self._key):
                self.addItem(item)
                self.setItemData(self.count() - 1, item, Qt.ToolTipRole)
            self.setCurrentText(cur)
        finally:
            self.blockSignals(False)

    def commit(self):
        """把当前输入写入历史（空值忽略），刷新下拉顺序。"""
        text = self.text()
        if self._store.record(self._key, text):
            self._reload()
        return text

    def _on_activated(self, *_args):
        self.commit()

    def _on_editing_finished(self):
        self.commit()
        self.editingFinished.emit()

    def _show_line_menu(self, pos):
        le = self.lineEdit()
        menu = le.createStandardContextMenu()
        n = len(self._store.get(self._key))
        menu.addSeparator()
        act_clear = menu.addAction("清空该输入框的历史（%d 条）" % n)
        act_clear.triggered.connect(self._clear_history)
        menu.exec(le.mapToGlobal(pos))

    def _show_view_menu(self, pos):
        idx = self.view().indexAt(pos)
        if not idx.isValid():
            return
        text = self.itemText(idx.row())
        menu = QMenu(self)
        act_del = menu.addAction("删除此条历史")
        act_del.triggered.connect(lambda: self._delete_history(text))
        menu.addSeparator()
        act_clear = menu.addAction("清空该输入框的全部历史")
        act_clear.triggered.connect(self._clear_history)
        menu.exec(self.view().viewport().mapToGlobal(pos))

    def _delete_history(self, text):
        if self._store.remove(self._key, text):
            self._reload()

    def _clear_history(self):
        if self._store.clear(self._key):
            self._reload()
