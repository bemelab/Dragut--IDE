# ============================================================
# Advanced IDE (ESP32-friendly)
# Version : 4.6.0 PRO FINAL (Stage 1 + Stage 2 + LOG + UI PRO + HEX PRO)
# Build   : 2026-02-20 02:30 (+03:00 Europe/Istanbul)
#
# BASE: Your v4.5.1 PRO FINAL code
# PRESERVED: All features (Serial/TCP, Upload+ACK, Counters, HEX RX/TX, Log tab, UI)
#
# ADDITIONS (NO BREAK):
#  - HEX panel: byte tooltip (hover)
#  - HEX panel: scroll-lock icon (manual lock)
#  - HEX panel: 0D (CR) and 0A (LF) colored highlight
#  - HEX panel: context menu -> Copy as HEX / Copy as ASCII
#
# IMPORTANT: No QTextEdit.append(), no rstrip() on device output.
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
    QSplitter, QMenu, QStyle, QToolButton, QToolTip
)

APP_NAME = "Advanced IDE"
VERSION = "4.6.0"
BUILD = "2026-02-20 02:30 (+03:00 Europe/Istanbul)"

ANSI_RE = re.compile(r"\x1B\[[0-?]*[ -/]*[@-~]")

# HEX parsing for copy/tooltip
HEX_TOKEN_RE = re.compile(r"\b[0-9A-Fa-f]{2}\b")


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

    # Terminal performance
    terminal_max_lines: int = 6000
    terminal_prune_lines: int = 1200  # kept (compat), QPlainTextEdit uses maxBlockCount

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
# Terminal View (QPlainTextEdit) with context menu + scroll-lock + HEX helpers
# =========================
class TerminalView(QPlainTextEdit):
    def __init__(self, color: Optional[str] = None, *, hex_view: bool = False):
        super().__init__()
        self.setReadOnly(True)
        self.setFont(QFont("Consolas", 10))
        if color:
            self.setStyleSheet(f"color: {color};")

        self._hex_view = bool(hex_view)

        # smart autoscroll (user scroll lock when scrolled up)
        self._user_scroll_lock = False
        self._track_scroll = True
        sb = self.verticalScrollBar()
        sb.valueChanged.connect(self._on_scrollbar_changed)

        # HEX tooltip needs mouse tracking
        if self._hex_view:
            self.setMouseTracking(True)

    def set_max_lines(self, n: int):
        self.document().setMaximumBlockCount(max(200, int(n)))

    def _on_scrollbar_changed(self, _v: int):
        if not self._track_scroll:
            return
        sb = self.verticalScrollBar()
        at_bottom = (sb.value() >= sb.maximum())
        self._user_scroll_lock = not at_bottom

    def smart_should_autoscroll(self, setting_autoscroll: bool) -> bool:
        return bool(setting_autoscroll) and (not self._user_scroll_lock)

    # --- HEX Tooltip (hover) ---
    def mouseMoveEvent(self, event):
        if self._hex_view:
            cursor = self.cursorForPosition(event.pos())
            cursor.select(QTextCursor.SelectionType.WordUnderCursor)
            word = cursor.selectedText().strip()

            # Accept common typo OD/OA too
            w = word.upper()
            if w == "OD":
                w = "0D"
            elif w == "OA":
                w = "0A"

            if len(w) == 2 and all(c in "0123456789ABCDEF" for c in w):
                try:
                    v = int(w, 16)
                    if v == 0x0D:
                        asc = "CR"
                    elif v == 0x0A:
                        asc = "LF"
                    elif 32 <= v <= 126:
                        asc = chr(v)
                    else:
                        asc = ""
                    tip = f"Hex: {w}\nDec: {v}\nASCII: {asc}"
                    QToolTip.showText(event.globalPos(), tip, self)
                except Exception:
                    pass

        super().mouseMoveEvent(event)

    # --- Context Menu ---
    def contextMenuEvent(self, event):
        menu = QMenu(self)

        copy_act = menu.addAction("Copy")
        select_act = menu.addAction("Select All")

        # Extra actions for HEX panels
        copy_hex_act = None
        copy_ascii_act = None
        if self._hex_view:
            menu.addSeparator()
            copy_hex_act = menu.addAction("Copy as HEX")
            copy_ascii_act = menu.addAction("Copy as ASCII")

        menu.addSeparator()
        clear_act = menu.addAction("Clear")
        save_act = menu.addAction("Save Log...")

        act = menu.exec(event.globalPos())

        if act == copy_act:
            self.copy()

        elif act == select_act:
            self.selectAll()

        elif self._hex_view and act == copy_hex_act:
            sel = self.textCursor().selectedText()
            tokens = [t.upper() for t in HEX_TOKEN_RE.findall(sel)]
            if tokens:
                QApplication.clipboard().setText(" ".join(tokens))

        elif self._hex_view and act == copy_ascii_act:
            sel = self.textCursor().selectedText()
            tokens = [t.upper() for t in HEX_TOKEN_RE.findall(sel)]
            if tokens:
                try:
                    b = bytes(int(t, 16) for t in tokens)
                    # printable ASCII only, keep non-printable as '.'
                    s = "".join(chr(x) if 32 <= x <= 126 else "." for x in b)
                    QApplication.clipboard().setText(s)
                except Exception:
                    pass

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

        number_color = QColor("#b0b0b0")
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
                "PRINT", "INPUT", "IF", "THEN", "ELSE", "FOR", "TO", "STEP", "NEXT", "GOTO", "GOSUB", "RETURN",
                "DIM", "LET", "END", "STOP", "RUN", "LIST", "NEW", "CLS", "RANDOMIZE", "AND", "OR", "NOT", "MOD",
                "PREC", "MILLIS"
            ]
            rules += [(re.compile(rf"\b{k}\b", re.IGNORECASE), self.f_keyword) for k in kw]

        elif lang == "ASM":
            rules.append((re.compile(r";.*$"), self.f_comment))
            rules.append((re.compile(r"^\s*[A-Za-z_][\w.]*\s*:"), self.f_label))
            mn = [
                "LD", "JP", "JR", "CALL", "RET", "RETI", "RETN", "PUSH", "POP",
                "ADD", "ADC", "SUB", "SBC", "AND", "OR", "XOR", "CP", "INC", "DEC",
                "BIT", "SET", "RES", "RL", "RLC", "RR", "RRC", "SLA", "SRA", "SRL",
                "IN", "OUT", "IM", "DI", "EI", "HALT", "NOP", "EX", "DJNZ"
            ]
            regs = ["A", "F", "B", "C", "D", "E", "H", "L", "AF", "BC", "DE", "HL", "IX", "IY", "SP", "PC", "I", "R"]
            directives = ["ORG", "DB", "DW", "DS", "EQU", "END", "INCLUDE", "MACRO", "ENDM"]
            rules += [(re.compile(rf"\b{m}\b", re.IGNORECASE), self.f_keyword) for m in mn]
            rules += [(re.compile(rf"\b{r}\b", re.IGNORECASE), self.f_type) for r in regs]
            rules += [(re.compile(rf"\b{d}\b", re.IGNORECASE), self.f_directive) for d in directives]

        elif lang == "C":
            rules.append((re.compile(r"//.*$"), self.f_comment))
            rules.append((re.compile(r"/\*.*\*/"), self.f_comment))
            kw = [
                "if", "else", "for", "while", "do", "switch", "case", "break", "continue", "return",
                "struct", "union", "enum", "typedef", "static", "extern", "const", "volatile", "sizeof", "goto"
            ]
            ty = [
                "void", "char", "short", "int", "long", "float", "double", "signed", "unsigned", "_Bool", "bool",
                "uint8_t", "uint16_t", "uint32_t", "uint64_t", "int8_t", "int16_t", "int32_t", "int64_t", "size_t"
            ]
            pp = ["#include", "#define", "#ifdef", "#ifndef", "#endif", "#if", "#else", "#elif", "#pragma", "#error"]
            rules += [(re.compile(rf"\b{k}\b"), self.f_keyword) for k in kw]
            rules += [(re.compile(rf"\b{t}\b"), self.f_type) for t in ty]
            rules += [(re.compile(rf"^\s*{re.escape(p)}.*$", re.MULTILINE), self.f_preproc) for p in pp]

        elif lang == "Custom":
            rules.append((re.compile(r"//.*$"), self.f_comment))
            rules.append((re.compile(r";.*$"), self.f_comment))
            rules.append((re.compile(r"#.*$"), self.f_comment))
            for k in self.custom_keywords:
                rules.append((re.compile(rf"\b{re.escape(k)}\b", re.IGNORECASE), self.f_keyword))

        return rules

    def highlightBlock(self, text):
        for pattern, form in self.rules:
            for m in pattern.finditer(text):
                self.setFormat(m.start(), m.end() - m.start(), form)


