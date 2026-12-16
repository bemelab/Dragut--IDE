# ============================================================
# Advanced IDE (ESP32-friendly)
# Version : 4.3.0 PRO (Stage 1 + Stage 2 + PRO upgrades)
# Build   : 2026-02-19 00:00 (+03:00 Europe/Istanbul)
#
# Upgrades (NO feature removed):
#  - RX moved to dedicated QThread (GUI no longer polls every 30ms)
#  - Terminal widgets switched to QPlainTextEdit + native max block count
#  - Stream-safe writes (NO QTextEdit.append(), NO rstrip() on device output)
#  - Smart autoscroll (scroll-lock behavior if user scrolls up)
#  - Thread-safe IO lock to avoid concurrent serial/socket reads
#  - Upload ACK contention handling (RX thread pauses during upload)
#
# Existing features preserved:
#  - Tabs + editor + syntax highlight + upload + config JSON
#  - Serial + TCP
#  - Ring buffer (now native max blocks) + RX/TX counters + KB/s
#  - Terminal tabs Text | HEX with RX/TX split + offsets
#  - Context menu (copy/select/clear/save log)
#  - ESP32 DTR/RTS pulse options
# ============================================================

import sys
import os
import re
import json
import time
import socket
import threading
from dataclasses import dataclass, asdict
from typing import Optional, List, Tuple

import serial
import serial.tools.list_ports

from PyQt6.QtCore import Qt, QRect, QSize, QTimer, QThread, pyqtSignal
from PyQt6.QtGui import (
    QColor, QFont, QPainter, QTextCharFormat, QSyntaxHighlighter,
    QAction, QTextCursor
)
from PyQt6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QPlainTextEdit, QTextEdit, QPushButton, QComboBox, QLabel, QLineEdit,
    QFileDialog, QMessageBox, QCheckBox, QDialog, QFormLayout,
    QDialogButtonBox, QStatusBar, QTabWidget, QProgressBar, QFrame,
    QSplitter, QMenu
)

APP_NAME = "Advanced IDE"
VERSION = "4.3.0"
BUILD = "2026-02-19 00:00 (+03:00 Europe/Istanbul)"

ANSI_RE = re.compile(r"\x1B\[[0-?]*[ -/]*[@-~]")


# =========================
# Settings (JSON)
# =========================
def _default_config_path() -> str:
    home = os.path.expanduser("~")
    return os.path.join(home, ".advanced_ide_v4_config.json")


@dataclass
class Settings:
    # Connection defaults
    default_mode: str = "Serial"        # Serial / TCP
    default_baud: int = 115200
    default_tcp_ip: str = "127.0.0.1"
    default_tcp_port: int = 9000

    # Send/Upload
    send_mode: str = "ASCII"            # ASCII / HEX
    eol: str = "CRLF"                   # None / CR / LF / CRLF / Custom
    custom_eol: str = r"\n"             # \x1B, 27, 0x1B, ;, \r, \n, \t
    per_line_upload: bool = True
    delay_enabled: bool = False
    delay_ms: int = 2

    ack_enabled: bool = False
    ack_text: str = "OK"
    ack_timeout_ms: int = 1000

    # Terminal / Monitor
    terminal_view: str = "Text"         # Text / Hex / Both (Text tab output mode)
    terminal_timestamp: bool = False
    terminal_autoscroll: bool = True
    strip_ansi: bool = True
    normalize_crlf_for_display: bool = True  # fixes "0N=?" style visual merges

    # Terminal performance (native max blocks)
    terminal_max_lines: int = 6000
    terminal_prune_lines: int = 1200  # kept for compatibility (no longer needed)

    # ESP32 options
    esp32_toggle_dtr_rts_on_connect: bool = False
    esp32_reset_before_upload: bool = False
    esp32_reset_method: str = "DTR/RTS"

    # Editor
    default_language: str = "BASIC"     # BASIC / ASM / C / Custom
    custom_keywords: str = ""

    # UI
    theme: str = "Dark"


class SettingsManager:
    def __init__(self, path: Optional[str] = None):
        self.path = path or _default_config_path()
        self.settings = Settings()

    def load(self) -> Settings:
        if not os.path.isfile(self.path):
            return self.settings
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                data = json.load(f)
            base = asdict(Settings())
            base.update({k: v for k, v in data.items() if k in base})
            self.settings = Settings(**base)
        except Exception:
            self.settings = Settings()
        return self.settings

    def save(self) -> None:
        try:
            with open(self.path, "w", encoding="utf-8") as f:
                json.dump(asdict(self.settings), f, indent=2, ensure_ascii=False)
        except Exception:
            pass


