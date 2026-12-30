# Project: Dragut IDE
# Programmer: bemelab
# First Git commit: 2026-02-16 16:44:08 UTC+03:00 (63c6d44)


import sys
import os
import re
import json
import time
import socket
import threading
import queue
from dataclasses import dataclass, asdict
from typing import Optional, List, Tuple

import serial
import serial.tools.list_ports

from PyQt6.QtCore import QTimer, Qt, QRect, QSize, QThread, pyqtSignal
from PyQt6.QtGui import (
    QLinearGradient, QPixmap, QColor, QFont, QPainter,
    QTextCharFormat, QSyntaxHighlighter, QAction, QTextCursor
)
from PyQt6.QtWidgets import (
    QGraphicsBlurEffect, QSplashScreen,
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QPlainTextEdit, QTextEdit, QPushButton, QComboBox, QLabel, QLineEdit,
    QFileDialog, QMessageBox, QCheckBox, QDialog, QFormLayout,
    QDialogButtonBox, QStatusBar, QTabWidget, QProgressBar, QFrame,
    QSplitter, QMenu, QStyle, QToolButton
)

import codecs
from dataclasses import replace
from PyQt6.QtCore import QSaveFile, QIODevice

APP_NAME = "Dragut IDE"
VERSION = "4.6.0"
RATES = (9600, 19200, 38400, 57600, 115200, 230400, 460800, 921600)
BUILD = "DISASM 1"
from protocol1 import Transfer, read_key
from themes import THEMES, stylesheet
from PyQt6.QtGui import QActionGroup
from PyQt6.QtWidgets import QListWidget


def save_utf8(path, text):
    target = QSaveFile(str(path))
    data = text.encode("utf-8")
    if not target.open(QIODevice.OpenModeFlag.WriteOnly):
        raise OSError(target.errorString())
    if target.write(data) != len(data) or not target.commit():
        raise OSError(target.errorString())


ANSI_RE = re.compile(r"\x1B\[[0-?]*[ -/]*[@-~]")


# =========================
# Settings (JSON)
# =========================
def _default_config_path() -> str:
    return os.path.join(os.path.expanduser("~"), ".advanced_ide_v4_config.json")


@dataclass
class Settings:
    auto_status: bool = True
    default_mode: str        = "Serial"
    last_port: str = ""
    default_baud: int        = 115200
    auto_baud: bool = True
    save_baud: bool = False
    default_tcp_ip: str      = "127.0.0.1"
    default_tcp_port: int    = 9000
    send_mode: str           = "ASCII"
    eol: str                 = "CRLF"
    custom_eol: str          = r"\n"
    terminal_view: str       = "Text"
    terminal_timestamp: bool = False
    terminal_autoscroll: bool= True
    strip_ansi: bool         = True
    normalize_crlf_for_display: bool = True
    terminal_max_lines: int  = 6000
    terminal_prune_lines: int= 1200
    esp32_reset_on_monitor_start: bool    = True
    default_language: str    = "BASIC"
    custom_keywords: str     = ""
    theme: str               = "Midnight"


class SettingsManager:
    def __init__(self, path: Optional[str] = None):
        self.path = path or _default_config_path()
        self._other = {}
        self.settings = Settings()

    def load(self) -> Settings:
        if not os.path.isfile(self.path):
            return self.settings
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                data = json.load(f)
            base = asdict(Settings())
            self._other = {k: v for k, v in data.items() if k not in base}
            base.update({k: v for k, v in data.items()
                         if k in base and type(v) is type(base[k])})
            self.settings = Settings(**base)
            if self.settings.theme not in THEMES:
                self.settings.theme = "Midnight"
            self.settings.terminal_max_lines = min(1000000, max(500, self.settings.terminal_max_lines))
        except Exception:
            self.settings = Settings()
        return self.settings

    def save(self) -> None:
        try:
            save_utf8(self.path, json.dumps({**self._other, **asdict(self.settings)}, indent=2, ensure_ascii=False))
        except OSError as exc:
            QMessageBox.warning(None, "Settings", str(exc))


# =========================
# HEX dump
# =========================
def hex_dump_lines(data: bytes, offset_start: int) -> Tuple[List[str], int]:
    lines: List[str] = []
    off = offset_start
    for i in range(0, len(data), 16):
        chunk = data[i:i + 16]
        hex_part  = " ".join(f"{b:02X}" for b in chunk)
        ascii_part = "".join(chr(b) if 32 <= b <= 126 else "." for b in chunk)
        lines.append(f"{off:08X}  {hex_part:<47}  |{ascii_part}|")
        off += len(chunk)
    return lines, off