# =========================
# Config dialog
# =========================
class ConfigDialog(QDialog):
    def __init__(self, parent, settings: Settings):
        super().__init__(parent)
        self.setWindowTitle("Config / Settings")
        self.settings = settings

        layout = QFormLayout(self)

        self.send_mode = QComboBox()
        self.send_mode.addItems(["ASCII", "HEX"])
        layout.addRow("Send Mode:", self.send_mode)

        self.eol = QComboBox()
        self.eol.addItems(["None", "CR", "LF", "CRLF", "Custom"])
        layout.addRow("Line Ending:", self.eol)

        self.custom_eol = QLineEdit()
        layout.addRow("Custom EOL:", self.custom_eol)

        self.delay_enabled = QCheckBox("Enable delay between lines")
        layout.addRow(self.delay_enabled)

        self.delay_ms = QLineEdit()
        layout.addRow("Delay (ms):", self.delay_ms)

        self.ack_enabled = QCheckBox("Wait for ACK")
        layout.addRow(self.ack_enabled)

        self.ack_text = QLineEdit()
        layout.addRow("ACK Text:", self.ack_text)

        self.ack_timeout = QLineEdit()
        layout.addRow("ACK Timeout (ms):", self.ack_timeout)

        self.terminal_view = QComboBox()
        self.terminal_view.addItems(["Text", "Hex", "Both"])
        layout.addRow("Text tab view:", self.terminal_view)

        self.terminal_timestamp = QCheckBox("Timestamp")
        layout.addRow(self.terminal_timestamp)

        self.terminal_autoscroll = QCheckBox("Auto scroll")
        layout.addRow(self.terminal_autoscroll)

        self.strip_ansi = QCheckBox("Strip ANSI (remove ESC[..m codes)")
        layout.addRow(self.strip_ansi)

        self.norm_crlf = QCheckBox("Normalize CR/LF for display (recommended)")
        layout.addRow(self.norm_crlf)

        self.term_max_lines = QLineEdit()
        layout.addRow("Terminal max lines:", self.term_max_lines)

        self.term_prune_lines = QLineEdit()
        layout.addRow("Terminal prune chunk:", self.term_prune_lines)

        self.default_language = QComboBox()
        self.default_language.addItems(["BASIC", "ASM", "C", "Custom"])
        layout.addRow("Default Language:", self.default_language)

        self.custom_keywords = QLineEdit()
        layout.addRow("Custom keywords:", self.custom_keywords)

        self.esp32_toggle_dtr_rts_on_connect = QCheckBox("ESP32: Toggle DTR/RTS on connect")
        layout.addRow(self.esp32_toggle_dtr_rts_on_connect)

        self.esp32_reset_before_upload = QCheckBox("ESP32: Reset before upload")
        layout.addRow(self.esp32_reset_before_upload)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok |
            QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addRow(buttons)

        self._load_from_settings()
        self.eol.currentIndexChanged.connect(self._toggle_custom_eol)
        self._toggle_custom_eol()

    def _toggle_custom_eol(self):
        self.custom_eol.setEnabled(self.eol.currentText() == "Custom")

    def _load_from_settings(self):
        s = self.settings
        self.send_mode.setCurrentText(s.send_mode)
        self.eol.setCurrentText(s.eol)
        self.custom_eol.setText(s.custom_eol)
        self.delay_enabled.setChecked(s.delay_enabled)
        self.delay_ms.setText(str(s.delay_ms))
        self.ack_enabled.setChecked(s.ack_enabled)
        self.ack_text.setText(s.ack_text)
        self.ack_timeout.setText(str(s.ack_timeout_ms))
        self.terminal_view.setCurrentText(s.terminal_view)
        self.terminal_timestamp.setChecked(s.terminal_timestamp)
        self.terminal_autoscroll.setChecked(s.terminal_autoscroll)
        self.strip_ansi.setChecked(s.strip_ansi)
        self.norm_crlf.setChecked(s.normalize_crlf_for_display)
        self.term_max_lines.setText(str(s.terminal_max_lines))
        self.term_prune_lines.setText(str(s.terminal_prune_lines))
        self.default_language.setCurrentText(s.default_language)
        self.custom_keywords.setText(s.custom_keywords)
        self.esp32_toggle_dtr_rts_on_connect.setChecked(s.esp32_toggle_dtr_rts_on_connect)
        self.esp32_reset_before_upload.setChecked(s.esp32_reset_before_upload)

    def apply_to_settings(self):
        s = self.settings
        s.send_mode = self.send_mode.currentText()
        s.eol = self.eol.currentText()
        s.custom_eol = self.custom_eol.text()
        s.delay_enabled = self.delay_enabled.isChecked()
        s.delay_ms = int(self.delay_ms.text() or "0")
        s.ack_enabled = self.ack_enabled.isChecked()
        s.ack_text = self.ack_text.text()
        s.ack_timeout_ms = int(self.ack_timeout.text() or "1000")
        s.terminal_view = self.terminal_view.currentText()
        s.terminal_timestamp = self.terminal_timestamp.isChecked()
        s.terminal_autoscroll = self.terminal_autoscroll.isChecked()
        s.strip_ansi = self.strip_ansi.isChecked()
        s.normalize_crlf_for_display = self.norm_crlf.isChecked()
        s.terminal_max_lines = max(500, int(self.term_max_lines.text() or "6000"))
        s.terminal_prune_lines = max(100, int(self.term_prune_lines.text() or "1200"))
        s.default_language = self.default_language.currentText()
        s.custom_keywords = self.custom_keywords.text()
        s.esp32_toggle_dtr_rts_on_connect = self.esp32_toggle_dtr_rts_on_connect.isChecked()
        s.esp32_reset_before_upload = self.esp32_reset_before_upload.isChecked()
        # =========================
# Connection manager (thread-safe lock)
# =========================
class IOManager:
    def __init__(self):
        self.serial_conn: Optional[serial.Serial] = None
        self.tcp_sock: Optional[socket.socket] = None
        self._lock = threading.Lock()

    def is_connected(self) -> bool:
        if self.serial_conn and self.serial_conn.is_open:
            return True
        if self.tcp_sock:
            return True
        return False

    def connect_serial(self, port: str, baud: int) -> None:
        self.disconnect()
        self.serial_conn = serial.Serial(port, baud, timeout=0)

    def connect_tcp(self, ip: str, port: int) -> None:
        self.disconnect()
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(3.0)
        s.connect((ip, port))
        s.setblocking(False)
        self.tcp_sock = s

    def disconnect(self) -> None:
        with self._lock:
            if self.serial_conn:
                try:
                    self.serial_conn.close()
                except Exception:
                    pass
                self.serial_conn = None
            if self.tcp_sock:
                try:
                    self.tcp_sock.close()
                except Exception:
                    pass
                self.tcp_sock = None

    def write(self, data: bytes) -> None:
        with self._lock:
            if self.serial_conn and self.serial_conn.is_open:
                self.serial_conn.write(data)
                return
            if self.tcp_sock:
                self.tcp_sock.sendall(data)
                return
        raise RuntimeError("Not connected")

    def read_nonblocking(self, max_bytes: int = 4096) -> bytes:
        with self._lock:
            if self.serial_conn and self.serial_conn.is_open:
                try:
                    return self.serial_conn.read(max_bytes)
                except Exception:
                    return b""
            if self.tcp_sock:
                try:
                    return self.tcp_sock.recv(max_bytes)
                except BlockingIOError:
                    return b""
                except Exception:
                    return b""
        return b""