# =========================
# HEX dump (offset + ASCII)
# =========================
def hex_dump_lines(data: bytes, offset_start: int) -> Tuple[List[str], int]:
    lines: List[str] = []
    off = offset_start
    for i in range(0, len(data), 16):
        chunk = data[i:i + 16]
        hex_part = " ".join(f"{b:02X}" for b in chunk)
        ascii_part = "".join(chr(b) if 32 <= b <= 126 else "." for b in chunk)
        lines.append(f"{off:08X}  {hex_part:<47}  |{ascii_part}|")
        off += len(chunk)
    return lines, off


# =========================
# Terminal View (QPlainTextEdit) + context menu
# =========================
class TerminalView(QPlainTextEdit):
    def __init__(self, color: Optional[str] = None):
        super().__init__()
        self.setReadOnly(True)
        self.setFont(QFont("Consolas", 10))
        if color:
            self.setStyleSheet(f"color: {color};")
        self._user_scroll_lock = False
        self._track_scroll = True

        # Scroll-lock behavior: if user scrolls up, stop autoscroll until bottom reached
        sb = self.verticalScrollBar()
        sb.valueChanged.connect(self._on_scrollbar_changed)

    def set_max_lines(self, n: int):
        # Native ring buffer: Qt prunes oldest blocks automatically
        self.document().setMaximumBlockCount(max(200, int(n)))

    def _on_scrollbar_changed(self, _v: int):
        if not self._track_scroll:
            return
        sb = self.verticalScrollBar()
        at_bottom = (sb.value() >= sb.maximum())
        self._user_scroll_lock = not at_bottom

    def smart_should_autoscroll(self, setting_autoscroll: bool) -> bool:
        return bool(setting_autoscroll) and (not self._user_scroll_lock)

    def contextMenuEvent(self, event):
        menu = QMenu(self)
        copy_act = menu.addAction("Copy")
        select_act = menu.addAction("Select All")
        menu.addSeparator()
        clear_act = menu.addAction("Clear")
        save_act = menu.addAction("Save Log...")

        act = menu.exec(event.globalPos())
        if act == copy_act:
            self.copy()
        elif act == select_act:
            self.selectAll()
        elif act == clear_act:
            self.clear()
        elif act == save_act:
            path, _ = QFileDialog.getSaveFileName(self, "Save Log", "", "Text (*.txt)")
            if path:
                try:
                    with open(path, "w", encoding="utf-8") as f:
                        f.write(self.toPlainText())
                except Exception:
                    pass


# =========================
# Editor + line numbers
# =========================
class LineNumberArea(QWidget):
    def __init__(self, editor):
        super().__init__(editor)
        self.editor = editor

    def sizeHint(self):
        return QSize(self.editor.line_number_area_width(), 0)

    def paintEvent(self, event):
        self.editor.line_number_area_paint_event(event)


class CodeEditor(QPlainTextEdit):
    def __init__(self):
        super().__init__()
        self._lineNumberArea = LineNumberArea(self)

        self.blockCountChanged.connect(self._update_line_number_area_width)
        self.updateRequest.connect(self._update_line_number_area)
        self.cursorPositionChanged.connect(self._highlight_current_line)

        self.setFont(QFont("Consolas", 11))
        self._update_line_number_area_width(0)
        self._highlight_current_line()

    def line_number_area_width(self):
        digits = len(str(max(1, self.blockCount())))
        return 12 + self.fontMetrics().horizontalAdvance("9") * digits

    def _update_line_number_area_width(self, _):
        self.setViewportMargins(self.line_number_area_width(), 0, 0, 0)

    def _update_line_number_area(self, rect, dy):
        if dy:
            self._lineNumberArea.scroll(0, dy)
        else:
            self._lineNumberArea.update(0, rect.y(), self._lineNumberArea.width(), rect.height())

    def resizeEvent(self, event):
        super().resizeEvent(event)
        cr = self.contentsRect()
        self._lineNumberArea.setGeometry(QRect(cr.left(), cr.top(), self.line_number_area_width(), cr.height()))

    def line_number_area_paint_event(self, event):
        painter = QPainter(self._lineNumberArea)
        painter.fillRect(event.rect(), QColor("#2d2d30"))

        block = self.firstVisibleBlock()
        block_number = block.blockNumber()
        top = int(self.blockBoundingGeometry(block).translated(self.contentOffset()).top())
        bottom = top + int(self.blockBoundingRect(block).height())

        number_color = QColor("#858585")
        while block.isValid() and top <= event.rect().bottom():
            if block.isVisible() and bottom >= event.rect().top():
                number = str(block_number + 1)
                painter.setPen(number_color)
                painter.drawText(
                    0, top, self._lineNumberArea.width() - 6,
                    self.fontMetrics().height(),
                    Qt.AlignmentFlag.AlignRight, number
                )
            block = block.next()
            top = bottom
            bottom = top + int(self.blockBoundingRect(block).height())
            block_number += 1

    def _highlight_current_line(self):
        if self.isReadOnly():
            self.setExtraSelections([])
            return
        sel = QTextEdit.ExtraSelection()
        sel.format.setBackground(QColor("#2a2d2e"))
        sel.format.setProperty(QTextCharFormat.Property.FullWidthSelection, True)
        sel.cursor = self.textCursor()
        sel.cursor.clearSelection()
        self.setExtraSelections([sel])