# =========================
# TerminalView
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
        self.verticalScrollBar().valueChanged.connect(self._on_scrollbar_changed)

    def set_max_lines(self, n: int):
        self.document().setMaximumBlockCount(max(200, int(n)))

    def _on_scrollbar_changed(self, _v: int):
        if not self._track_scroll:
            return
        sb = self.verticalScrollBar()
        self._user_scroll_lock = (sb.value() < sb.maximum())

    def smart_should_autoscroll(self, setting_autoscroll: bool) -> bool:
        return bool(setting_autoscroll) and (not self._user_scroll_lock)

    def contextMenuEvent(self, event):
        menu = QMenu(self)
        copy_act   = menu.addAction("Copy")
        select_act = menu.addAction("Select All")
        menu.addSeparator()
        clear_act  = menu.addAction("Clear")
        save_act   = menu.addAction("Save Log...")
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
        self.colors = THEMES["Midnight"]
        self._lineNumberArea = LineNumberArea(self)
        self.blockCountChanged.connect(self._update_line_number_area_width)
        self.updateRequest.connect(self._update_line_number_area)
        self.cursorPositionChanged.connect(self._highlight_current_line)
        self.setFont(QFont("Consolas", 12))
        self._update_line_number_area_width(0)
        self._highlight_current_line()

    def line_number_area_width(self):
        digits = len(str(max(1, self.blockCount())))
        return 22 + self.fontMetrics().horizontalAdvance("9") * digits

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
        painter.fillRect(event.rect(), QColor(self.colors["panel"]))
        block = self.firstVisibleBlock()
        block_number = block.blockNumber()
        top    = int(self.blockBoundingGeometry(block).translated(self.contentOffset()).top())
        bottom = top + int(self.blockBoundingRect(block).height())
        while block.isValid() and top <= event.rect().bottom():
            if block.isVisible() and bottom >= event.rect().top():
                painter.setPen(QColor(self.colors["muted"]))
                painter.drawText(0, top, self._lineNumberArea.width() - 6,
                                 self.fontMetrics().height(),
                                 Qt.AlignmentFlag.AlignRight, str(block_number + 1))
            block = block.next()
            top   = bottom
            bottom = top + int(self.blockBoundingRect(block).height())
            block_number += 1

    def _highlight_current_line(self):
        if self.isReadOnly():
            self.setExtraSelections([])
            return
        sel = QTextEdit.ExtraSelection()
        sel.format.setBackground(QColor(self.colors["active"]))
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

    def _init_formats(self, colors=None):
        colors = colors or THEMES["Midnight"]
        def fmt(color, bold=False, italic=False):
            f = QTextCharFormat()
            f.setForeground(QColor(color))
            if bold:   f.setFontWeight(QFont.Weight.Bold)
            if italic: f.setFontItalic(True)
            return f
        self.f_keyword   = fmt(colors["keyword"], bold=True)
        self.f_type      = fmt(colors["accent"], bold=True)
        self.f_number    = fmt(colors["number"])
        self.f_string    = fmt(colors["string"])
        self.f_comment   = fmt(colors["comment"], italic=True)
        self.f_label     = fmt(colors["keyword"], bold=True)
        self.f_directive = fmt(colors["number"], bold=True)
        self.f_preproc   = fmt(colors["muted"], bold=True)

    def set_language(self, lang: str, custom_keywords_text: str):
        self.lang = lang
        self.custom_keywords = [p.strip() for p in re.split(r"[,\s]+", (custom_keywords_text or "").strip()) if p.strip()]
        self.rules = self._make_rules(lang)
        self.rehighlight()

    def _make_rules(self, lang):
        rules = [
            (re.compile(r'"([^"\\]|\\.)*"'), self.f_string),
            (re.compile(r"'([^'\\]|\\.)*'"), self.f_string),
            (re.compile(r"\b\d+(\.\d+)?\b"),  self.f_number),
            (re.compile(r"\b0x[0-9a-fA-F]+\b"), self.f_number),
        ]
        if lang == "BASIC":
            rules.append((re.compile(r"\bREM\b.*$", re.IGNORECASE), self.f_comment))
            rules.append((re.compile(r"'.*$"), self.f_comment))
            for k in ["PRINT","INPUT","IF","THEN","ELSE","FOR","TO","STEP","NEXT",
                      "GOTO","GOSUB","RETURN","DIM","LET","END","STOP","RUN","LIST",
                      "NEW","CLS","RANDOMIZE","AND","OR","NOT","MOD","XOR","PREC",
                      "WHILE","WEND","SWAP","RESTORE","READ","DATA","MILLIS"]:
                rules.append((re.compile(rf"\b{k}\b", re.IGNORECASE), self.f_keyword))
        elif lang == "ASM":
            rules.append((re.compile(r";.*$"), self.f_comment))
            rules.append((re.compile(r"^\s*[A-Za-z_][\w.]*\s*:"), self.f_label))
            for k in ["LD","JP","JR","CALL","RET","PUSH","POP","ADD","ADC","SUB",
                      "SBC","AND","OR","XOR","CP","INC","DEC","BIT","SET","RES",
                      "RL","RLC","RR","RRC","SLA","SRA","SRL","IN","OUT","HALT","NOP"]:
                rules.append((re.compile(rf"\b{k}\b", re.IGNORECASE), self.f_keyword))
        elif lang == "C":
            rules.append((re.compile(r"//.*$"), self.f_comment))
            for k in ["if","else","for","while","do","switch","case","break",
                      "continue","return","struct","union","enum","typedef",
                      "static","extern","const","volatile","sizeof","goto"]:
                rules.append((re.compile(rf"\b{k}\b"), self.f_keyword))
            for t in ["void","char","short","int","long","float","double",
                      "uint8_t","uint16_t","uint32_t","int8_t","int16_t","int32_t","size_t"]:
                rules.append((re.compile(rf"\b{t}\b"), self.f_type))
            for p in ["#include","#define","#ifdef","#ifndef","#endif","#if","#else","#pragma"]:
                rules.append((re.compile(rf"^\s*{re.escape(p)}.*$", re.MULTILINE), self.f_preproc))
        elif lang == "Custom":
            rules.append((re.compile(r"//.*$"), self.f_comment))
            rules.append((re.compile(r";.*$"),  self.f_comment))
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
        self.setWindowTitle(f"{APP_NAME} v{VERSION} — Settings")
        self.settings = settings
        layout = QFormLayout(self)

        self.theme_combo = QComboBox()
        self.theme_combo.addItems(list(THEMES))
        self.theme_combo.setCurrentText(settings.theme)
        layout.addRow("Theme:", self.theme_combo)
        self.auto_status = QCheckBox("yaZEKA auto status")
        self.auto_status.setChecked(settings.auto_status)
        layout.addRow(self.auto_status)
        self.auto_baud = QCheckBox("yaZEKA Auto Baud + Sync (serial probes)")
        self.auto_baud.setChecked(settings.auto_baud)
        layout.addRow(self.auto_baud)
        self.save_baud = QCheckBox("Save Baud on board when changing speed")
        self.save_baud.setChecked(settings.save_baud)
        layout.addRow(self.save_baud)
        self.send_mode    = QComboBox(); self.send_mode.addItems(["ASCII","HEX"])
        self.eol          = QComboBox(); self.eol.addItems(["None","CR","LF","CRLF","Custom"])
        self.custom_eol   = QLineEdit()
        self.terminal_view = QComboBox(); self.terminal_view.addItems(["Text","Hex","Both"])
        self.terminal_timestamp  = QCheckBox("Timestamp")
        self.terminal_autoscroll = QCheckBox("Auto scroll")
        self.strip_ansi   = QCheckBox("Strip ANSI")
        self.norm_crlf    = QCheckBox("Normalize CR/LF for display")
        self.term_max_lines   = QLineEdit()
        self.default_language = QComboBox(); self.default_language.addItems(["BASIC","ASM","C","Custom"])
        self.custom_keywords  = QLineEdit()
        self.esp32_reset_mon  = QCheckBox("ESP32: Reset on monitor start")

        layout.addRow("Send Mode:", self.send_mode)
        layout.addRow("Line Ending:", self.eol)
        layout.addRow("Custom EOL:", self.custom_eol)
        layout.addRow("Text tab view:", self.terminal_view)
        layout.addRow(self.terminal_timestamp)
        layout.addRow(self.terminal_autoscroll)
        layout.addRow(self.strip_ansi)
        layout.addRow(self.norm_crlf)
        layout.addRow("Terminal max lines:", self.term_max_lines)
        layout.addRow("Default Language:", self.default_language)
        layout.addRow("Custom keywords:", self.custom_keywords)
        layout.addRow(self.esp32_reset_mon)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addRow(buttons)

        self._load()
        self.eol.currentIndexChanged.connect(self._toggle_custom)
        self._toggle_custom()

    def _toggle_custom(self):
        self.custom_eol.setEnabled(self.eol.currentText() == "Custom")

    def _load(self):
        s = self.settings
        self.send_mode.setCurrentText(s.send_mode)
        self.eol.setCurrentText(s.eol)
        self.custom_eol.setText(s.custom_eol)
        self.terminal_view.setCurrentText(s.terminal_view)
        self.terminal_timestamp.setChecked(s.terminal_timestamp)
        self.terminal_autoscroll.setChecked(s.terminal_autoscroll)
        self.strip_ansi.setChecked(s.strip_ansi)
        self.norm_crlf.setChecked(s.normalize_crlf_for_display)
        self.term_max_lines.setText(str(s.terminal_max_lines))
        self.default_language.setCurrentText(s.default_language)
        self.custom_keywords.setText(s.custom_keywords)
        self.esp32_reset_mon.setChecked(s.esp32_reset_on_monitor_start)

    def accept(self):
        try:
            self.apply_to_settings()
        except ValueError as exc:
            QMessageBox.warning(self, "Settings", str(exc))
            return
        super().accept()

    def apply_to_settings(self):
        s = replace(self.settings)
        s.theme = self.theme_combo.currentText()
        s.auto_status = self.auto_status.isChecked()
        s.auto_baud = self.auto_baud.isChecked()
        s.save_baud = self.save_baud.isChecked()
        s.send_mode      = self.send_mode.currentText()
        s.eol            = self.eol.currentText()
        s.custom_eol     = self.custom_eol.text()
        s.terminal_view  = self.terminal_view.currentText()
        s.terminal_timestamp  = self.terminal_timestamp.isChecked()
        s.terminal_autoscroll = self.terminal_autoscroll.isChecked()
        s.strip_ansi     = self.strip_ansi.isChecked()
        s.normalize_crlf_for_display = self.norm_crlf.isChecked()
        s.terminal_max_lines  = int(self.term_max_lines.text() or "6000")
        s.default_language    = self.default_language.currentText()
        s.custom_keywords     = self.custom_keywords.text()
        s.esp32_reset_on_monitor_start    = self.esp32_reset_mon.isChecked()
        if not 500 <= s.terminal_max_lines <= 1000000:
            raise ValueError("Terminal: 500–1000000")
        if s.eol == "Custom" and not parse_custom_char(s.custom_eol):
            raise ValueError("Custom EOL boş olamaz")
        self.settings.__dict__.update(vars(s))


# =========================
# IO Manager
# =========================
class IOManager:
    def __init__(self):
        self.session = None
        self.auth_required = False
        self.serial_conn: Optional[serial.Serial] = None
        self.tcp_sock: Optional[socket.socket]    = None
        self._lock = threading.Lock()

    def is_connected(self) -> bool:
        port = self.serial_conn
        return bool((port and port.is_open) or self.tcp_sock)

    def connect_serial(self, port: str, baud: int) -> None:
        self.disconnect()
        device = serial.Serial(None, baud, timeout=0, write_timeout=1)
        device.dtr = device.rts = False
        device.port = port
        device.open()
        self.serial_conn = device

    def connect_tcp(self, ip: str, port: int) -> None:
        self.disconnect()
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(3.0)
        try:
            s.connect((ip, port))
        except OSError:
            s.close()
            raise
        s.setblocking(False)
        self.tcp_sock = s

    def disconnect(self) -> None:
        self.session = None
        self.auth_required = False
        with self._lock:
            if self.serial_conn:
                try: self.serial_conn.close()
                except Exception: pass
                self.serial_conn = None
            if self.tcp_sock:
                try: self.tcp_sock.close()
                except Exception: pass
                self.tcp_sock = None

    def change_rate(self, rate):
        with self._lock:
            self.serial_conn.baudrate = rate

    def write(self, data: bytes) -> None:
        with self._lock:
            if self.serial_conn and self.serial_conn.is_open:
                if self.serial_conn.write(data) != len(data):
                    raise IOError("Eksik seri yazma")
                return
            if self.tcp_sock:
                self.tcp_sock.sendall(data); return
        raise RuntimeError("Not connected")

    def read_nonblocking(self, max_bytes: int = 4096) -> bytes:
        with self._lock:
            if self.serial_conn and self.serial_conn.is_open:
                return self.serial_conn.read(max_bytes)
            if self.tcp_sock:
                try:
                    data = self.tcp_sock.recv(max_bytes)
                except BlockingIOError:
                    return b""
                if not data:
                    raise ConnectionError("TCP bağlantısı kapandı")
                return data
        return b""


# =========================
# RX Worker
# =========================
class RXWorker(QThread):
    data_received = pyqtSignal(bytes)
    lost = pyqtSignal(str)

    def __init__(self, io_mgr: IOManager):
        super().__init__()
        self.io_mgr    = io_mgr
        self._stop     = False
        self.transfer = None

    def stop(self): self._stop = True

    def run(self):
        while not self._stop:
            if not self.io_mgr.is_connected():
                time.sleep(0.02); continue
            try:
                data = self.io_mgr.read_nonblocking(4096)
            except OSError as exc:
                self.io_mgr.disconnect()
                self.lost.emit(str(exc))
                continue
            if data:
                transfer = self.transfer
                if transfer is not None:
                    try:
                        transfer.inbox.put_nowait(data)
                    except queue.Full:
                        transfer.overflow.set()
                self.data_received.emit(data)
            else:
                time.sleep(0.01)