# =========================
# RX worker (QThread)
# =========================
class RXWorker(QThread):
    data_received = pyqtSignal(bytes)

    def __init__(self, io_mgr: IOManager):
        super().__init__()
        self.io_mgr = io_mgr
        self._stop = False
        self._paused = False

    def stop(self):
        self._stop = True

    def set_paused(self, paused: bool):
        self._paused = paused

    def run(self):
        while not self._stop:
            if not self.io_mgr.is_connected():
                time.sleep(0.05)
                continue
            if self._paused:
                time.sleep(0.02)
                continue
            data = self.io_mgr.read_nonblocking(4096)
            if data:
                self.data_received.emit(data)
            else:
                time.sleep(0.01)


# =========================
# LOG Writer (QThread)
# =========================
class LogWriter(QThread):
    def __init__(self):
        super().__init__()
        self._queue: List[str] = []
        self._lock = threading.Lock()
        self._running = False
        self._file = None  # type: ignore

    def start_logging(self, path: str):
        self._file = open(path, "a", encoding="utf-8", errors="replace")
        self._running = True
        if not self.isRunning():
            self.start()

    def stop_logging(self):
        self._running = False
        time.sleep(0.05)
        if self._file:
            try:
                self._file.flush()
                self._file.close()
            except Exception:
                pass
        self._file = None

    def log(self, line: str):
        if not self._running:
            return
        with self._lock:
            self._queue.append(line)

    def run(self):
        while True:
            if not self._running:
                time.sleep(0.05)
                continue
            with self._lock:
                if self._queue:
                    batch = self._queue[:]
                    self._queue.clear()
                else:
                    batch = []
            if batch and self._file:
                try:
                    self._file.writelines(batch)
                    self._file.flush()
                except Exception:
                    pass
            time.sleep(0.02)


# =========================
# Upload worker (QThread)
# =========================
class UploadWorker(QThread):
    progress = pyqtSignal(int, int)
    finished_ok = pyqtSignal()
    finished_fail = pyqtSignal(str)

    def __init__(self, io_mgr: IOManager, settings: Settings, lines: List[str]):
        super().__init__()
        self.io_mgr = io_mgr
        self.settings = settings
        self.lines = lines
        self._cancel = False

    def cancel(self):
        self._cancel = True

    def run(self):
        try:
            total = len(self.lines)
            if total == 0:
                self.finished_ok.emit()
                return

            ack_bytes = (self.settings.ack_text or "").encode("utf-8", errors="replace")
            timeout_s = max(0.05, self.settings.ack_timeout_ms / 1000.0)

            for i, line in enumerate(self.lines, start=1):
                if self._cancel:
                    self.finished_fail.emit("Upload cancelled")
                    return

                payload = build_payload_from_line(line, self.settings)
                self.io_mgr.write(payload)

                if self.settings.delay_enabled and self.settings.delay_ms > 0:
                    time.sleep(self.settings.delay_ms / 1000.0)

                if self.settings.ack_enabled:
                    ok = self._wait_for_ack(ack_bytes, timeout_s)
                    if not ok:
                        self.finished_fail.emit("ACK gelmedi (timeout)")
                        return

                self.progress.emit(i, total)

            self.finished_ok.emit()
        except Exception as e:
            self.finished_fail.emit(str(e))

    def _wait_for_ack(self, ack: bytes, timeout_s: float) -> bool:
        start = time.time()
        buf = b""
        max_buf = 64 * 1024
        while time.time() - start < timeout_s:
            if self._cancel:
                return False
            data = self.io_mgr.read_nonblocking(1024)
            if data:
                buf += data
                if len(buf) > max_buf:
                    buf = buf[-max_buf:]
                if ack and ack in buf:
                    return True
            time.sleep(0.01)
        return False


# =========================
# Payload helpers
# =========================
def parse_custom_char(s: str) -> bytes:
    s = (s or "").strip()
    if not s:
        return b""

    if s == r"\n":
        return b"\n"
    if s == r"\r":
        return b"\r"
    if s == r"\t":
        return b"\t"

    m = re.fullmatch(r"\\x([0-9a-fA-F]{2})", s)
    if m:
        return bytes([int(m.group(1), 16)])

    m = re.fullmatch(r"0x([0-9a-fA-F]{1,2})", s)
    if m:
        return bytes([int(m.group(1), 16)])

    if re.fullmatch(r"\d{1,3}", s):
        v = int(s)
        if 0 <= v <= 255:
            return bytes([v])

    if len(s) == 1:
        return s.encode("latin-1", errors="replace")

    raise ValueError("Custom EOL formatı geçersiz (örn: \\x1B, 27, 0x1B, ;, \\r, \\n)")


def build_payload_from_line(line: str, settings: Settings) -> bytes:
    mode = settings.send_mode
    eol = settings.eol

    if mode == "ASCII":
        payload = line.encode("utf-8", errors="replace")
    else:
        t = line.strip().replace("\n", " ").replace("\r", " ")
        t = re.sub(r"\s+", " ", t).strip()
        if not t:
            payload = b""
        else:
            if " " in t:
                parts = [p for p in t.split(" ") if p]
                payload = bytes(int(p, 16) for p in parts)
            else:
                if len(t) % 2 != 0:
                    raise ValueError("HEX uzunluğu çift olmalı (örn: 48656C6C6F)")
                payload = bytes.fromhex(t)

    if eol == "CR":
        payload += b"\r"
    elif eol == "LF":
        payload += b"\n"
    elif eol == "CRLF":
        payload += b"\r\n"
    elif eol == "Custom":
        payload += parse_custom_char(settings.custom_eol)

    return payload


def bytes_to_hex(data: bytes) -> str:
    return " ".join(f"{b:02X}" for b in data)
# =========================
# Tab wrapper (Editor)
# =========================
class EditorTab(QWidget):
    def __init__(self, settings: Settings):
        super().__init__()
        self.settings = settings
        self.file_path: Optional[str] = None
        self.language: str = settings.default_language

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        self.editor = CodeEditor()
        self.highlighter = MultiLangHighlighter(self.editor.document())
        self.apply_language(self.language)

        layout.addWidget(self.editor)

    def apply_language(self, lang: str):
        self.language = lang
        self.highlighter.set_language(lang, self.settings.custom_keywords)

    def title(self) -> str:
        if self.file_path:
            return os.path.basename(self.file_path)
        return "Untitled"

    def is_modified(self) -> bool:
        return self.editor.document().isModified()