# =========================
# Syntax highlighter
# =========================
class MultiLangHighlighter(QSyntaxHighlighter):
    def __init__(self, doc):
        super().__init__(doc)
        self.lang = "BASIC"
        self.custom_keywords: List[str] = []
        self.rules = []
        self._init_formats()
        self.set_language("BASIC", "")

    def _init_formats(self):
        def fmt(color, bold=False, italic=False):
            f = QTextCharFormat()
            f.setForeground(QColor(color))
            if bold:
                f.setFontWeight(QFont.Weight.Bold)
            if italic:
                f.setFontItalic(True)
            return f

        self.f_keyword = fmt("#569cd6", bold=True)
        self.f_type = fmt("#4ec9b0", bold=True)
        self.f_number = fmt("#b5cea8")
        self.f_string = fmt("#ce9178")
        self.f_comment = fmt("#6a9955", italic=True)
        self.f_label = fmt("#c586c0", bold=True)
        self.f_directive = fmt("#dcdcaa", bold=True)
        self.f_preproc = fmt("#c8c8c8", bold=True)

    def set_language(self, lang: str, custom_keywords_text: str):
        self.lang = lang
        self.custom_keywords = self._parse_custom_keywords(custom_keywords_text)
        self.rules = self._make_rules(lang)
        self.rehighlight()

    def _parse_custom_keywords(self, s: str) -> List[str]:
        s = (s or "").strip()
        if not s:
            return []
        parts = [p.strip() for p in re.split(r"[,\s]+", s) if p.strip()]
        return parts

    def _make_rules(self, lang):
        rules = []
        rules.append((re.compile(r'"([^"\\]|\\.)*"'), self.f_string))
        rules.append((re.compile(r"'([^'\\]|\\.)*'"), self.f_string))
        rules.append((re.compile(r"\b\d+(\.\d+)?\b"), self.f_number))
        rules.append((re.compile(r"\b0x[0-9a-fA-F]+\b"), self.f_number))

        if lang == "BASIC":
            rules.append((re.compile(r"\bREM\b.*$", re.IGNORECASE), self.f_comment))
            rules.append((re.compile(r"'.*$"), self.f_comment))
            kw = [
                "PRINT","INPUT","IF","THEN","ELSE","FOR","TO","STEP","NEXT","GOTO","GOSUB","RETURN",
                "DIM","LET","END","STOP","RUN","LIST","NEW","CLS","RANDOMIZE","AND","OR","NOT","MOD",
                "PREC","MILLIS"
            ]
            rules += [(re.compile(rf"\b{k}\b", re.IGNORECASE), self.f_keyword) for k in kw]

        elif lang == "ASM":
            rules.append((re.compile(r";.*$"), self.f_comment))
            rules.append((re.compile(r"^\s*[A-Za-z_][\w.]*\s*:"), self.f_label))
            mn = [
                "LD","JP","JR","CALL","RET","RETI","RETN","PUSH","POP",
                "ADD","ADC","SUB","SBC","AND","OR","XOR","CP","INC","DEC",
                "BIT","SET","RES","RL","RLC","RR","RRC","SLA","SRA","SRL",
                "IN","OUT","IM","DI","EI","HALT","NOP","EX","DJNZ"
            ]
            regs = ["A","F","B","C","D","E","H","L","AF","BC","DE","HL","IX","IY","SP","PC","I","R"]
            directives = ["ORG","DB","DW","DS","EQU","END","INCLUDE","MACRO","ENDM"]
            rules += [(re.compile(rf"\b{m}\b", re.IGNORECASE), self.f_keyword) for m in mn]
            rules += [(re.compile(rf"\b{r}\b", re.IGNORECASE), self.f_type) for r in regs]
            rules += [(re.compile(rf"\b{d}\b", re.IGNORECASE), self.f_directive) for d in directives]

        elif lang == "C":
            rules.append((re.compile(r"//.*$"), self.f_comment))
            rules.append((re.compile(r"/\*.*\*/"), self.f_comment))
            kw = [
                "if","else","for","while","do","switch","case","break","continue","return",
                "struct","union","enum","typedef","static","extern","const","volatile","sizeof","goto"
            ]
            ty = [
                "void","char","short","int","long