# =========================
# Log Writer
# =========================
class LogWriter(QThread):
    failed = pyqtSignal(str)

    def __init__(self):
        super().__init__()
        self._running = False

    def start_logging(self, path):
        if self.isRunning():
            raise RuntimeError("Önceki günlük kapanıyor")
        self._file = open(path, "a", encoding="utf-8")
        self._queue = queue.Queue(maxsize=4096)
        self._running = True
        self.start()

    def stop_logging(self):
        self._running = False
        self.wait()

    def log(self, line):
        if self._running:
            try:
                self._queue.put_nowait(line)
            except queue.Full:
                self._running = False
                self.failed.emit("Günlük kuyruğu doldu, kayıt durdu")

    def run(self):
        try:
            with self._file as stream:
                while self._running or not self._queue.empty():
                    try:
                        line = self._queue.get(timeout=0.05)
                    except queue.Empty:
                        continue
                    stream.write(line)
                    stream.flush()
        except OSError as exc:
            self._running = False
            self.failed.emit(str(exc))



# =========================
# Payload helpers
# =========================
def parse_custom_char(s: str) -> bytes:
    s = (s or "").strip()
    if not s:           return b""
    if s == r"\n":      return b"\n"
    if s == r"\r":      return b"\r"
    if s == r"\t":      return b"\t"
    m = re.fullmatch(r"\\x([0-9a-fA-F]{2})", s)
    if m: return bytes([int(m.group(1), 16)])
    m = re.fullmatch(r"0x([0-9a-fA-F]{1,2})", s)
    if m: return bytes([int(m.group(1), 16)])
    if re.fullmatch(r"\d{1,3}", s):
        v = int(s)
        if 0 <= v <= 255: return bytes([v])
    if len(s) == 1: return s.encode("latin-1", errors="replace")
    raise ValueError("Custom EOL formatı geçersiz")


def build_payload_from_line(line: str, settings: Settings) -> bytes:
    if settings.send_mode == "ASCII":
        payload = line.encode("utf-8", errors="replace")
    else:
        t = re.sub(r"\s+", " ", line.strip()).strip()
        if not t: payload = b""
        elif " " in t: payload = bytes(int(p,16) for p in t.split() if p)
        else:
            if len(t) % 2 != 0: raise ValueError("HEX uzunluğu çift olmalı")
            payload = bytes.fromhex(t)

    eol = settings.eol
    if eol == "CR":     payload += b"\r"
    elif eol == "LF":   payload += b"\n"
    elif eol == "CRLF": payload += b"\r\n"
    elif eol == "Custom":
        payload += parse_custom_char(settings.custom_eol)
    return payload

def bytes_to_hex(data: bytes) -> str:
    return " ".join(f"{b:02X}" for b in data)


# =========================
# Editor Tab
# =========================
class EditorTab(QWidget):
    def __init__(self, settings: Settings):
        super().__init__()
        self.settings  = settings
        self.file_path: Optional[str] = None
        self.language  = settings.default_language
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0,0,0,0)
        self.editor      = CodeEditor()
        self.highlighter = MultiLangHighlighter(self.editor.document())
        self.apply_language(self.language)
        layout.addWidget(self.editor)

    def apply_theme(self, colors):
        self.editor.colors = colors
        self.editor._lineNumberArea.update()
        self.editor._highlight_current_line()
        self.highlighter._init_formats(colors)
        self.apply_language(self.language)

    def apply_language(self, lang: str):
        self.language = lang
        self.highlighter.set_language(lang, self.settings.custom_keywords)

    def title(self) -> str:
        return os.path.basename(self.file_path) if self.file_path else "Untitled"

    def is_modified(self) -> bool:
        return self.editor.document().isModified()


# =========================
# Main Window
# =========================
class InspectorDialog(QDialog):
    closed = pyqtSignal()

    def closeEvent(self, event):
        super().closeEvent(event)
        if event.isAccepted():
            self.closed.emit()


class AdvancedIDEWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(f"{APP_NAME} v{VERSION}")
        self.resize(1300, 850)

        self.settings_mgr = SettingsManager()
        self.settings     = self.settings_mgr.load()

        self.io_mgr        = IOManager()

        self.rx_total = 0;  self.tx_total = 0
        self._rx_last = 0;  self._tx_last = 0
        self.rx_kbs   = 0.0; self.tx_kbs = 0.0
        self.hex_rx_offset = 0
        self.hex_tx_offset = 0

        self.transfer = None
        self.rx_worker = RXWorker(self.io_mgr)
        self.rx_worker.data_received.connect(self._on_rx_data)
        self.rx_worker.lost.connect(self._connection_lost)
        self._reset_decoder()

        self.log_writer      = LogWriter()
        self.logging_enabled = False
        self.log_writer.failed.connect(self._log_failed)
        self.log_file_path   = ""

        self.baud_timer = QTimer(self)
        self.baud_timer.setSingleShot(True)
        self.baud_timer.timeout.connect(self._rate_timeout)
        self.rate_phase = ""
        self.rate_capable = False
        self.probe_timer = QTimer(self)
        self.probe_timer.setSingleShot(True)
        self.probe_timer.timeout.connect(self._probe_status)
        self._probe_buffer = b""
        self._status_supported = False
        self._probes = 0
        self.console_state = "OFFLINE"
        self._console_tail = b""
        self._build_ui()
        self._set_console_state("OFFLINE")
        self._apply_theme()
        self._apply_terminal_limits()

        self.rx_worker.start()
        self.rate_timer = QTimer(self)
        self.rate_timer.timeout.connect(self._update_rates)
        self.rate_timer.start(1000)
        self._update_statusbar()

    # ---- UI ----
    def _build_ui(self):
        self.setStatusBar(QStatusBar())
        mb = self.menuBar()

        file_menu  = mb.addMenu("File")
        themes = mb.addMenu("View").addMenu("Theme")
        self.theme_group = QActionGroup(self)
        self.theme_actions = {}
        for name in THEMES:
            action = themes.addAction(name)
            action.setCheckable(True)
            self.theme_group.addAction(action)
            action.triggered.connect(lambda checked, theme=name: self._select_theme(theme))
            self.theme_actions[name] = action
        cfg_menu   = mb.addMenu("Config")
        tools_menu = mb.addMenu("Tools")
        help_menu  = mb.addMenu("Help")

        def act(menu, label, shortcut=None, slot=None):
            a = QAction(label, self)
            if shortcut: a.setShortcut(shortcut)
            if slot:     a.triggered.connect(slot)
            menu.addAction(a)
            return a

        act(file_menu, "New Tab",   "Ctrl+N",       self._new_tab)
        act(file_menu, "Open",      "Ctrl+O",       self._open_file)
        act(file_menu, "Save",      "Ctrl+S",       self._save_file)
        act(file_menu, "Save As",   "Ctrl+Shift+S", self._save_as_file)
        act(file_menu, "Close Tab", "Ctrl+W",       self._close_current_tab)
        act(cfg_menu,  "Settings",  None,           self._open_config)
        act(tools_menu,"Upload","Ctrl+U", lambda: self._protocol("Upload"))
        act(tools_menu,"DISASM","Ctrl+Shift+D", lambda: self._protocol("DISASM"))
        act(tools_menu,"Cancel Upload",None,        self._cancel_upload)
        tools_menu.addSeparator()
        act(tools_menu,"Send NEW",     None, lambda: self._send_command("NEW"))
        act(tools_menu,"Send LIST",    None, lambda: self._send_command("LIST"))
        act(tools_menu, "BREAK", "Ctrl+Shift+B", lambda: self._send_command("BREAK"))
        act(tools_menu,"Send RUN",     None, lambda: self._send_command("RUN"))
        tools_menu.addSeparator()
        act(tools_menu,"Reset RX/TX counters",None, self._reset_counters)
        act(tools_menu,"Clear Screen","Ctrl+L",     self._clear_screen)
        act(help_menu, "About",     None,           self._about)

        central = QWidget()
        central.setObjectName("workspace")
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(8,8,8,8)
        root.setSpacing(8)

        strip = QHBoxLayout()
        root.addLayout(strip)
        strip.addWidget(QLabel("yaZEKA  •  P1"))
        self.protocol_buttons = []
        for action in ("ECHO ON", "ECHO OFF", "INFO/SIZE", "CRC32", "Upload", "Download", "Verify", "Diff"):
            label = "Compare / Diff" if action == "Diff" else action
            button = QPushButton(label)
            button.clicked.connect(lambda checked=False, op=action: self._protocol(op))
            if action == "Upload":
                self.upload_button = button
                button.setToolTip("Smart Upload • PATCH / tam aktarım • CRC32")
            self.protocol_buttons.append(button)
            strip.addWidget(button)
        self.cancel_btn = QPushButton("Cancel")
        self.cancel_btn.clicked.connect(self._cancel_upload)
        strip.addWidget(self.cancel_btn)
        self.safe_connect = QCheckBox("No reset")
        self.safe_connect.setChecked(True)
        self.safe_connect.setToolTip("Bağlantı sırasında kartın sıfırlanmasını önler. RAM içeriğini korumak için açık bırakın.")
        strip.addWidget(self.safe_connect)
        self.protocol_label = QLabel("Protocol 1 • Auto Baud • Ready. bekleyin")
        self.protocol_label.setObjectName("notice")
        self.protocol_label.setTextFormat(Qt.TextFormat.PlainText)
        self.protocol_label.setMinimumWidth(0)
        self.protocol_label.setWordWrap(True)
        auth_row = QHBoxLayout()
        root.addLayout(auth_row)
        self.board_state = QLabel()
        auth_row.addWidget(self.board_state)
        self.break_btn = QPushButton("BREAK")
        self.break_btn.setToolTip("Programı durdurur. BASIC kaynak kodunu silmez. CONT ile sürdürülemez.")
        self.break_btn.clicked.connect(lambda: self._send_command("BREAK"))
        auth_row.addWidget(self.break_btn)
        auth_row.addWidget(self.protocol_label, 1)
        self.auth_label = QLabel("AUTH • —")
        auth_row.addWidget(self.auth_label)
        for op in ("DISASM", "Login", "Logout"):
            button = QPushButton(op)
            button.clicked.connect(lambda checked=False, action=op: self._protocol(action))
            auth_row.addWidget(button)
            self.protocol_buttons.append(button)
        # ---- Top bar ----
        top = QHBoxLayout()
        top.setSpacing(6)

        def lbl(t): top.addWidget(QLabel(t))

        lbl("Mode")
        self.mode_combo = QComboBox(); self.mode_combo.addItems(["Serial","TCP"])
        self.mode_combo.setCurrentText(self.settings.default_mode)
        self.mode_combo.currentIndexChanged.connect(self._update_mode_ui)
        top.addWidget(self.mode_combo)

        lbl("View")
        self.view_combo = QComboBox(); self.view_combo.addItems(["Text","Hex","Both"])
        self.view_combo.setCurrentText(self.settings.terminal_view)
        self.view_combo.currentIndexChanged.connect(self._view_mode_changed)
        top.addWidget(self.view_combo)

        lbl("Port")
        self.port_combo = QComboBox(); self._refresh_ports()
        top.addWidget(self.port_combo)

        self.refresh_btn = QToolButton()
        self.refresh_btn.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_BrowserReload))
        self.refresh_btn.setToolTip("Refresh ports")
        self.refresh_btn.setFixedSize(28,28)
        self.refresh_btn.clicked.connect(self._refresh_ports)
        top.addWidget(self.refresh_btn)

        lbl("Baud")
        self.baud_combo = QComboBox()
        self.baud_combo.addItems(list(map(str, RATES)))
        self.baud_combo.activated.connect(self._select_rate)
        self.baud_combo.setCurrentText(str(self.settings.default_baud))
        top.addWidget(self.baud_combo)

        lbl("EOL")
        self.eol_combo_quick = QComboBox(); self.eol_combo_quick.addItems(["None","CR","LF","CRLF","Custom"])
        self.eol_combo_quick.setCurrentText(self.settings.eol)
        self.eol_combo_quick.currentIndexChanged.connect(self._quick_eol_changed)
        top.addWidget(self.eol_combo_quick)

        self.ip_input = QLineEdit(self.settings.default_tcp_ip)
        self.ip_input.setPlaceholderText("IP"); top.addWidget(self.ip_input)

        self.tcp_port_input = QLineEdit(str(self.settings.default_tcp_port))
        self.tcp_port_input.setPlaceholderText("Port"); top.addWidget(self.tcp_port_input)

        self.connect_btn = QPushButton("Start Monitoring")
        self.connect_btn.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_MediaPlay))
        self.connect_btn.clicked.connect(self._toggle_connect)
        top.addWidget(self.connect_btn)

        top.addWidget(self._vsep())

        lbl("Lang")
        self.lang_combo = QComboBox(); self.lang_combo.addItems(["BASIC","ASM","C","Custom"])
        self.lang_combo.setCurrentText(self.settings.default_language)
        self.lang_combo.currentIndexChanged.connect(self._apply_language_to_current_tab)
        top.addWidget(self.lang_combo)

        self.btn_cfg = QToolButton()
        self.btn_cfg.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_FileDialogDetailedView))
        self.btn_cfg.setToolTip("Settings"); self.btn_cfg.clicked.connect(self._open_config)
        top.addWidget(self.btn_cfg)

        self.btn_new_pgm = QToolButton()
        self.btn_new_pgm.setToolTip("Send NEW (clear ESP32 program)")
        self.btn_new_pgm.setText("NEW")
        self.btn_new_pgm.clicked.connect(lambda: self._send_command("NEW"))
        top.addWidget(self.btn_new_pgm)

        self.btn_run = QToolButton()
        self.btn_run.setToolTip("Send RUN")
        self.btn_run.setText("RUN")
        self.btn_run.clicked.connect(lambda: self._send_command("RUN"))
        top.addWidget(self.btn_run)

        self.btn_list = QToolButton()
        self.btn_list.setToolTip("Send LIST (show BASIC program)")
        self.btn_list.setText("LIST")
        self.btn_list.clicked.connect(lambda: self._send_command("LIST"))
        top.addWidget(self.btn_list)

        self.btn_info = QToolButton()
        self.btn_info.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_MessageBoxInformation))
        self.btn_info.setToolTip("About")
        self.btn_info.clicked.connect(self._about)
        top.addWidget(self.btn_info)

        top.addWidget(self._vsep())

        self.btn_clear_editor = QPushButton("Clear")
        self.btn_clear_editor.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_DialogResetButton))
        self.btn_clear_editor.setToolTip("Clear active editor tab")
        self.btn_clear_editor.clicked.connect(self._clear_editor)
        top.addWidget(self.btn_clear_editor)

        top.addStretch(1)

        # ---- Splitter ----
        self.main_split = QSplitter(Qt.Orientation.Vertical)
        root.addLayout(top)
        self.workspace = QSplitter(Qt.Orientation.Horizontal)
        root.addWidget(self.workspace, 1)
        self.files = QListWidget()
        self.files.setMaximumWidth(235)
        self.files.setMinimumWidth(135)
        self.workspace.addWidget(self.files)
        self.workspace.addWidget(self.main_split)
        self.workspace.setStretchFactor(1, 1)
        self.inspector = None

        self.tabs = QTabWidget()
        self.tabs.tabBar().setExpanding(False)
        self.tabs.setTabsClosable(True)
        self.tabs.tabCloseRequested.connect(self._close_tab_index)
        self.tabs.currentChanged.connect(self._tab_changed)
        self.tabs.currentChanged.connect(self._sync_files)
        self.files.currentRowChanged.connect(self.tabs.setCurrentIndex)
        self.main_split.addWidget(self.tabs)

        # ---- Bottom panel ----
        bottom = QWidget()
        bl = QVBoxLayout(bottom)
        bl.setContentsMargins(0,0,0,0); bl.setSpacing(6)

        cmd_row = QHBoxLayout(); cmd_row.setSpacing(6)
        cmd_row.addWidget(QLabel(">"))
        self.cmd_input = QLineEdit()
        self.cmd_input.setPlaceholderText("Komut yaz (Enter = gönder)")
        self.cmd_input.returnPressed.connect(self._send_terminal_line)
        cmd_row.addWidget(self.cmd_input, 1)

        self.cmd_send_btn = QPushButton("Send")
        self.cmd_send_btn.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_ArrowForward))
        self.cmd_send_btn.clicked.connect(self._send_terminal_line)
        cmd_row.addWidget(self.cmd_send_btn)

        self.clear_btn = QPushButton("Clear")
        self.clear_btn.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_DialogResetButton))
        self.clear_btn.clicked.connect(self._clear_screen)
        cmd_row.addWidget(self.clear_btn)



        self.term_tabs = QTabWidget()

        # Text tab
        self.terminal_text = TerminalView()
        self.term_tabs.addTab(self.terminal_text, "Text")

        # HEX tab
        hex_w = QWidget(); hex_l = QHBoxLayout(hex_w)
        hex_l.setContentsMargins(0,0,0,0); hex_l.setSpacing(8)
        self.hex_rx = TerminalView("#98c379")
        self.hex_tx = TerminalView("#d19a66")
        hex_l.addWidget(self.hex_rx, 1)
        hex_l.addWidget(self.hex_tx, 1)
        self.term_tabs.addTab(hex_w, "HEX")

        # Log tab
        log_w = QWidget(); log_l = QVBoxLayout(log_w)
        log_l.setContentsMargins(0,0,0,0); log_l.setSpacing(6)
        log_ctrl = QHBoxLayout(); log_ctrl.setSpacing(6)
        self.log_start_btn = QPushButton("Start Logging")
        self.log_start_btn.clicked.connect(self._toggle_logging)
        log_ctrl.addWidget(self.log_start_btn)
        self.log_ts_cb = QCheckBox("Timestamp"); self.log_ts_cb.setChecked(True)
        log_ctrl.addWidget(self.log_ts_cb)
        self.log_select_btn = QPushButton("Select File")
        self.log_select_btn.clicked.connect(self._select_log_file)
        log_ctrl.addWidget(self.log_select_btn)
        self.log_file_label = QLabel("No file selected")
        self.log_file_label.setMinimumWidth(0)
        log_ctrl.addWidget(self.log_file_label)
        log_ctrl.addStretch(1)
        log_l.addLayout(log_ctrl)
        self.log_view = TerminalView()
        log_l.addWidget(self.log_view, 1)
        self.term_tabs.addTab(log_w, "Log")

        bl.addWidget(self.term_tabs, 1)
        bl.addLayout(cmd_row)

        self.progress = QProgressBar()
        self.progress.setFixedHeight(18)
        self.progress.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.progress.setFormat("0/0")
        bl.addWidget(self.progress)

        self.main_split.addWidget(bottom)
        self.main_split.setStretchFactor(0, 3)
        self.main_split.setStretchFactor(1, 2)

        self._new_tab()
        self._update_mode_ui()

    def _vsep(self):
        line = QFrame()
        line.setFrameShape(QFrame.Shape.VLine)
        line.setFrameShadow(QFrame.Shadow.Sunken)
        line.setStyleSheet("color: #333333;")
        return line

    def _sync_files(self):
        self.files.blockSignals(True)
        self.files.clear()
        for i in range(self.tabs.count()):
            self.files.addItem(self.tabs.tabText(i))
            self.files.item(i).setToolTip(self.tabs.widget(i).file_path or "Untitled")
        self.files.setCurrentRow(self.tabs.currentIndex())
        self.files.blockSignals(False)

    def _select_theme(self, name):
        self.settings.theme = name
        self._apply_theme()
        self.settings_mgr.save()

    def _apply_theme(self):
        name = self.settings.theme
        colors = THEMES[name]
        self.theme_actions[name].setChecked(True)
        carbon = name == "Carbon"
        self.files.setVisible(name == "Arctic")
        self.main_split.setOrientation(Qt.Orientation.Horizontal if carbon else Qt.Orientation.Vertical)
        self.main_split.setSizes([600, 400])
        self.upload_button.setObjectName("" if carbon else "primary")
        self.btn_run.setObjectName("primary" if carbon else "")
        self.setStyleSheet(stylesheet(name))
        self.hex_rx.setStyleSheet("color: " + colors["string"])
        self.hex_tx.setStyleSheet("color: " + colors["number"])
        for i in range(self.tabs.count()):
            self.tabs.widget(i).apply_theme(colors)
        if self.inspector:
            self._place_inspector()

    def _forget_inspector(self, dialog):
        if self.inspector is dialog:
            self.inspector = None

    def _place_inspector(self):
        dialog = self.inspector
        if self.settings.theme == "Midnight":
            dialog.setParent(self.workspace, Qt.WindowType.Widget)
            self.workspace.addWidget(dialog)
            self.workspace.setSizes([0, 920, 380])
        else:
            dialog.setParent(self, Qt.WindowType.Dialog)
            dialog.resize(850, 520)
        dialog.show()

    def _apply_terminal_limits(self):
        n = max(200, self.settings.terminal_max_lines)
        for w in [self.terminal_text, self.hex_rx, self.hex_tx, self.log_view]:
            w.set_max_lines(n)

    # ---- Quick bindings ----
    def _view_mode_changed(self):
        self.settings.terminal_view = self.view_combo.currentText()
        self.settings_mgr.save()

    def _quick_eol_changed(self):
        self.settings.eol = self.eol_combo_quick.currentText()
        self.settings_mgr.save()

    # ---- Tabs ----
    def _new_tab(self):
        tab = EditorTab(self.settings)
        tab.apply_theme(THEMES[self.settings.theme])
        idx = self.tabs.addTab(tab, tab.title())
        self.tabs.setCurrentIndex(idx)
        tab.editor.document().modificationChanged.connect(lambda _=False: self._refresh_tab_titles())

    def _current_tab(self) -> Optional[EditorTab]:
        w = self.tabs.currentWidget()
        return w if isinstance(w, EditorTab) else None

    def _refresh_tab_titles(self):
        for i in range(self.tabs.count()):
            tab = self.tabs.widget(i)
            if not isinstance(tab, EditorTab): continue
            title = ("* " if tab.is_modified() else "") + tab.title()
            self.tabs.setTabText(i, title)
        self._sync_files()

    def _close_current_tab(self):
        self._close_tab_index(self.tabs.currentIndex())

    def _close_tab_index(self, idx: int):
        if idx < 0 or idx >= self.tabs.count(): return
        tab = self.tabs.widget(idx)
        if not isinstance(tab, EditorTab): return
        if tab.is_modified():
            res = QMessageBox.question(self, "Unsaved", f"{tab.title()} kaydedilmedi. Kapatılsın mı?")
            if res != QMessageBox.StandardButton.Yes: return
        self.tabs.removeTab(idx)
        tab.deleteLater()
        self._sync_files()
        if self.tabs.count() == 0: self._new_tab()

    def _tab_changed(self, index):
        w = self.tabs.widget(index)
        if not isinstance(w, EditorTab): return
        self.lang_combo.blockSignals(True)
        self.lang_combo.setCurrentText(w.language)
        self.lang_combo.blockSignals(False)

    def _apply_language_to_current_tab(self):
        tab = self._current_tab()
        if tab:
            tab.apply_language(self.lang_combo.currentText())

    # ---- File ----
    def _open_file(self):
        path, _ = QFileDialog.getOpenFileName(self, "Open file", "", "All files (*.*)")
        if not path: return
        try:
            with open(path, "r", encoding="utf-8") as f: content = f.read()
            tab = self._current_tab()
            if tab and (tab.is_modified() or tab.file_path or tab.editor.toPlainText()):
                self._new_tab()
                tab = self._current_tab()
            if not tab: return
            tab.editor.setPlainText(content)
            tab.file_path = path
            tab.editor.document().setModified(False)
            self._refresh_tab_titles()
        except Exception as e:
            QMessageBox.critical(self, "Open error", str(e))

    def _save_file(self):
        tab = self._current_tab()
        if not tab: return
        if not tab.file_path: self._save_as_file(); return
        self._save_to_path(tab.file_path)

    def _save_as_file(self):
        path, _ = QFileDialog.getSaveFileName(self, "Save as", "", "All files (*.*)")
        if not path: return
        tab = self._current_tab()
        if not tab: return

        self._save_to_path(path)

    def _save_to_path(self, path: str):
        tab = self._current_tab()
        if not tab: return
        try:
            save_utf8(path, tab.editor.toPlainText())
            tab.file_path = path
            tab.editor.document().setModified(False)
            self._refresh_tab_titles()
        except Exception as e:
            QMessageBox.critical(self, "Save error", str(e))

    # ---- Config ----
    def _open_config(self):
        dlg = ConfigDialog(self, self.settings)
        if dlg.exec():
            self._probes = 0
            self._set_console_state(self.console_state)
            self._apply_theme()
            self.settings_mgr.save()
            self.lang_combo.setCurrentText(self.settings.default_language)
            self.view_combo.setCurrentText(self.settings.terminal_view)
            self.eol_combo_quick.setCurrentText(self.settings.eol)
            for i in range(self.tabs.count()):
                tab = self.tabs.widget(i)
                if isinstance(tab, EditorTab): tab.apply_language(tab.language)
            self._apply_terminal_limits()

    # ---- Connect ----
    def _refresh_ports(self):
        if self.io_mgr.is_connected():
            return
        previous = self.port_combo.currentText() or self.settings.last_port
        self.port_combo.clear()
        for p in serial.tools.list_ports.comports():
            self.port_combo.addItem(p.device)
        self.port_combo.setCurrentIndex(self.port_combo.findText(previous) if previous else -1)

    def _lock_connection(self, locked):
        self.safe_connect.setEnabled(not locked)
        for field in (self.mode_combo, self.port_combo, self.baud_combo, self.refresh_btn,
                      self.ip_input, self.tcp_port_input):
            field.setEnabled(not locked)
            field.setToolTip("Değiştirmek için Stop Monitoring" if locked else "")

    def _update_mode_ui(self):
        is_tcp = self.mode_combo.currentText() == "TCP"
        self.port_combo.setVisible(not is_tcp)
        self.baud_combo.setVisible(not is_tcp)
        self.refresh_btn.setVisible(not is_tcp)
        self.ip_input.setVisible(is_tcp)
        self.tcp_port_input.setVisible(is_tcp)

    def _toggle_connect(self):
        if self.io_mgr.is_connected(): self._disconnect()
        else: self._connect()

    def _connect(self):
        if self._upload_busy(): return
        mode = self.mode_combo.currentText()
        try:
            if mode == "Serial":
                port = self.port_combo.currentText()
                if not port:
                    raise ValueError("Seri port seçin")
                baud = int(self.baud_combo.currentText())
                self.io_mgr.connect_serial(port, baud)
                if not self.safe_connect.isChecked() and self.settings.esp32_reset_on_monitor_start:
                    self._esp32_reset()
            else:
                self.io_mgr.connect_tcp(self.ip_input.text().strip(),
                                        int(self.tcp_port_input.text().strip()))
            self._reset_decoder()
            self._console_tail = b""
            self._status_supported = False
            self._probe_buffer = b""
            self._probes = 0
            self._set_console_state("UNKNOWN")
            self._lock_connection(True)
            if mode == "Serial" and self.settings.auto_baud and self.settings.auto_status and baud in RATES:
                self._scan_rates(baud)
            if mode == "Serial":
                self.settings.last_port = port
            self.connect_btn.setText("Stop Monitoring")
            self.connect_btn.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_MediaStop))
            self.settings.default_mode = mode
            if mode == "Serial": self.settings.default_baud = baud
            else:
                self.settings.default_tcp_ip   = self.ip_input.text().strip()
                self.settings.default_tcp_port  = int(self.tcp_port_input.text().strip())
            self.settings_mgr.save()
            self._update_statusbar()
        except Exception as e:
            QMessageBox.critical(self, "Connect error", str(e))

    def _connection_lost(self, message):
        if not self.io_mgr.is_connected():
            self._disconnect()
            self._protocol_note(f"Bağlantı kesildi. USB bağlantısını ve port kullanımını kontrol edin. {message}")

    def _upload_busy(self):
        if self.rate_phase:
            return True
        if self.transfer is not None:
            self.statusBar().showMessage("Upload in progress", 1500)
            return True
        return False

    def _disconnect(self):
        self.baud_timer.stop()
        self.rate_phase = ""
        self.rate_capable = False
        self._cancel_upload()
        self.io_mgr.disconnect()
        self._console_tail = b""
        self._set_console_state("OFFLINE")
        self._refresh_auth()
        self._lock_connection(False)
        self.connect_btn.setText("Start Monitoring")
        self.connect_btn.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_MediaPlay))
        self._update_statusbar()

    def _esp32_reset(self):
        try:
            s = self.io_mgr.serial_conn
            if not s: return
            s.dtr = False
            s.rts = True;  time.sleep(0.12)
            s.rts = False; time.sleep(0.12)
            s.dtr = False; s.rts = False
        except Exception: pass

    def _is_basic_port(self):
        port = self.io_mgr.serial_conn
        return bool(port and port.is_open and (port.baudrate == 9600 or self.rate_capable))

    def _scan_rates(self, first):
        self.scan_order = list(dict.fromkeys((first, 9600, *RATES))) + [first]
        self.rate_phase = "scan"
        self.rate_capable = False
        self._set_console_state("SYNC")
        self._rate_timeout()

    def _rate_timeout(self):
        port = self.io_mgr.serial_conn
        if not port or not self.rate_phase:
            return
        if self.rate_phase == "recover":
            self._scan_rates(9600)
            return
        if self.rate_phase != "scan":
            self.rate_phase = "recover"
            self.protocol_label.setText("Baud • 9600 recovery")
            self.baud_timer.start(2200)
            return
        while self.scan_order:
            rate = self.scan_order.pop(0)
            try:
                if rate != port.baudrate:
                    self.io_mgr.change_rate(rate)
                self.rate_rx = b""
                self.io_mgr.write(b"\0")
                self.tx_total += 1
                self.protocol_label.setText(f"Auto Baud • {rate}")
                self.baud_timer.start(300)
                return
            except (ValueError, OSError, RuntimeError):
                continue
        self._finish_rate("UNKNOWN", False)
        self.protocol_label.setText("Auto Baud • No response. Check speed and firmware.")

    def _finish_rate(self, state, capable=True):
        self.baud_timer.stop()
        self.rate_phase = ""
        self.rate_capable = capable
        rate = self.io_mgr.serial_conn.baudrate
        self.baud_combo.setCurrentText(str(rate))
        self._console_tail = self._probe_buffer = b""
        self._status_supported = capable
        self._probes = 0
        self._set_console_state(state)
        self._update_statusbar()
        if capable:
            self.settings.default_baud = rate
            self.settings_mgr.save()
            if state == "READY":
                self.protocol_label.setText(f"Ready. • {rate} baud")

    def _select_rate(self, index):
        port = self.io_mgr.serial_conn
        if not port:
            return
        target = int(self.baud_combo.itemText(index))
        self.baud_combo.setCurrentText(str(port.baudrate))
        if (not self.rate_capable or self.rate_phase or self.transfer or
                self.console_state != "READY" or not self.settings.auto_baud):
            return
        self.rate_target = target
        self.rate_save = self.settings.save_baud
        try:
            self._write_console(f"BAUD {target}\r".encode())
        except (OSError, ValueError, RuntimeError) as exc:
            self._protocol_note(str(exc))
            return
        self.rate_phase = "switch"
        self.rate_rx = b""
        self._set_console_state("SYNC")
        self.protocol_label.setText(f"Baud • {port.baudrate} → {target}")
        self.baud_timer.start(1200)

    def _rate_data(self, data):
        self.rate_rx = (self.rate_rx + data)[-512:]
        port = self.io_mgr.serial_conn
        for frame in re.finditer(rb"\x02YZB (\w+) (\w+)\x03", self.rate_rx):
            key, value = frame.groups()
            if self.rate_phase == "scan":
                if key == str(port.baudrate).encode() and value in (b"READY", b"INPUT", b"RUNNING", b"BUSY"):
                    self._finish_rate(value.decode())
                    return
            elif self.rate_phase in ("switch", "confirm") and value == str(self.rate_target).encode():
                if self.rate_phase == "switch" and key == b"SWITCH":
                    self.rate_rx = b""
                    self.rate_phase = "confirm"
                    try:
                        self.io_mgr.change_rate(self.rate_target)
                        self.io_mgr.write(b"\x07" if self.rate_save else b"\x06")
                        self.tx_total += 1
                        self.baud_timer.start(1200)
                    except (ValueError, OSError, RuntimeError):
                        self._rate_timeout()
                    return
                if self.rate_phase == "confirm" and key in (b"OK", b"UNSAVED"):
                    self._finish_rate("READY")
                    if key == b"UNSAVED":
                        self._protocol_note("Baud changed but could not be saved on board.")
                    return

    def _probe_status(self):
        if (not self.settings.auto_status or not self._is_basic_port() or
                self.transfer is not None or self.console_state in ("READY", "OFFLINE")):
            return
        if not self._status_supported and self._probes >= 3:
            if self.console_state == "UNKNOWN":
                self.protocol_label.setText("Durum yanıtı yok. Ready. bekleyin veya BREAK ile durdurun.")
            return
        try:
            # ENQ only. No CR/LF, no BASIC command, no authentication counter.
            self.io_mgr.write(b"\x05")
            self.tx_total += 1
            self._probes += 1
            self.probe_timer.start(1200)
        except (OSError, RuntimeError) as exc:
            self._protocol_note(f"Durum sorgusu başarısız: {exc}")

    def _status_stream(self, data):
        if not self.settings.auto_status or not self._is_basic_port() or self.transfer:
            return data
        data = self._probe_buffer + data
        self._probe_buffer = b""
        visible = bytearray()
        while b"\x02" in data:
            prefix, _, rest = data.partition(b"\x02")
            visible.extend(prefix)
            self._observe_console(prefix)
            match = re.match(rb"YZ1 (READY|RUNNING|INPUT|BUSY)\x03", rest)
            if match:
                self._status_supported = True
                self._console_tail = b""
                self._set_console_state(match[1].decode())
                data = rest[match.end():]
            elif any(frame.startswith(rest) for frame in
                     (b"YZ1 READY\x03", b"YZ1 RUNNING\x03", b"YZ1 INPUT\x03", b"YZ1 BUSY\x03")):
                self._probe_buffer = b"\x02" + rest
                data = b""
            else:
                visible.append(2)
                data = rest
        self._observe_console(data)
        return bytes(visible) + data

    def _set_console_state(self, state):
        previous = self.console_state
        self.console_state = state
        basic = self._is_basic_port()
        self.probe_timer.stop()
        if self.io_mgr.serial_conn:
            live = self.rate_capable and self.settings.auto_baud and state == "READY" and self.transfer is None
            self.baud_combo.setEnabled(live)
            self.baud_combo.setToolTip("Auto Sync" if live else "Requires idle yaZEKA with Auto Baud")
        if self.rate_phase:
            basic = False
        if basic and self.settings.auto_status and self.transfer is None and state not in ("READY", "OFFLINE"):
            self.probe_timer.start(1000 if self._status_supported else 250)
        self.board_state.setText(state if basic or state == "OFFLINE" else "TERMINAL")
        self.break_btn.setEnabled(basic and self.transfer is None)
        for button in self.protocol_buttons:
            button.setEnabled(basic and state == "READY" and self.transfer is None)
        if state == "UNKNOWN" and self.settings.auto_status:
            self.protocol_label.setText("Cihaz durumu sorgulanıyor…")
        elif state == "INPUT":
            self.protocol_label.setText("INPUT • Terminale değer girin veya BREAK ile durdurun.")
        elif state == "BUSY":
            self.protocol_label.setText("Cihaz meşgul • Durum bekleniyor")
        elif state == "BREAK…":
            self.protocol_label.setText("BREAK gönderildi • Ready. bekleniyor")
        elif basic and state in ("UNKNOWN", "INPUT?", "RUNNING", "WAIT"):
            self.protocol_label.setText("Ready. bekleniyor • Girdi yazın veya programı durdurmak için BREAK kullanın.")
        elif state == "READY" and previous != "READY":
            self.protocol_label.setText("Ready. • Protokol işlemleri kullanılabilir.")
        elif state == "OFFLINE":
            self.protocol_label.setText("Protocol 1 • Auto Baud")

    def _observe_console(self, data):
        if not data or not self._is_basic_port() or self.transfer is not None:
            return
        parts = (self._console_tail + data).split(b"\n")
        self._console_tail = parts.pop()[-256:]
        state = self.console_state
        for line in parts:
            if line.rstrip(b"\r") == b"Ready.":
                state = "READY"
            elif line.strip() and state == "READY":
                state = "WAIT"
        tail = self._console_tail.strip()
        if tail.endswith((b"=", b"?", b":")):
            state = "INPUT?"
        elif tail and state == "READY":
            state = "WAIT"
        if state != self.console_state:
            self._set_console_state(state)

    def _require_ready(self):
        if self.console_state == "READY":
            return True
        self._protocol_note("Komut gönderilmedi. Ready. bekleyin veya durdurmak için BREAK kullanın.")
        return False

    # ---- Send command ----
    def _write_console(self, payload):
        original = payload
        session = self.io_mgr.session
        if self.io_mgr.auth_required and not session:
            raise PermissionError("Login gerekli")
        if session:
            command = payload.removesuffix(b"\r\n") if payload.endswith(b"\r\n") else payload.removesuffix(b"\r").removesuffix(b"\n")
            if command.upper() in (b"LOGIN", b"LOGOUT", b"LOCK"):
                raise ValueError("Login / Logout düğmelerini kullanın")
            payload = session.sign(command) + b"\r"
        self.io_mgr.write(payload)
        self.tx_total += len(payload)
        if self._is_basic_port():
            self._console_tail = b""
            cmd = original.strip().upper()
            state = "RUNNING" if cmd in (b"RUN", b"CONT") else "WAIT"
            self._set_console_state("BREAK…" if cmd == b"BREAK" else state)

    def _send_command(self, cmd: str):
        if self._upload_busy(): return
        if cmd == "BREAK":
            if not self._is_basic_port():
                return
        elif self._is_basic_port() and not self._require_ready():
            return
        try:
            payload = (cmd + "\r\n").encode("utf-8")
            self._write_console(payload)
            self._insert_text(self.terminal_text, f"> {cmd}\n", True)
            self._update_statusbar()
        except Exception as e:
            self._insert_text(self.terminal_text, f"[!] {e}\n", True)

    # ---- Terminal insert ----
    def _insert_text(self, w: QPlainTextEdit, s: str, autoscroll: bool):
        if isinstance(w, TerminalView): w._track_scroll = False
        cur = w.textCursor()
        cur.movePosition(QTextCursor.MoveOperation.End)
        w.setTextCursor(cur)
        w.insertPlainText(s)
        if isinstance(w, TerminalView):
            w._track_scroll = True
            if w.smart_should_autoscroll(autoscroll):
                w.moveCursor(QTextCursor.MoveOperation.End)
        elif autoscroll:
            w.moveCursor(QTextCursor.MoveOperation.End)

    # ---- RX ----
    def _reset_decoder(self):
        self._decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        self._last_cr = False

    def _on_rx_data(self, data: bytes):
        if not data: return
        self.rx_total += len(data)
        hex_lines, self.hex_rx_offset = hex_dump_lines(data, self.hex_rx_offset)
        if hex_lines:
            self._insert_text(self.hex_rx, "\n".join(hex_lines) + "\n", self.settings.terminal_autoscroll)

        if self.rate_phase:
            self._rate_data(data)
            return
        if self.settings.auto_status:
            data = self._status_stream(data)
        else:
            self._observe_console(data)
        if not data:
            return
        decoded = self._decoder.decode(data)
        if self.io_mgr.session and self.transfer is None:
            buf = getattr(self, "_auth_rx", "") + decoded
            lines = buf.split("\n")
            self._auth_rx = lines.pop()[-64:]
            if any(line.strip() in ("AUTH REQUIRED", "AUTH FAILED", "LOCKED") for line in lines):
                self.io_mgr.session = None
                self._refresh_auth()
        text    = decoded
        if self.settings.strip_ansi:
            text = ANSI_RE.sub("", text)
        if self.settings.normalize_crlf_for_display:
            if text:
                skip = self._last_cr and text.startswith("\n")
                self._last_cr = text.endswith("\r")
                text = text[int(skip):].replace("\r\n", "\n").replace("\r", "\n")

        ts = time.strftime("[ %H:%M:%S ] ") if self.settings.terminal_timestamp else ""
        view = self.settings.terminal_view
        if view in ("Text","Both"):
            self._insert_text(self.terminal_text, ts + text, self.settings.terminal_autoscroll)
        if view in ("Hex","Both"):
            self._insert_text(self.terminal_text, ts + bytes_to_hex(data) + "\n", self.settings.terminal_autoscroll)

        if self.logging_enabled:
            ts_full = time.strftime("[ %Y-%m-%d %H:%M:%S ] ") if self.log_ts_cb.isChecked() else ""
            payload = ts_full + text
            self.log_writer.log(payload)
            self._insert_text(self.log_view, payload, True)

        self._update_statusbar()

    # ---- Send line ----
    def _send_terminal_line(self):
        if self._upload_busy(): return
        line = self.cmd_input.text()
        if not line: return
        try:
            payload = build_payload_from_line(line, self.settings)
            if self._is_basic_port() and re.match(
                    rb"^(DISASM|ECHO|INFO|SIZE|LIST|CRC32|VERIFY|UPLOAD|NEW|RUN|CONT|LOGIN|LOGOUT|AUTH)(?:\s|$)",
                    payload.strip(), re.I) and not self._require_ready():
                return
            self._write_console(payload)
            self._insert_text(self.terminal_text, "> " + line + "\n", True)
            hex_lines, self.hex_tx_offset = hex_dump_lines(payload, self.hex_tx_offset)
            for ln in hex_lines:
                self._insert_text(self.hex_tx, ln + "\n", True)
            self.cmd_input.clear()
            self._update_statusbar()
        except Exception as e:
            self._insert_text(self.terminal_text, f"[!] Send error: {e}\n", True)

    # ---- Upload ----
    def _protocol_note(self, text):
        self.protocol_label.setText(text)
        self.protocol_label.setToolTip(text)
        self._insert_text(self.terminal_text, "[P1] " + text + "\n", True)

    def _protocol(self, action):
        if self._upload_busy():
            return
        port = self.io_mgr.serial_conn
        if not self._is_basic_port() or (
                port.port != self.port_combo.currentText() or self.baud_combo.currentText() != str(port.baudrate)):
            self._protocol_note("Auto Baud veya 9600 baud bağlantısını kontrol edin.")
            return
        if not self._require_ready():
            return
        if self.io_mgr.auth_required and not self.io_mgr.session and action != "Login":
            self._protocol_note("AUTH • Login gerekli")
            return
        tab = self._current_tab()
        if action == "Upload":
            answer = QMessageBox.question(self, "Upload",
                f"{port.port} • {tab.title()}\nKart Ready. durumunda olmalı. Yedek alındıktan sonra "
                "farklı program değiştirilecek ve değişkenler temizlenecek. Devam?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No)
            if answer != QMessageBox.StandardButton.Yes:
                return
        worker = Transfer(self.io_mgr, action, tab.editor.toPlainText(), tab.file_path)
        if action == "Login":
            path, _ = QFileDialog.getOpenFileName(self, "LocalAuthKey.h", "", "Key header (*.h)")
            if not path:
                return
            try:
                worker.login_key = read_key(path)
            except ValueError as exc:
                self._protocol_note(str(exc))
                return
        if not self._require_ready() or self.io_mgr.serial_conn is not port:
            return
        worker.sent.connect(self._count_upload)
        worker.progress.connect(self._on_upload_progress)
        worker.status.connect(self._protocol_note)
        worker.finished.connect(self._protocol_done)
        self.transfer = self.rx_worker.transfer = worker
        self._set_console_state("BUSY")
        for button in self.protocol_buttons + [self.connect_btn]:
            button.setEnabled(False)
        self.progress.setRange(0, 0)
        self.progress.setFormat(action)
        self._protocol_note(f"{port.port} • {action}")
        worker.start()

    def _protocol_done(self):
        worker = self.transfer
        self.transfer = self.rx_worker.transfer = None
        self._auth_rx = ""
        self._refresh_auth()
        self.connect_btn.setEnabled(True)
        self._console_tail = b""
        if self._is_basic_port():
            self._set_console_state("UNKNOWN" if worker.error else "READY")
        else:
            self._set_console_state("OFFLINE")
        self.progress.setRange(0, 1)
        self.progress.setValue(0 if worker.error or worker.diff else 1)
        self.progress.setFormat("Error" if worker.error else "Different" if worker.diff else "Done")
        if worker.download == "":
            worker.result = "Kart belleğinde BASIC programı yok • 0 satır. Editör korunuyor."
        elif worker.download is not None:
            self._new_tab()
            tab = self._current_tab()
            tab.editor.setPlainText(worker.download)
            tab.editor.document().setModified(True)
            self._refresh_tab_titles()
        if worker.disasm is not None:
            dialog = InspectorDialog(self)
            dialog.setWindowTitle("DISASM • yaZEKA BASIC")
            dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
            layout = QVBoxLayout(dialog)
            layout.addWidget(QLabel("Karttaki program • Salt okunur • Önbellek tüm oturuma aittir"))
            tabs = QTabWidget()
            layout.addWidget(tabs)
            code, cache = worker.disasm
            for name, content in (("Komutlar", "LINE HEX COMMAND OPERAND"+chr(10)+code),
                                  ("Postfix", cache or "Önbellek boş")):
                view = QPlainTextEdit()
                view.setReadOnly(True)
                view.setFont(QFont("Consolas", 11))
                view.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
                view.setPlainText(content)
                tabs.addTab(view, name)
            if self.inspector:
                self.inspector.deleteLater()
            self.inspector = dialog
            dialog.closed.connect(lambda: self._forget_inspector(dialog))
            close = QPushButton("Close")
            close.clicked.connect(dialog.close)
            layout.addWidget(close)
            self._place_inspector()
        if worker.diff:
            dialog = QDialog(self)
            dialog.setWindowTitle("Compare • − cihaz / + editör (işlem başlangıcı)")
            layout = QVBoxLayout(dialog)
            view = QPlainTextEdit()
            view.setReadOnly(True)
            view.setPlainText(worker.diff)
            layout.addWidget(view)
            dialog.resize(760, 480)
            dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
            dialog.show()
        note = worker.result
        if worker.error:
            note += " • Hata: " + worker.error
        if worker.backup:
            note += " • Yedek: " + str(worker.backup)
        self._protocol_note(note.strip(" •"))
        worker.deleteLater()

    def _cancel_upload(self):
        if self.transfer is not None:
            self.transfer.cancel()
            self._protocol_note("İptal • bağlantı durumu geri yükleniyor")

    def _on_upload_progress(self, cur: int, total: int):
        self.progress.setMaximum(max(1, total))
        self.progress.setValue(cur)
        self.progress.setFormat(f"{cur}/{total}")

    def _count_upload(self, count):
        self.tx_total += count
        self._update_statusbar()

    # ---- Counters ----
    def _reset_counters(self):
        self.rx_total = self.tx_total = self._rx_last = self._tx_last = 0
        self.rx_kbs   = self.tx_kbs = 0.0
        self.hex_rx_offset = self.hex_tx_offset = 0
        self.hex_rx.clear(); self.hex_tx.clear(); self.log_view.clear()
        self._update_statusbar()

    def _refresh_auth(self):
        session = self.io_mgr.session
        if session and time.monotonic() - session.last >= 300:
            self.io_mgr.session = None
        state = "ADMIN" if self.io_mgr.session else ("Login" if self.io_mgr.auth_required else "—")
        self.auth_label.setText("AUTH • " + state)

    def _update_rates(self):
        self._refresh_auth()
        rx_d = self.rx_total - self._rx_last
        tx_d = self.tx_total - self._tx_last
        self._rx_last = self.rx_total
        self._tx_last = self.tx_total
        self.rx_kbs   = rx_d / 1024.0
        self.tx_kbs   = tx_d / 1024.0
        self._update_statusbar()

    def _update_statusbar(self):
        port = self.io_mgr.serial_conn
        if port and port.is_open:
            conn = f"Serial {port.port} @ {port.baudrate}"
        elif self.io_mgr.tcp_sock:
            conn = f"TCP {self.ip_input.text().strip()}:{self.tcp_port_input.text().strip()}"
        else:
            conn = "Not connected"
        self.statusBar().showMessage(
            f"{conn}   |   RX: {self.rx_total} B ({self.rx_kbs:.1f} KB/s)   "
            f"TX: {self.tx_total} B ({self.tx_kbs:.1f} KB/s)"
        )

    # ---- Clear editor ----
    def _clear_editor(self):
        tab = self._current_tab()
        if not tab: return
        if tab.is_modified():
            res = QMessageBox.question(self, "Clear Editor",
                "Editör içeriği silinecek. Devam?")
            if res != QMessageBox.StandardButton.Yes:
                return
        tab.editor.clear()
        tab.editor.document().setModified(False)
        self._refresh_tab_titles()

    # ---- Clear terminal ----
    def _clear_screen(self):
        idx  = self.term_tabs.currentIndex()
        name = self.term_tabs.tabText(idx).lower()
        if name == "text":
            self.terminal_text.clear()
        elif name == "hex":
            self.hex_rx.clear(); self.hex_tx.clear()
            self.hex_rx_offset = self.hex_tx_offset = 0
        elif name == "log":
            self.log_view.clear()
        else:
            self.terminal_text.clear()

    # ---- Log ----
    def _log_failed(self, message):
        self.logging_enabled = False
        self.log_start_btn.setText("Start Logging")
        QMessageBox.warning(self, "Log", message)

    def _select_log_file(self):
        path, _ = QFileDialog.getSaveFileName(self, "Select Log File", "", "Text (*.txt)")
        if path:
            self.log_file_path = path
            self.log_file_label.setText(os.path.basename(path))

    def _toggle_logging(self):
        if not self.logging_enabled:
            if not self.log_file_path:
                QMessageBox.information(self, "Log", "Önce dosya seç."); return
            try: self.log_writer.start_logging(self.log_file_path)
            except Exception as e:
                QMessageBox.critical(self, "Log", f"Log açılamadı: {e}"); return
            self.logging_enabled = True
            self.log_start_btn.setText("Stop Logging")
        else:
            self.log_writer.stop_logging()
            self.logging_enabled = False
            self.log_start_btn.setText("Start Logging")

    # ---- About ----
    def _about(self):
        QMessageBox.information(self, "About",
            f"{APP_NAME} v{VERSION}\nBuild: {BUILD}\n\n"
            f"PyQt6 + pyserial\n"
            f"CRC32 verified upload | RX thread | HEX dump | Log tab")

    # ---- Close ----
    def closeEvent(self, event):
        if self.transfer is not None:
            self._cancel_upload()
            event.ignore()
            return
        modified = [self.tabs.widget(i).title()
                    for i in range(self.tabs.count())
                    if isinstance(self.tabs.widget(i), EditorTab)
                    and self.tabs.widget(i).is_modified()]
        if modified:
            res = QMessageBox.question(self, "Unsaved",
                "Kaydedilmemiş sekmeler:\n- " + "\n- ".join(modified) + "\n\nÇıkılsın mı?")
            if res != QMessageBox.StandardButton.Yes:
                event.ignore(); return
        self.probe_timer.stop()
        self.baud_timer.stop()
        self.rate_timer.stop()
        self.rx_worker.stop()
        self.rx_worker.wait()
        self.log_writer.stop_logging()
        self.io_mgr.disconnect()
        self.settings_mgr.save()
        super().closeEvent(event)


# =========================
# Entry point
# =========================
def main():
    app = QApplication(sys.argv)
    if "--self-test" in sys.argv:
        import tempfile
        with tempfile.TemporaryDirectory() as directory:
            global _default_config_path
            _default_config_path = lambda: os.path.join(directory, "test.json")
            window = AdvancedIDEWindow()
            window.show()
            QTimer.singleShot(250, window.close)
            sys.exit(app.exec())

    splash_path = os.path.join(os.path.dirname(__file__), "dragut.png")
    splash = None

    if os.path.exists(splash_path):
        original = QPixmap(splash_path)
        scaled   = original.scaledToWidth(480, Qt.TransformationMode.SmoothTransformation)
        canvas   = QPixmap(scaled.width()+80, scaled.height()+140)
        canvas.fill(QColor("black"))
        painter  = QPainter(canvas)
        x = (canvas.width()-scaled.width())//2
        painter.drawPixmap(x, 60, scaled)
        gradient = QLinearGradient(0,0,canvas.width(),0)
        gradient.setColorAt(0.0, QColor(255,255,255,0))
        gradient.setColorAt(0.5, QColor(255,255,255,60))
        gradient.setColorAt(1.0, QColor(255,255,255,0))
        painter.fillRect(canvas.rect(), gradient)
        painter.setPen(QColor("#ffffff"))
        painter.setFont(QFont("Consolas",10))
        painter.drawText(canvas.width()-120, canvas.height()-10, f"v{VERSION}")
        painter.end()
        splash = QSplashScreen(canvas)
        splash.setWindowFlags(Qt.WindowType.FramelessWindowHint |
                              Qt.WindowType.WindowStaysOnTopHint |
                              Qt.WindowType.SplashScreen)
        splash.setWindowOpacity(0.0)
        splash.show()
        app.processEvents()
        for i in range(21):
            splash.setWindowOpacity(i/20); time.sleep(0.02); app.processEvents()
        stages = ["Initializing UI...","Loading modules...",
                  "Preparing terminal...","Starting services...","Finalizing..."]
        pct = 0
        for stage in stages:
            for _ in range(20):
                pct += 1
                splash.showMessage(f"{stage} {pct}%",
                    Qt.AlignmentFlag.AlignBottom | Qt.AlignmentFlag.AlignCenter,
                    QColor("#00BFFF"))
                time.sleep(0.03); app.processEvents()

    win = AdvancedIDEWindow()

    if splash:
        blur = QGraphicsBlurEffect()
        splash.setGraphicsEffect(blur)
        for i in range(16):
            blur.setBlurRadius(i*2)
            splash.setWindowOpacity(1-i/15)
            time.sleep(0.03); app.processEvents()
        splash.finish(win)

    win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