# =========================
# Main Window
# =========================
class AdvancedIDEWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(f"{APP_NAME} v{VERSION}")
        self.resize(1300, 850)

        self.settings_mgr = SettingsManager()
        self.settings = self.settings_mgr.load()

        self.io_mgr = IOManager()
        self.upload_worker: Optional[UploadWorker] = None

        # Counters
        self.rx_total = 0
        self.tx_total = 0
        self._rx_last = 0
        self._tx_last = 0
        self.rx_kbs = 0.0
        self.tx_kbs = 0.0

        # HEX offsets
        self.hex_rx_offset = 0
        self.hex_tx_offset = 0

        # HEX scroll lock
        self.hex_scroll_locked = False

        # RX thread
        self.rx_worker = RXWorker(self.io_mgr)
        self.rx_worker.data_received.connect(self._on_rx_data)
        self.rx_worker.start()

        # LOG
        self.log_writer = LogWriter()
        self.logging_enabled = False
        self.log_file_path = ""

        self._build_ui()
        self._apply_theme()
        self._apply_terminal_limits()

        self.rate_timer = QTimer()
        self.rate_timer.timeout.connect(self._update_rates)
        self.rate_timer.start(1000)

        self._update_statusbar_full()

    # ---------- UI ----------
    def _build_ui(self):
        self.setStatusBar(QStatusBar())

        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(8, 8, 8, 8)
        root.setSpacing(8)

        # Splitter
        self.main_split = QSplitter(Qt.Orientation.Vertical)
        root.addWidget(self.main_split, 1)

        # Editor tabs
        self.tabs = QTabWidget()
        self.tabs.setTabsClosable(True)
        self.tabs.tabCloseRequested.connect(self._close_tab_index)
        self.main_split.addWidget(self.tabs)

        # Bottom container
        bottom = QWidget()
        bottom_layout = QVBoxLayout(bottom)
        bottom_layout.setContentsMargins(0, 0, 0, 0)
        bottom_layout.setSpacing(8)

        # Terminal Tabs
        self.term_tabs = QTabWidget()

        # TEXT
        self.terminal_text = TerminalView()
        self.term_tabs.addTab(self.terminal_text, "Text")

        # HEX
        hex_container = QWidget()
        hex_outer = QVBoxLayout(hex_container)
        hex_outer.setContentsMargins(0, 0, 0, 0)
        hex_outer.setSpacing(4)

        # HEX controls (scroll lock)
        hex_controls = QHBoxLayout()
        hex_controls.setSpacing(6)

        self.hex_scroll_btn = QToolButton()
        self.hex_scroll_btn.setText("🔒")
        self.hex_scroll_btn.setCheckable(True)
        self.hex_scroll_btn.setToolTip("Scroll Lock")
        self.hex_scroll_btn.clicked.connect(self._toggle_hex_scroll)
        hex_controls.addWidget(self.hex_scroll_btn)

        hex_controls.addStretch(1)
        hex_outer.addLayout(hex_controls)

        # HEX views (RX / TX)
        hex_layout = QHBoxLayout()
        hex_layout.setContentsMargins(0, 0, 0, 0)
        hex_layout.setSpacing(8)

        self.hex_rx = TerminalView("#98c379", hex_view=True)
        self.hex_tx = TerminalView("#d19a66", hex_view=True)

        hex_layout.addWidget(self.hex_rx, 1)
        hex_layout.addWidget(self.hex_tx, 1)

        hex_outer.addLayout(hex_layout)

        self.term_tabs.addTab(hex_container, "HEX")

        # LOG
        self.log_container = QWidget()
        log_layout = QVBoxLayout(self.log_container)
        log_layout.setContentsMargins(0, 0, 0, 0)

        log_controls = QHBoxLayout()
        self.log_start_btn = QPushButton("Start Logging")
        self.log_start_btn.clicked.connect(self._toggle_logging)
        log_controls.addWidget(self.log_start_btn)

        self.log_ts_cb = QCheckBox("Timestamp")
        self.log_ts_cb.setChecked(True)
        log_controls.addWidget(self.log_ts_cb)

        self.log_select_btn = QPushButton("Select File")
        self.log_select_btn.clicked.connect(self._select_log_file)
        log_controls.addWidget(self.log_select_btn)

        self.log_file_label = QLabel("No file selected")
        log_controls.addWidget(self.log_file_label)

        log_controls.addStretch(1)
        log_layout.addLayout(log_controls)

        self.log_view = TerminalView()
        log_layout.addWidget(self.log_view, 1)

        self.term_tabs.addTab(self.log_container, "Log")

        bottom_layout.addWidget(self.term_tabs, 1)
        self.main_split.addWidget(bottom)

        self._new_tab()

    # ---------- HEX Scroll ----------
    def _toggle_hex_scroll(self):
        self.hex_scroll_locked = self.hex_scroll_btn.isChecked()
        if self.hex_scroll_locked:
            self.hex_scroll_btn.setText("🔓")
        else:
            self.hex_scroll_btn.setText("🔒")
            # ============================================================
# PART 5/5 FINAL OVERRIDES (NO BREAK)
#  - TerminalView: hex_view + byte tooltip
#  - AdvancedIDEWindow: full UI + all features + HEX colors + scroll lock
# ============================================================

from PyQt6.QtGui import QTextCharFormat
from PyQt6.QtWidgets import QToolTip


# =========================
# Terminal View OVERRIDE
#  - QPlainTextEdit
#  - Context menu
#  - Smart autoscroll
#  - HEX tooltip (byte info)
# =========================
class TerminalView(QPlainTextEdit):
    def __init__(self, color: Optional[str] = None, hex_view: bool = False):
        super().__init__()
        self.setReadOnly(True)
        self.setFont(QFont("Consolas", 10))
        self._hex_view = bool(hex_view)

        # base text color via stylesheet (keeps RX green / TX orange)
        if color:
            self.setStyleSheet(f"color: {color};")

        self._user_scroll_lock = False
        self._track_scroll = True

        sb = self.verticalScrollBar()
        sb.valueChanged.connect(self._on_scrollbar_changed)

        self.setMouseTracking(True)

    def set_max_lines(self, n: int):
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

    def mouseMoveEvent(self, event):
        # HEX panel byte tooltip
        if self._hex_view:
            try:
                cur = self.cursorForPosition(event.pos())
                cur.select(QTextCursor.SelectionType.LineUnderCursor)
                line = cur.selectedText()

                # find column index in line
                col = self.cursorForPosition(event.pos()).positionInBlock()

                # match all byte tokens and choose the one under cursor
                matches = list(re.finditer(r"\b[0-9A-Fa-f]{2}\b", line))
                chosen = None
                for m in matches:
                    if m.start() <= col <= m.end():
                        chosen = m.group(0).upper()
                        break

                if chosen:
                    v = int(chosen, 16)
                    ch = chr(v) if 32 <= v <= 126 else "."
                    tip = f"0x{chosen}  ({v})  ASCII: {ch}"
                    QToolTip.showText(event.globalPos(), tip, self)
                else:
                    QToolTip.hideText()
            except Exception:
                QToolTip.hideText()

        super().mouseMoveEvent(event)


# =========================
# Main Window OVERRIDE (FULL, NO FEATURE LOSS)
#  - keeps Serial/TCP, Upload+ACK, Counters, HEX RX/TX, LOG, UI PRO
#  - adds:
#     * HEX scroll lock icon button
#     * HEX 0D / 0A colored bytes
#     * Better equal heights
# =========================
class AdvancedIDEWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(f"{APP_NAME} v{VERSION}")
        self.resize(1300, 850)

        self.settings_mgr = SettingsManager()
        self.settings = self.settings_mgr.load()
        self.config_dirty = False

        self.io_mgr = IOManager()
        self.upload_worker: Optional[UploadWorker] = None

        # Counters + rates
        self.rx_total = 0
        self.tx_total = 0
        self._rx_last = 0
        self._tx_last = 0
        self.rx_kbs = 0.0
        self.tx_kbs = 0.0

        # HEX offsets
        self.hex_rx_offset = 0
        self.hex_tx_offset = 0

        # HEX scroll lock
        self.hex_scroll_locked = False

        # RX thread
        self.rx_worker = RXWorker(self.io_mgr)
        self.rx_worker.data_received.connect(self._on_rx_data)
        self.rx_worker.start()

        # LOG
        self.log_writer = LogWriter()
        self.logging_enabled = False
        self.log_file_path = ""

        self._build_ui()
        self._apply_theme()
        self._apply_terminal_limits()

        # Rate timer
        self.rate_timer = QTimer()
        self.rate_timer.timeout.connect(self._update_rates)
        self.rate_timer.start(1000)

        self._update_statusbar_full()

    # ---------- UI ----------
    def _build_ui(self):
        self.setStatusBar(QStatusBar())

        # Menus
        mb = self.menuBar()
        file_menu = mb.addMenu("File")
        cfg_menu = mb.addMenu("Config")
        tools_menu = mb.addMenu("Tools")
        help_menu = mb.addMenu("Help")

        act_new = QAction("New Tab", self)
        act_new.setShortcut("Ctrl+N")
        act_new.triggered.connect(self._new_tab)
        file_menu.addAction(act_new)

        act_open = QAction("Open", self)
        act_open.setShortcut("Ctrl+O")
        act_open.triggered.connect(self._open_file)
        file_menu.addAction(act_open)

        act_save = QAction("Save", self)
        act_save.setShortcut("Ctrl+S")
        act_save.triggered.connect(self._save_file)
        file_menu.addAction(act_save)

        act_save_as = QAction("Save As", self)
        act_save_as.setShortcut("Ctrl+Shift+S")
        act_save_as.triggered.connect(self._save_as_file)
        file_menu.addAction(act_save_as)

        act_close_tab = QAction("Close Tab", self)
        act_close_tab.setShortcut("Ctrl+W")
        act_close_tab.triggered.connect(self._close_current_tab)
        file_menu.addAction(act_close_tab)

        act_settings = QAction("Settings", self)
        act_settings.triggered.connect(self._open_config)
        cfg_menu.addAction(act_settings)

        act_upload = QAction("Upload Editor", self)
        act_upload.setShortcut("Ctrl+U")
        act_upload.triggered.connect(self._upload_editor)
        tools_menu.addAction(act_upload)

        act_cancel_upload = QAction("Cancel Upload", self)
        act_cancel_upload.triggered.connect(self._cancel_upload)
        tools_menu.addAction(act_cancel_upload)

        act_reset_counters = QAction("Reset RX/TX counters", self)
        act_reset_counters.triggered.connect(self._reset_counters)
        tools_menu.addAction(act_reset_counters)

        act_about = QAction("About", self)
        act_about.triggered.connect(self._about)
        help_menu.addAction(act_about)

        # Central layout
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(8, 8, 8, 8)
        root.setSpacing(8)

        # Top bar
        top = QHBoxLayout()
        top.setContentsMargins(4, 4, 4, 4)
        top.setSpacing(6)

        top.addWidget(QLabel("Monitor Mode"))
        self.mode_combo = QComboBox()
        self.mode_combo.addItems(["Serial", "TCP"])
        self.mode_combo.setCurrentText(self.settings.default_mode)
        self.mode_combo.currentIndexChanged.connect(self._update_mode_ui)
        top.addWidget(self.mode_combo)

        top.addWidget(QLabel("View Mode"))
        self.view_combo = QComboBox()
        self.view_combo.addItems(["Text", "Hex", "Both"])
        self.view_combo.setCurrentText(self.settings.terminal_view)
        self.view_combo.currentIndexChanged.connect(self._view_mode_changed)
        top.addWidget(self.view_combo)

        top.addWidget(QLabel("Port"))
        self.port_combo = QComboBox()
        self._refresh_ports()
        top.addWidget(self.port_combo)

        self.refresh_btn = QToolButton()
        self.refresh_btn.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_BrowserReload))
        self.refresh_btn.setToolTip("Refresh ports")
        self.refresh_btn.setFixedSize(28, 28)
        self.refresh_btn.clicked.connect(self._refresh_ports)
        top.addWidget(self.refresh_btn)

        top.addWidget(QLabel("Baud rate"))
        self.baud_combo = QComboBox()
        self.baud_combo.addItems(["9600", "19200", "38400", "57600", "115200", "230400", "460800", "921600"])
        self.baud_combo.setCurrentText(str(self.settings.default_baud))
        top.addWidget(self.baud_combo)

        top.addWidget(QLabel("Line ending"))
        self.eol_combo_quick = QComboBox()
        self.eol_combo_quick.addItems(["None", "CR", "LF", "CRLF", "Custom"])
        self.eol_combo_quick.setCurrentText(self.settings.eol)
        self.eol_combo_quick.currentIndexChanged.connect(self._quick_eol_changed)
        top.addWidget(self.eol_combo_quick)

        self.ip_input = QLineEdit(self.settings.default_tcp_ip)
        self.ip_input.setPlaceholderText("IP")
        top.addWidget(self.ip_input)

        self.tcp_port_input = QLineEdit(str(self.settings.default_tcp_port))
        self.tcp_port_input.setPlaceholderText("Port")
        top.addWidget(self.tcp_port_input)

        self.connect_btn = QPushButton("Start Monitoring")
        self.connect_btn.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_MediaPlay))
        self.connect_btn.clicked.connect(self._toggle_connect)
        top.addWidget(self.connect_btn)

        self.upload_btn = QPushButton("Upload")
        self.upload_btn.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_ArrowUp))
        self.upload_btn.clicked.connect(self._upload_editor)
        top.addWidget(self.upload_btn)

        top.addWidget(self._vsep())

        top.addWidget(QLabel("Lang"))
        self.lang_combo = QComboBox()
        self.lang_combo.addItems(["BASIC", "ASM", "C", "Custom"])
        self.lang_combo.setCurrentText(self.settings.default_language)
        self.lang_combo.currentIndexChanged.connect(self._apply_language_to_current_tab)
        top.addWidget(self.lang_combo)

        self.btn_cfg = QToolButton()
        self.btn_cfg.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_FileDialogDetailedView))
        self.btn_cfg.setToolTip("Settings")
        self.btn_cfg.clicked.connect(self._open_config)
        top.addWidget(self.btn_cfg)

        self.btn_info = QToolButton()
        self.btn_info.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_MessageBoxInformation))
        self.btn_info.setToolTip("About")
        self.btn_info.clicked.connect(self._about)
        top.addWidget(self.btn_info)

        top.addStretch(1)
        root.addLayout(top)

        # Splitter
        self.main_split = QSplitter(Qt.Orientation.Vertical)
        root.addWidget(self.main_split, 1)

        # Editor tabs
        self.tabs = QTabWidget()
        self.tabs.setTabsClosable(True)
        self.tabs.tabCloseRequested.connect(self._close_tab_index)
        self.tabs.currentChanged.connect(self._tab_changed)
        self.main_split.addWidget(self.tabs)

        # Bottom panel
        bottom = QWidget()
        bottom_layout = QVBoxLayout(bottom)
        bottom_layout.setContentsMargins(0, 0, 0, 0)
        bottom_layout.setSpacing(8)

        # Command row
        cmd_row = QHBoxLayout()
        cmd_row.setSpacing(6)
        cmd_row.addWidget(QLabel(">"))
        self.cmd_input = QLineEdit()
        self.cmd_input.setPlaceholderText("Komut yaz (Enter = gönder)")
        self.cmd_input.returnPressed.connect(self._send_terminal_line)
        cmd_row.addWidget(self.cmd_input, 1)

        self.cmd_send_btn = QPushButton("Send")
        self.cmd_send_btn.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_ArrowForward))
        self.cmd_send_btn.clicked.connect(self._send_terminal_line)
        cmd_row.addWidget(self.cmd_send_btn)
        bottom_layout.addLayout(cmd_row)

        # Terminal tabs
        self.term_tabs = QTabWidget()

        # TEXT
        self.terminal_text = TerminalView()
        self.term_tabs.addTab(self.terminal_text, "Text")

        # HEX (with scroll lock icon)
        hex_container = QWidget()
        hex_outer = QVBoxLayout(hex_container)
        hex_outer.setContentsMargins(0, 0, 0, 0)
        hex_outer.setSpacing(4)

        hex_controls = QHBoxLayout()
        hex_controls.setSpacing(6)

        self.hex_scroll_btn = QToolButton()
        self.hex_scroll_btn.setCheckable(True)
        self.hex_scroll_btn.setChecked(False)
        self.hex_scroll_btn.setText("🔒")
        self.hex_scroll_btn.setToolTip("HEX Scroll Lock")
        self.hex_scroll_btn.clicked.connect(self._toggle_hex_scroll)
        hex_controls.addWidget(self.hex_scroll_btn)

        hex_controls.addStretch(1)
        hex_outer.addLayout(hex_controls)

        hex_layout = QHBoxLayout()
        hex_layout.setContentsMargins(0, 0, 0, 0)
        hex_layout.setSpacing(8)

        self.hex_rx = TerminalView("#98c379", hex_view=True)
        self.hex_tx = TerminalView("#d19a66", hex_view=True)

        hex_layout.addWidget(self.hex_rx, 1)
        hex_layout.addWidget(self.hex_tx, 1)
        hex_outer.addLayout(hex_layout)

        self.term_tabs.addTab(hex_container, "HEX")

        # LOG
        self.log_container = QWidget()
        log_layout = QVBoxLayout(self.log_container)
        log_layout.setContentsMargins(0, 0, 0, 0)
        log_layout.setSpacing(6)

        log_controls = QHBoxLayout()
        log_controls.setSpacing(6)

        self.log_start_btn = QPushButton("Start Logging")
        self.log_start_btn.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_DialogSaveButton))
        self.log_start_btn.clicked.connect(self._toggle_logging)
        log_controls.addWidget(self.log_start_btn)

        self.log_ts_cb = QCheckBox("Timestamp")
        self.log_ts_cb.setChecked(True)
        log_controls.addWidget(self.log_ts_cb)

        self.log_select_btn = QPushButton("Select File")
        self.log_select_btn.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_DirOpenIcon))
        self.log_select_btn.clicked.connect(self._select_log_file)
        log_controls.addWidget(self.log_select_btn)

        self.log_file_label = QLabel("No file selected")
        log_controls.addWidget(self.log_file_label)

        log_controls.addStretch(1)
        log_layout.addLayout(log_controls)

        self.log_view = TerminalView()
        log_layout.addWidget(self.log_view, 1)
        self.term_tabs.addTab(self.log_container, "Log")

        bottom_layout.addWidget(self.term_tabs, 1)

        # Progress bar
        self.progress = QProgressBar()
        self.progress.setFixedHeight(14)
        self.progress.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.progress.setFormat("0/0")
        bottom_layout.addWidget(self.progress)

        self.main_split.addWidget(bottom)
        self.main_split.setStretchFactor(0, 3)
        self.main_split.setStretchFactor(1, 2)

        # Initial editor tab
        self._new_tab()
        self._update_mode_ui()

    def _apply_theme(self):
        # Equalize heights + readable
        self.setStyleSheet("""
        QMainWindow { background: #1e1e1e; }

        QLabel { color: #ffffff; font-size: 12px; font-weight: 600; }
        QCheckBox { color: #ffffff; font-size: 12px; font-weight: 600; }
        QCheckBox::indicator { width: 14px; height: 14px; }

        QPlainTextEdit, QTextEdit {
            background: #1e1e1e;
            color: #d4d4d4;
            border: 1px solid #2d2d30;
            selection-background-color: #264f78;
        }

        QLineEdit, QComboBox {
            background: #252526;
            color: #ffffff;
            border: 1px solid #3a3a3a;
            padding: 3px 6px;
            border-radius: 2px;
            min-height: 24px;
            max-height: 24px;
        }

        QPushButton {
            background: #0078D4;
            color: #ffffff;
            border: 1px solid #1f1f1f;
            padding: 2px 8px;
            border-radius: 2px;
            font-weight: 700;
            min-height: 24px;
            max-height: 24px;
        }
        QPushButton:hover { background: #1890ff; }
        QPushButton:pressed { background: #005a9e; }

        QToolButton {
            background: #252526;
            color: #ffffff;
            border: 1px solid #3a3a3a;
            border-radius: 2px;
            padding: 2px;
            min-width: 24px;
            min-height: 24px;
            max-height: 24px;
        }
        QToolButton:hover { border: 1px solid #0078D4; }

        QMenuBar { background: #252526; color: #ffffff; font-weight: 800; }
        QMenu { background: #2d2d30; color: #ffffff; border: 1px solid #3a3a3a; font-weight: 700; }
        QMenu::item { padding: 6px 20px; }
        QMenu::item:selected { background: #0078D4; color: #ffffff; }

        QStatusBar { background: #252526; color: #ffffff; }

        QProgressBar {
            background: #252526;
            color: #ffffff;
            border: 1px solid #3a3a3a;
            border-radius: 3px;
            text-align: center;
        }
        QProgressBar::chunk { background-color: #0078D4; }

        QSplitter::handle { background: #333333; }

        QTabWidget::pane { border: 1px solid #3a3a3a; }
        QTabBar::tab {
            background: #2d2d30;
            color: #ffffff;
            padding: 6px 12px;
            border: 1px solid #3a3a3a;
            border-bottom: none;
            border-top-left-radius: 2px;
            border-top-right-radius: 2px;
            font-weight: 700;
        }
        QTabBar::tab:selected {
            background: #1e1e1e;
            border-top: 2px solid #0078D4;
        }
        """)

        self.terminal_text.setFont(QFont("Consolas", 10))
        self.hex_rx.setFont(QFont("Consolas", 9))
        self.hex_tx.setFont(QFont("Consolas", 9))
        self.log_view.setFont(QFont("Consolas", 10))

    def _apply_terminal_limits(self):
        n = max(200, int(self.settings.terminal_max_lines))
        self.terminal_text.set_max_lines(n)
        self.hex_rx.set_max_lines(n)
        self.hex_tx.set_max_lines(n)
        self.log_view.set_max_lines(n)

    def _vsep(self):
        line = QFrame()
        line.setFrameShape(QFrame.Shape.VLine)
        line.setFrameShadow(QFrame.Shadow.Sunken)
        line.setStyleSheet("color: #333333;")
        return line

    # ---------- HEX scroll lock ----------
    def _toggle_hex_scroll(self):
        self.hex_scroll_locked = self.hex_scroll_btn.isChecked()
        # icon swap
        self.hex_scroll_btn.setText("🔓" if self.hex_scroll_locked else "🔒")

    # ---------- Quick UI ----------
    def _view_mode_changed(self):
        self.settings.terminal_view = self.view_combo.currentText()
        self.settings_mgr.settings = self.settings
        self.settings_mgr.save()

    def _quick_eol_changed(self):
        self.settings.eol = self.eol_combo_quick.currentText()
        self.settings_mgr.settings = self.settings
        self.settings_mgr.save()

    # ---------- Tabs ----------
    def _new_tab(self):
        tab = EditorTab(self.settings)
        idx = self.tabs.addTab(tab, tab.title())
        self.tabs.setCurrentIndex(idx)
        tab.editor.document().modificationChanged.connect(lambda _=False: self._refresh_tab_titles())

    def _current_tab(self) -> EditorTab:
        w = self.tabs.currentWidget()
        assert isinstance(w, EditorTab)
        return w

    def _refresh_tab_titles(self):
        for i in range(self.tabs.count()):
            tab: EditorTab = self.tabs.widget(i)  # type: ignore
            title = tab.title()
            if tab.is_modified():
                title = "* " + title
            self.tabs.setTabText(i, title)

    def _close_current_tab(self):
        self._close_tab_index(self.tabs.currentIndex())

    def _close_tab_index(self, idx: int):
        if idx < 0 or idx >= self.tabs.count():
            return
        tab: EditorTab = self.tabs.widget(idx)  # type: ignore
        if tab.is_modified():
            res = QMessageBox.question(self, "Unsaved", f"{tab.title()} kaydedilmedi. Kapatılsın mı?")
            if res != QMessageBox.StandardButton.Yes:
                return
        self.tabs.removeTab(idx)
        if self.tabs.count() == 0:
            self._new_tab()

    def _tab_changed(self, _):
        tab = self._current_tab()
        self.lang_combo.blockSignals(True)
        self.lang_combo.setCurrentText(tab.language)
        self.lang_combo.blockSignals(False)

    def _apply_language_to_current_tab(self):
        tab = self._current_tab()
        tab.apply_language(self.lang_combo.currentText())
        self._update_statusbar_full()

    # ---------- File ----------
    def _open_file(self):
        path, _ = QFileDialog.getOpenFileName(self, "Open file", "", "All files (*.*)")
        if not path:
            return
        try:
            with open(path, "r", encoding="utf-8") as f:
                content = f.read()
            tab = self._current_tab()
            tab.editor.setPlainText(content)
            tab.file_path = path
            tab.editor.document().setModified(False)
            self._refresh_tab_titles()
            self._update_statusbar_full()
        except Exception as e:
            QMessageBox.critical(self, "Open error", str(e))

    def _save_file(self):
        tab = self._current_tab()
        if not tab.file_path:
            self._save_as_file()
            return
        self._save_to_path(tab.file_path)

    def _save_as_file(self):
        path, _ = QFileDialog.getSaveFileName(self, "Save as", "", "All files (*.*)")
        if not path:
            return
        tab = self._current_tab()
        tab.file_path = path
        self._save_to_path(path)

    def _save_to_path(self, path: str):
        tab = self._current_tab()
        try:
            with open(path, "w", encoding="utf-8") as f:
                f.write(tab.editor.toPlainText())
            tab.editor.document().setModified(False)
            self._refresh_tab_titles()
            self._update_statusbar_full()
        except Exception as e:
            QMessageBox.critical(self, "Save error", str(e))

    # ---------- Config ----------
    def _open_config(self):
        dlg = ConfigDialog(self, self.settings)
        if dlg.exec():
            dlg.apply_to_settings()
            self.settings_mgr.settings = self.settings
            self.settings_mgr.save()

            self.lang_combo.setCurrentText(self.settings.default_language)
            self.view_combo.setCurrentText(self.settings.terminal_view)
            self.eol_combo_quick.setCurrentText(self.settings.eol)

            for i in range(self.tabs.count()):
                tab: EditorTab = self.tabs.widget(i)  # type: ignore
                tab.apply_language(tab.language)

            self._apply_terminal_limits()
            self._update_statusbar_full()

    # ---------- Connect ----------
    def _refresh_ports(self):
        self.port_combo.clear()
        for p in serial.tools.list_ports.comports():
            self.port_combo.addItem(p.device)

    def _update_mode_ui(self):
        is_tcp = self.mode_combo.currentText() == "TCP"
        self.port_combo.setVisible(not is_tcp)
        self.baud_combo.setVisible(not is_tcp)
        self.refresh_btn.setVisible(not is_tcp)
        self.ip_input.setVisible(is_tcp)
        self.tcp_port_input.setVisible(is_tcp)

    def _toggle_connect(self):
        if self.io_mgr.is_connected():
            self._disconnect()
        else:
            self._connect()

    def _connect(self):
        mode = self.mode_combo.currentText()
        try:
            if mode == "Serial":
                port = self.port_combo.currentText()
                baud = int(self.baud_combo.currentText())
                self.io_mgr.connect_serial(port, baud)

                if self.settings.esp32_toggle_dtr_rts_on_connect:
                    self._esp32_pulse_dtr_rts()

            else:
                ip = self.ip_input.text().strip()
                port = int(self.tcp_port_input.text().strip())
                self.io_mgr.connect_tcp(ip, port)

            self.connect_btn.setText("Stop Monitoring")
            self.connect_btn.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_MediaStop))

            # persist defaults
            self.settings.default_mode = mode
            if mode == "Serial":
                self.settings.default_baud = int(self.baud_combo.currentText())
            else:
                self.settings.default_tcp_ip = self.ip_input.text().strip()
                self.settings.default_tcp_port = int(self.tcp_port_input.text().strip())

            self.settings_mgr.settings = self.settings
            self.settings_mgr.save()

            self._update_statusbar_full()
        except Exception as e:
            QMessageBox.critical(self, "Connect error", str(e))

    def _disconnect(self):
        self._cancel_upload()
        self.io_mgr.disconnect()
        self.connect_btn.setText("Start Monitoring")
        self.connect_btn.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_MediaPlay))
        self._update_statusbar_full()

    def _esp32_pulse_dtr_rts(self):
        try:
            s = self.io_mgr.serial_conn
            if not s:
                return
            s.dtr = False
            s.rts = True
            time.sleep(0.05)
            s.dtr = True
            s.rts = False
            time.sleep(0.05)
            s.dtr = False
            s.rts = False
        except Exception:
            pass

    # ---------- Stream-safe insert ----------
    def _insert_text(self, w: TerminalView, s: str, autoscroll: bool):
        w._track_scroll = False
        cur = w.textCursor()
        cur.movePosition(QTextCursor.MoveOperation.End)
        w.setTextCursor(cur)
        w.insertPlainText(s)
        w._track_scroll = True

        # respect per-widget scroll lock
        if isinstance(w, TerminalView):
            if w.smart_should_autoscroll(autoscroll):
                w.moveCursor(QTextCursor.MoveOperation.End)
        else:
            if autoscroll:
                w.moveCursor(QTextCursor.MoveOperation.End)

    # ---------- Colored HEX writer ----------
    def _write_colored_hex_line(self, w: TerminalView, line: str, autoscroll: bool):
        """
        Inserts a hex dump line but colors 0D and 0A differently.
        Keeps existing base color from stylesheet (RX green / TX orange).
        """
        # If hex scroll is locked, do not autoscroll HEX views
        if self.hex_scroll_locked and (w is self.hex_rx or w is self.hex_tx):
            autoscroll = False

        # formats
        fmt_norm = QTextCharFormat()
        fmt_norm.setForeground(QColor("#d4d4d4"))  # neutral (but base stylesheet still applies)

        fmt_0d = QTextCharFormat()
        fmt_0d.setForeground(QColor("#ff5555"))    # red

        fmt_0a = QTextCharFormat()
        fmt_0a.setForeground(QColor("#55a7ff"))    # blue

        # split line into: offset + hex bytes + ascii
        # example: "00000010  41 0D 0A 42 ...  |A..B|"
        # We'll color only the byte tokens.
        try:
            # find first double-space after offset
            # safer: locate two spaces after the offset field
            m = re.match(r"^([0-9A-Fa-f]{8}\s\s)(.*)$", line)
            if not m:
                self._insert_text(w, line, autoscroll)
                return

            head = m.group(1)
            rest = m.group(2)

            # hex part ends before "  |"
            sep = "  |"
            if sep in rest:
                hex_part, ascii_part = rest.split(sep, 1)
                ascii_part = sep + ascii_part
            else:
                hex_part, ascii_part = rest, ""

            # write head
            w._track_scroll = False
            cur = w.textCursor()
            cur.movePosition(QTextCursor.MoveOperation.End)
            w.setTextCursor(cur)
            cur.insertText(head)

            # write hex bytes with color
            # keep spaces exactly
            i = 0
            while i < len(hex_part):
                # try byte token at i
                if i + 2 <= len(hex_part) and re.fullmatch(r"[0-9A-Fa-f]{2}", hex_part[i:i+2] or ""):
                    tok = hex_part[i:i+2].upper()
                    if tok == "0D":
                        cur.insertText(tok, fmt_0d)
                    elif tok == "0A":
                        cur.insertText(tok, fmt_0a)
                    else:
                        cur.insertText(tok)
                    i += 2
                else:
                    cur.insertText(hex_part[i])
                    i += 1

            # write ascii part
            if ascii_part:
                cur.insertText(ascii_part)

            w._track_scroll = True
            if isinstance(w, TerminalView):
                if w.smart_should_autoscroll(autoscroll):
                    w.moveCursor(QTextCursor.MoveOperation.End)
        except Exception:
            self._insert_text(w, line, autoscroll)

    def _write_text_terminal(self, s: str):
        self._insert_text(self.terminal_text, s, self.settings.terminal_autoscroll)

    def _write_hex_rx(self, s: str):
        self._write_colored_hex_line(self.hex_rx, s, self.settings.terminal_autoscroll)

    def _write_hex_tx(self, s: str):
        self._write_colored_hex_line(self.hex_tx, s, self.settings.terminal_autoscroll)

    def _write_log_view(self, s: str):
        self._insert_text(self.log_view, s, True)

    # ---------- LOG controls ----------
    def _select_log_file(self):
        path, _ = QFileDialog.getSaveFileName(self, "Select Log File", "", "Text (*.txt)")
        if path:
            self.log_file_path = path
            self.log_file_label.setText(os.path.basename(path))

    def _toggle_logging(self):
        if not self.logging_enabled:
            if not self.log_file_path:
                QMessageBox.information(self, "Log", "Önce dosya seç (Select File).")
                return
            try:
                self.log_writer.start_logging(self.log_file_path)
            except Exception as e:
                QMessageBox.critical(self, "Log", f"Log açılamadı: {e}")
                return
            self.logging_enabled = True
            self.log_start_btn.setText("Stop Logging")
            self._write_text_terminal("[*] Logging started\n")
        else:
            self.log_writer.stop_logging()
            self.logging_enabled = False
            self.log_start_btn.setText("Start Logging")
            self._write_text_terminal("[*] Logging stopped\n")

    # ---------- RX (from thread) ----------
    def _on_rx_data(self, data: bytes):
        if not data:
            return

        self.rx_total += len(data)

        # HEX RX always
        hex_lines, self.hex_rx_offset = hex_dump_lines(data, self.hex_rx_offset)
        for l in hex_lines:
            self._write_hex_rx(l + "\n")

        # decoded (no rstrip)
        decoded = data.decode("utf-8", errors="replace")

        # text display normalization
        text_for_display = decoded
        if self.settings.strip_ansi:
            text_for_display = ANSI_RE.sub("", text_for_display)
        if self.settings.normalize_crlf_for_display:
            text_for_display = text_for_display.replace("\r\n", "\n").replace("\r", "\n")

        view = self.settings.terminal_view
        ts = ""
        if self.settings.terminal_timestamp:
            ts = time.strftime("[ %H:%M:%S ] ")

        if view in ("Text", "Both"):
            self._write_text_terminal(ts + text_for_display)

        if view in ("Hex", "Both"):
            self._write_text_terminal(ts + bytes_to_hex(data) + "\n")

        # LOG
        if self.logging_enabled:
            ts_full = ""
            if self.log_ts_cb.isChecked():
                ts_full = time.strftime("[ %Y-%m-%d %H:%M:%S ] ")
            log_payload = ts_full + text_for_display
            self.log_writer.log(log_payload)
            self._write_log_view(log_payload)

        self._update_statusbar_full()

    # ---------- Terminal Send ----------
    def _send_terminal_line(self):
        line = self.cmd_input.text()
        if not line:
            return
        try:
            payload = build_payload_from_line(line, self.settings)
            self.io_mgr.write(payload)
            self.tx_total += len(payload)

            self._write_text_terminal("> " + line + "\n")

            # HEX TX
            hex_lines, self.hex_tx_offset = hex_dump_lines(payload, self.hex_tx_offset)
            for l in hex_lines:
                self._write_hex_tx(l + "\n")

            self.cmd_input.clear()
            self._update_statusbar_full()
        except Exception as e:
            self._write_text_terminal(f"[!] Send error: {e}\n")

    # ---------- Upload ----------
    def _upload_editor(self):
        if not self.io_mgr.is_connected():
            QMessageBox.information(self, "Not connected", "Önce bağlan (Serial/TCP).")
            return
        if self.upload_worker and self.upload_worker.isRunning():
            QMessageBox.information(self, "Upload", "Zaten upload çalışıyor.")
            return

        if self.settings.esp32_reset_before_upload and self.io_mgr.serial_conn:
            self._esp32_pulse_dtr_rts()

        tab = self._current_tab()
        lines = tab.editor.toPlainText().splitlines()

        self.progress.setValue(0)
        self.progress.setMaximum(max(1, len(lines)))
        self.progress.setFormat(f"0/{max(1, len(lines))}")

        # Pause RX to avoid ACK contention
        self.rx_worker.set_paused(True)

        self.upload_worker = UploadWorker(self.io_mgr, self.settings, lines)
        self.upload_worker.progress.connect(self._on_upload_progress)
        self.upload_worker.finished_ok.connect(self._on_upload_done_ok)
        self.upload_worker.finished_fail.connect(self._on_upload_done_fail)
        self.upload_worker.start()

        self._write_text_terminal(f"[*] Upload started: {len(lines)} lines\n")

    def _cancel_upload(self):
        if self.upload_worker and self.upload_worker.isRunning():
            self.upload_worker.cancel()

    def _on_upload_progress(self, current: int, total: int):
        self.progress.setMaximum(max(1, total))
        self.progress.setValue(current)
        self.progress.setFormat(f"{current}/{total}")

    def _on_upload_done_ok(self):
        self.progress.setValue(self.progress.maximum())
        self._write_text_terminal("[*] Upload OK\n")
        self._finish_upload_cleanup()

    def _on_upload_done_fail(self, reason: str):
        self._write_text_terminal(f"[!] Upload FAIL: {reason}\n")
        self._finish_upload_cleanup()

    def _finish_upload_cleanup(self):
        self.rx_worker.set_paused(False)

    # ---------- Counters / Rate ----------
    def _reset_counters(self):
        self.rx_total = 0
        self.tx_total = 0
        self._rx_last = 0
        self._tx_last = 0
        self.rx_kbs = 0.0
        self.tx_kbs = 0.0
        self.hex_rx_offset = 0
        self.hex_tx_offset = 0
        self.hex_rx.clear()
        self.hex_tx.clear()
        self.log_view.clear()
        self._update_statusbar_full()

    def _update_rates(self):
        rx_delta = self.rx_total - self._rx_last
        tx_delta = self.tx_total - self._tx_last
        self._rx_last = self.rx_total
        self._tx_last = self.tx_total
        self.rx_kbs = rx_delta / 1024.0
        self.tx_kbs = tx_delta / 1024.0
        self._update_statusbar_full()

    def _conn_label(self) -> str:
        if self.io_mgr.serial_conn and self.io_mgr.serial_conn.is_open:
            return f"Serial {self.io_mgr.serial_conn.port} @ {self.io_mgr.serial_conn.baudrate}"
        if self.io_mgr.tcp_sock:
            return f"TCP {self.ip_input.text().strip()}:{self.tcp_port_input.text().strip()}"
        return "Not connected"

    def _update_statusbar_full(self):
        conn = self._conn_label()
        msg = (
            f"{conn}   |   "
            f"RX: {self.rx_total} B ({self.rx_kbs:.1f} KB/s)   "
            f"TX: {self.tx_total} B ({self.tx_kbs:.1f} KB/s)"
        )
        self.statusBar().showMessage(msg)

    # ---------- About ----------
    def _about(self):
        QMessageBox.information(
            self,
            "About",
            f"{APP_NAME} v{VERSION}\nBuild: {BUILD}\n\n"
            f"- Serial/TCP + Upload+ACK + Counters\n"
            f"- Stage 2: HEX RX/TX split + offsets\n"
            f"- HEX: 0D/0A colored + byte tooltip + scroll lock\n"
            f"- LOG: file writer + timestamp\n"
        )

    # ---------- Close ----------
    def closeEvent(self, event):
        modified = []
        for i in range(self.tabs.count()):
            tab: EditorTab = self.tabs.widget(i)  # type: ignore
            if tab.is_modified():
                modified.append(tab.title())

        if modified:
            res = QMessageBox.question(
                self, "Unsaved",
                "Kaydedilmemiş sekmeler var:\n- " + "\n- ".join(modified) + "\n\nÇıkılsın mı?"
            )
            if res != QMessageBox.StandardButton.Yes:
                event.ignore()
                return

        self._cancel_upload()

        try:
            if self.logging_enabled:
                self.log_writer.stop_logging()
        except Exception:
            pass

        try:
            self.rx_worker.stop()
            self.rx_worker.wait(300)
        except Exception:
            pass

        try:
            self.io_mgr.disconnect()
        except Exception:
            pass

        self.settings_mgr.settings = self.settings
        self.settings_mgr.save()
        super().closeEvent(event)


def main():
    app = QApplication(sys.argv)
    win = AdvancedIDEWindow()
    win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()