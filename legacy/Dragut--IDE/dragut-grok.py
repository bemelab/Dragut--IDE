# ============================================================
# Advanced IDE (ESP32-friendly) - Single File Edition
# Version : 4.5.1 PRO FINAL
# Build   : 2026-02-20 01:10 (+03:00 Europe/Istanbul)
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
    QPlainTextEdit, QPushButton, QComboBox, QLabel, QLineEdit,
    QFileDialog, QMessageBox, QCheckBox, QDialog, QFormLayout,
    QDialogButtonBox, QStatusBar, QTabWidget, QProgressBar, QFrame,
    QSplitter, QMenu, QStyle, QToolButton
)

APP_NAME = "Advanced IDE"
VERSION = "4.5.1"
BUILD = "2026-02-20 01:10 (+03:00 Europe/Istanbul)"

ANSI_RE = re.compile(r"\x1B\[[0-?]*[ -/]*[@-~]")


# =========================
# Settings
# =========================
def _default_config_path() -> str:
    return os.path.join(os.path.expanduser("~"), ".advanced_ide_v4_config.json")


@dataclass
class Settings:
    default_mode: str = "Serial"
    default_baud: int = 115200
    default_tcp_ip: str = "127.0.0.1"
    default_tcp_port: int = 9000

    send_mode: str = "ASCII"
    eol: str = "CRLF"
    custom_eol: str = r"\n"
    per_line_upload: bool = True
    delay_enabled: bool = False
    delay_ms: int = 2

    ack_enabled: bool = False
    ack_text: str = "OK"
    ack_timeout_ms: int = 1000

    terminal_view: str = "Text"
    terminal_timestamp: bool = False
    terminal_autoscroll: bool = True
    strip_ansi: bool = True
    normalize_crlf_for_display: bool = True

    terminal_max_lines: int = 6000
    terminal_prune_lines: int = 1200

    esp32_toggle_dtr_rts_on_connect: bool = False
    esp32_reset_before_upload: bool = False
    esp32_reset_method: str = "DTR/RTS"

    default_language: str = "BASIC"
    custom_keywords: str = ""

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
            pass
        return self.settings

    def save(self) -> None:
        try:
            with open(self.path, "w", encoding="utf-8") as f:
                json.dump(asdict(self.settings), f, indent=2, ensure_ascii=False)
        except Exception:
            pass


# =========================
# Helpers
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


def bytes_to_hex(data: bytes) -> str:
    return " ".join(f"{b:02X}" for b in data)


def parse_custom_char(s: str) -> bytes:
    s = (s or "").strip()
    if not s:
        return b""
    if s in (r"\n", "\\n"):
        return b"\n"
    if s in (r"\r", "\\r"):
        return b"\r"
    if s in (r"\t", "\\t"):
        return b"\t"
    if s == r"\r\n" or s == "\\r\\n":
        return b"\r\n"

    m = re.fullmatch(r"\\x([0-9a-fA-F]{2})", s, re.I)
    if m:
        return bytes([int(m.group(1), 16)])

    m = re.fullmatch(r"0x([0-9a-fA-F]{1,2})", s, re.I)
    if m:
        return bytes([int(m.group(1), 16)])

    if re.fullmatch(r"\d{1,3}", s):
        v = int(s)
        if 0 <= v <= 255:
            return bytes([v])

    if len(s) == 1:
        return s.encode("latin-1", errors="replace")

    raise ValueError("Invalid custom EOL format")


def build_payload_from_line(line: str, settings: Settings) -> bytes:
    mode = settings.send_mode
    eol = settings.eol

    if mode == "ASCII":
        payload = line.encode("utf-8", errors="replace")
    else:
        t = re.sub(r"\s+", " ", line.strip())
        if not t:
            payload = b""
        else:
            parts = [p for p in t.split() if p]
            try:
                payload = bytes(int(p, 16) for p in parts)
            except ValueError:
                if len(t) % 2 != 0:
                    raise ValueError("HEX must have even length")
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


# =========================
# Widgets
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

    def _on_scrollbar_changed(self, _):
        if not self._track_scroll:
            return
        sb = self.verticalScrollBar()
        self._user_scroll_lock = sb.value() < sb.maximum()

    def smart_should_autoscroll(self, setting: bool) -> bool:
        return setting and not self._user_scroll_lock

    def contextMenuEvent(self, event):
        menu = QMenu(self)
        menu.addAction("Copy", self.copy)
        menu.addAction("Select All", self.selectAll)
        menu.addSeparator()
        menu.addAction("Clear", self.clear)
        menu.addAction("Save Log...", self._save_log)
        menu.exec(event.globalPos())

    def _save_log(self):
        path, _ = QFileDialog.getSaveFileName(self, "Save Log", "", "Text (*.txt)")
        if path:
            try:
                with open(path, "w", encoding="utf-8") as f:
                    f.write(self.toPlainText())
            except Exception:
                pass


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

        while block.isValid() and top <= event.rect().bottom():
            if block.isVisible() and bottom >= event.rect().top():
                number = str(block_number + 1)
                painter.setPen(QColor("#b0b0b0"))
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

        self.f_keyword   = fmt("#569cd6", bold=True)
        self.f_type      = fmt("#4ec9b0", bold=True)
        self.f_number    = fmt("#b5cea8")
        self.f_string    = fmt("#ce9178")
        self.f_comment   = fmt("#6a9955", italic=True)
        self.f_label     = fmt("#c586c0", bold=True)
        self.f_directive = fmt("#dcdcaa", bold=True)
        self.f_preproc   = fmt("#c8c8c8", bold=True)

    def set_language(self, lang: str, custom: str):
        self.lang = lang
        self.custom_keywords = [k.strip() for k in re.split(r"[,\s]+", (custom or "").strip()) if k.strip()]
        self.rules = self._make_rules()
        self.rehighlight()

    def _make_rules(self):
        rules = [
            (re.compile(r'"([^"\\]|\\.)*"'), self.f_string),
            (re.compile(r"'([^'\\]|\\.)*'"), self.f_string),
            (re.compile(r"\b\d+(\.\d+)?\b"), self.f_number),
            (re.compile(r"\b0x[0-9a-fA-F]+\b"), self.f_number),
        ]

        if self.lang == "BASIC":
            rules += [
                (re.compile(r"\bREM\b.*$", re.I), self.f_comment),
                (re.compile(r"'.*$"), self.f_comment),
            ]
            kw = ["PRINT","INPUT","IF","THEN","ELSE","FOR","TO","STEP","NEXT","GOTO","GOSUB","RETURN",
                  "DIM","LET","END","STOP","RUN","LIST","NEW","CLS","RANDOMIZE","AND","OR","NOT","MOD",
                  "PREC","MILLIS"]
            rules += [(re.compile(rf"\b{k}\b", re.I), self.f_keyword) for k in kw]

        elif self.lang == "ASM":
            rules += [(re.compile(r";.*$"), self.f_comment),
                      (re.compile(r"^\s*[A-Za-z_][\w.]*\s*:"), self.f_label)]
            mn = ["LD","JP","JR","CALL","RET","RETI","RETN","PUSH","POP","ADD","ADC","SUB","SBC",
                  "AND","OR","XOR","CP","INC","DEC","BIT","SET","RES","RL","RLC","RR","RRC","SLA",
                  "SRA","SRL","IN","OUT","IM","DI","EI","HALT","NOP","EX","DJNZ"]
            regs = ["A","F","B","C","D","E","H","L","AF","BC","DE","HL","IX","IY","SP","PC","I","R"]
            dirs = ["ORG","DB","DW","DS","EQU","END","INCLUDE","MACRO","ENDM"]
            rules += [(re.compile(rf"\b{m}\b", re.I), self.f_keyword)   for m in mn]
            rules += [(re.compile(rf"\b{r}\b", re.I), self.f_type)      for r in regs]
            rules += [(re.compile(rf"\b{d}\b", re.I), self.f_directive) for d in dirs]

        elif self.lang == "C":
            rules += [(re.compile(r"//.*$"), self.f_comment),
                      (re.compile(r"/\*.*?\*/", re.DOTALL), self.f_comment)]
            kw = ["if","else","for","while","do","switch","case","break","continue","return",
                  "struct","union","enum","typedef","static","extern","const","volatile","sizeof","goto"]
            ty = ["void","char","short","int","long","float","double","signed","unsigned","bool",
                  "uint8_t","uint16_t","uint32_t","uint64_t","int8_t","int16_t","int32_t","int64_t","size_t"]
            pp = ["#include","#define","#ifdef","#ifndef","#endif","#if","#else","#elif","#pragma","#error"]
            rules += [(re.compile(rf"\b{k}\b"), self.f_keyword)  for k in kw]
            rules += [(re.compile(rf"\b{t}\b"), self.f_type)     for t in ty]
            rules += [(re.compile(rf"^\s*{re.escape(p)}.*$", re.M), self.f_preproc) for p in pp]

        elif self.lang == "Custom":
            rules += [(re.compile(r"//.*$"), self.f_comment),
                      (re.compile(r";.*$"), self.f_comment),
                      (re.compile(r"#.*$"), self.f_comment)]
            for k in self.custom_keywords:
                rules.append((re.compile(rf"\b{re.escape(k)}\b", re.I), self.f_keyword))

        return rules

    def highlightBlock(self, text):
        for pattern, form in self.rules:
            for m in pattern.finditer(text):
                self.setFormat(m.start(), m.end() - m.start(), form)


class ConfigDialog(QDialog):
    def __init__(self, parent, settings: Settings):
        super().__init__(parent)
        self.setWindowTitle("Settings")
        self.settings = settings
        layout = QFormLayout(self)

        self.send_mode = QComboBox(); self.send_mode.addItems(["ASCII", "HEX"]); layout.addRow("Send Mode:", self.send_mode)
        self.eol = QComboBox(); self.eol.addItems(["None", "CR", "LF", "CRLF", "Custom"]); layout.addRow("Line Ending:", self.eol)
        self.custom_eol = QLineEdit(); layout.addRow("Custom EOL:", self.custom_eol)
        self.delay_enabled = QCheckBox("Enable delay between lines"); layout.addRow(self.delay_enabled)
        self.delay_ms = QLineEdit(); layout.addRow("Delay (ms):", self.delay_ms)
        self.ack_enabled = QCheckBox("Wait for ACK"); layout.addRow(self.ack_enabled)
        self.ack_text = QLineEdit(); layout.addRow("ACK Text:", self.ack_text)
        self.ack_timeout = QLineEdit(); layout.addRow("ACK Timeout (ms):", self.ack_timeout)
        self.terminal_view = QComboBox(); self.terminal_view.addItems(["Text", "Hex", "Both"]); layout.addRow("Text tab view:", self.terminal_view)
        self.terminal_timestamp = QCheckBox("Timestamp"); layout.addRow(self.terminal_timestamp)
        self.terminal_autoscroll = QCheckBox("Auto scroll"); layout.addRow(self.terminal_autoscroll)
        self.strip_ansi = QCheckBox("Strip ANSI"); layout.addRow(self.strip_ansi)
        self.norm_crlf = QCheckBox("Normalize CR/LF for display"); layout.addRow(self.norm_crlf)
        self.term_max_lines = QLineEdit(); layout.addRow("Terminal max lines:", self.term_max_lines)
        self.term_prune_lines = QLineEdit(); layout.addRow("Terminal prune chunk:", self.term_prune_lines)
        self.default_language = QComboBox(); self.default_language.addItems(["BASIC", "ASM", "C", "Custom"]); layout.addRow("Default Language:", self.default_language)
        self.custom_keywords = QLineEdit(); layout.addRow("Custom keywords:", self.custom_keywords)
        self.esp32_toggle_dtr_rts = QCheckBox("ESP32: Toggle DTR/RTS on connect"); layout.addRow(self.esp32_toggle_dtr_rts)
        self.esp32_reset_before_upload = QCheckBox("ESP32: Reset before upload"); layout.addRow(self.esp32_reset_before_upload)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addRow(buttons)

        self._load()
        self.eol.currentIndexChanged.connect(lambda: self.custom_eol.setEnabled(self.eol.currentText() == "Custom"))
        self.custom_eol.setEnabled(self.eol.currentText() == "Custom")

    def _load(self):
        s = self.settings
        for w, v in [
            (self.send_mode, s.send_mode), (self.eol, s.eol), (self.custom_eol, s.custom_eol),
            (self.delay_enabled, s.delay_enabled), (self.delay_ms, str(s.delay_ms)),
            (self.ack_enabled, s.ack_enabled), (self.ack_text, s.ack_text), (self.ack_timeout, str(s.ack_timeout_ms)),
            (self.terminal_view, s.terminal_view), (self.terminal_timestamp, s.terminal_timestamp),
            (self.terminal_autoscroll, s.terminal_autoscroll), (self.strip_ansi, s.strip_ansi),
            (self.norm_crlf, s.normalize_crlf_for_display), (self.term_max_lines, str(s.terminal_max_lines)),
            (self.term_prune_lines, str(s.terminal_prune_lines)), (self.default_language, s.default_language),
            (self.custom_keywords, s.custom_keywords),
            (self.esp32_toggle_dtr_rts, s.esp32_toggle_dtr_rts_on_connect),
            (self.esp32_reset_before_upload, s.esp32_reset_before_upload),
        ]:
            if isinstance(w, QComboBox):
                w.setCurrentText(v)
            elif isinstance(w, QLineEdit):
                w.setText(v)
            elif isinstance(w, QCheckBox):
                w.setChecked(v)

    def apply(self):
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
        s.esp32_toggle_dtr_rts_on_connect = self.esp32_toggle_dtr_rts.isChecked()
        s.esp32_reset_before_upload = self.esp32_reset_before_upload.isChecked()


# =========================
# IO + Workers
# =========================
class IOManager:
    def __init__(self):
        self.serial_conn: Optional[serial.Serial] = None
        self.tcp_sock: Optional[socket.socket] = None
        self._lock = threading.Lock()

    def is_connected(self) -> bool:
        return (self.serial_conn and self.serial_conn.is_open) or bool(self.tcp_sock)

    def connect_serial(self, port: str, baud: int):
        self.disconnect()
        self.serial_conn = serial.Serial(port, baud, timeout=0)

    def connect_tcp(self, ip: str, port: int):
        self.disconnect()
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(3)
        s.connect((ip, port))
        s.setblocking(False)
        self.tcp_sock = s

    def disconnect(self):
        with self._lock:
            if self.serial_conn:
                try: self.serial_conn.close()
                except: pass
                self.serial_conn = None
            if self.tcp_sock:
                try: self.tcp_sock.close()
                except: pass
                self.tcp_sock = None

    def write(self, data: bytes):
        with self._lock:
            if self.serial_conn and self.serial_conn.is_open:
                self.serial_conn.write(data)
            elif self.tcp_sock:
                self.tcp_sock.sendall(data)
            else:
                raise RuntimeError("Not connected")

    def read_nonblocking(self, max_bytes=4096) -> bytes:
        with self._lock:
            if self.serial_conn and self.serial_conn.is_open:
                try: return self.serial_conn.read(max_bytes)
                except: return b""
            if self.tcp_sock:
                try: return self.tcp_sock.recv(max_bytes)
                except BlockingIOError: return b""
                except: return b""
        return b""


class RXWorker(QThread):
    data_received = pyqtSignal(bytes)

    def __init__(self, io: IOManager):
        super().__init__()
        self.io = io
        self._stop = False
        self._paused = False

    def stop(self):
        self._stop = True

    def set_paused(self, paused: bool):
        self._paused = paused

    def run(self):
        while not self._stop:
            if not self.io.is_connected():
                time.sleep(0.05)
                continue
            if self._paused:
                time.sleep(0.02)
                continue
            data = self.io.read_nonblocking()
            if data:
                self.data_received.emit(data)
            else:
                time.sleep(0.01)


class LogWriter(QThread):
    def __init__(self):
        super().__init__()
        self._queue: List[str] = []
        self._lock = threading.Lock()
        self._running = False
        self._file = None

    def start_logging(self, path: str):
        self._file = open(path, "a", encoding="utf-8", errors="replace")
        self._running = True
        if not self.isRunning():
            self.start()

    def stop_logging(self):
        self._running = False
        time.sleep(0.1)
        if self._file:
            try:
                self._file.flush()
                self._file.close()
            except:
                pass
        self._file = None

    def log(self, line: str):
        if not self._running:
            return
        with self._lock:
            self._queue.append(line + "\n")

    def run(self):
        while True:
            if not self._running:
                time.sleep(0.05)
                continue
            with self._lock:
                batch = self._queue[:]
                self._queue.clear()
            if batch and self._file:
                try:
                    self._file.writelines(batch)
                    self._file.flush()
                except:
                    pass
            time.sleep(0.02)


class UploadWorker(QThread):
    progress = pyqtSignal(int, int)
    finished_ok = pyqtSignal()
    finished_fail = pyqtSignal(str)

    def __init__(self, io: IOManager, settings: Settings, lines: List[str]):
        super().__init__()
        self.io = io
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

            ack = (self.settings.ack_text or "").encode()
            timeout = max(0.05, self.settings.ack_timeout_ms / 1000.0)

            for i, line in enumerate(self.lines, 1):
                if self._cancel:
                    self.finished_fail.emit("Cancelled")
                    return

                payload = build_payload_from_line(line, self.settings)
                self.io.write(payload)

                if self.settings.delay_enabled and self.settings.delay_ms > 0:
                    time.sleep(self.settings.delay_ms / 1000.0)

                if self.settings.ack_enabled:
                    if not self._wait_ack(ack, timeout):
                        self.finished_fail.emit("No ACK")
                        return

                self.progress.emit(i, total)

            self.finished_ok.emit()
        except Exception as e:
            self.finished_fail.emit(str(e))

    def _wait_ack(self, ack: bytes, timeout: float) -> bool:
        start = time.time()
        buf = b""
        while time.time() - start < timeout:
            if self._cancel:
                return False
            data = self.io.read_nonblocking(1024)
            if data:
                buf += data
                if ack and ack in buf:
                    return True
            time.sleep(0.01)
        return False


# =========================
# Tabs & Main Window
# =========================
class EditorTab(QWidget):
    def __init__(self, settings: Settings):
        super().__init__()
        self.settings = settings
        self.file_path: Optional[str] = None
        self.language = settings.default_language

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
        return os.path.basename(self.file_path) if self.file_path else "Untitled"

    def is_modified(self) -> bool:
        return self.editor.document().isModified()


class AdvancedIDEWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(f"{APP_NAME} v{VERSION}")
        self.resize(1300, 850)

        self.settings_mgr = SettingsManager()
        self.settings = self.settings_mgr.load()

        self.io = IOManager()
        self.upload_worker: Optional[UploadWorker] = None

        self.rx_total = self.tx_total = 0
        self._rx_last = self._tx_last = 0
        self.rx_kbs = self.tx_kbs = 0.0

        self.hex_rx_offset = self.hex_tx_offset = 0

        self.rx_worker = RXWorker(self.io)
        self.rx_worker.data_received.connect(self._on_rx)
        self.rx_worker.start()

        self.log_writer = LogWriter()
        self.logging_enabled = False
        self.log_file_path = ""

        self._build_ui()
        self._apply_theme()
        self._apply_terminal_limits()
        self.rate_timer = QTimer(self)
        self.rate_timer.timeout.connect(self._update_rates)
        self.rate_timer.start(1000)

        self._update_statusbar()
        self._new_tab()

    def _build_ui(self):
        self.setStatusBar(QStatusBar())

        mb = self.menuBar()
        file = mb.addMenu("File")
        file.addAction("New Tab", self._new_tab, "Ctrl+N")
        file.addAction("Open", self._open_file, "Ctrl+O")
        file.addAction("Save", self._save_file, "Ctrl+S")
        file.addAction("Save As", self._save_as_file, "Ctrl+Shift+S")
        file.addAction("Close Tab", self._close_current_tab, "Ctrl+W")

        cfg = mb.addMenu("Config")
        cfg.addAction("Settings", self._open_config)

        tools = mb.addMenu("Tools")
        tools.addAction("Upload Editor", self._upload_editor, "Ctrl+U")
        tools.addAction("Cancel Upload", self._cancel_upload)
        tools.addAction("Reset Counters", self._reset_counters)

        help_ = mb.addMenu("Help")
        help_.addAction("About", self._about)

        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(8, 8, 8, 8)
        root.setSpacing(8)

        # Top bar
        top = QHBoxLayout()
        top.setContentsMargins(4, 4, 4, 4)
        top.setSpacing(6)

        top.addWidget(QLabel("Mode"))
        self.mode_combo = QComboBox()
        self.mode_combo.addItems(["Serial", "TCP"])
        self.mode_combo.setCurrentText(self.settings.default_mode)
        self.mode_combo.currentIndexChanged.connect(self._update_mode_ui)
        top.addWidget(self.mode_combo)

        top.addWidget(QLabel("View"))
        self.view_combo = QComboBox()
        self.view_combo.addItems(["Text", "Hex", "Both"])
        self.view_combo.setCurrentText(self.settings.terminal_view)
        top.addWidget(self.view_combo)

        top.addWidget(QLabel("Port"))
        self.port_combo = QComboBox()
        self._refresh_ports()
        top.addWidget(self.port_combo)

        self.refresh_btn = QToolButton()
        self.refresh_btn.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_BrowserReload))
        self.refresh_btn.setFixedSize(28, 28)
        self.refresh_btn.clicked.connect(self._refresh_ports)
        top.addWidget(self.refresh_btn)

        top.addWidget(QLabel("Baud"))
        self.baud_combo = QComboBox()
        self.baud_combo.addItems(["9600", "19200", "38400", "57600", "115200", "230400", "460800", "921600"])
        self.baud_combo.setCurrentText(str(self.settings.default_baud))
        top.addWidget(self.baud_combo)

        top.addWidget(QLabel("EOL"))
        self.eol_combo = QComboBox()
        self.eol_combo.addItems(["None", "CR", "LF", "CRLF", "Custom"])
        self.eol_combo.setCurrentText(self.settings.eol)
        top.addWidget(self.eol_combo)

        self.ip_input = QLineEdit(self.settings.default_tcp_ip)
        self.ip_input.setPlaceholderText("IP")
        top.addWidget(self.ip_input)

        self.tcp_port_input = QLineEdit(str(self.settings.default_tcp_port))
        self.tcp_port_input.setPlaceholderText("Port")
        top.addWidget(self.tcp_port_input)

        self.connect_btn = QPushButton("Start")
        self.connect_btn.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_MediaPlay))
        self.connect_btn.clicked.connect(self._toggle_connect)
        top.addWidget(self.connect_btn)

        self.upload_btn = QPushButton("Upload")
        self.upload_btn.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_ArrowUp))
        self.upload_btn.clicked.connect(self._upload_editor)
        top.addWidget(self.upload_btn)

        top.addStretch()
        root.addLayout(top)

        # Main splitter
        self.split = QSplitter(Qt.Orientation.Vertical)
        root.addWidget(self.split, 1)

        self.tabs = QTabWidget()
        self.tabs.setTabsClosable(True)
        self.tabs.tabCloseRequested.connect(self._close_tab_index)
        self.tabs.currentChanged.connect(self._tab_changed)
        self.split.addWidget(self.tabs)

        # Bottom
        bottom = QWidget()
        bl = QVBoxLayout(bottom)
        bl.setContentsMargins(0, 0, 0, 0)

        cmd_row = QHBoxLayout()
        cmd_row.addWidget(QLabel(">"))
        self.cmd_input = QLineEdit()
        self.cmd_input.returnPressed.connect(self._send_line)
        cmd_row.addWidget(self.cmd_input, 1)
        send_btn = QPushButton("Send")
        send_btn.clicked.connect(self._send_line)
        cmd_row.addWidget(send_btn)
        bl.addLayout(cmd_row)

        self.term_tabs = QTabWidget()
        self.terminal_text = TerminalView()
        self.term_tabs.addTab(self.terminal_text, "Text")

        hex_cont = QWidget()
        hl = QHBoxLayout(hex_cont)
        self.hex_rx = TerminalView("#98c379")
        self.hex_tx = TerminalView("#d19a66")
        hl.addWidget(self.hex_rx)
        hl.addWidget(self.hex_tx)
        self.term_tabs.addTab(hex_cont, "HEX")

        log_cont = QWidget()
        ll = QVBoxLayout(log_cont)
        log_ctrl = QHBoxLayout()
        self.log_start_btn = QPushButton("Start Logging")
        self.log_start_btn.clicked.connect(self._toggle_logging)
        log_ctrl.addWidget(self.log_start_btn)
        self.log_ts_cb = QCheckBox("Timestamp")
        self.log_ts_cb.setChecked(True)
        log_ctrl.addWidget(self.log_ts_cb)
        log_select = QPushButton("Select File")
        log_select.clicked.connect(self._select_log_file)
        log_ctrl.addWidget(log_select)
        self.log_file_label = QLabel("No file")
        log_ctrl.addWidget(self.log_file_label)
        log_ctrl.addStretch()
        ll.addLayout(log_ctrl)
        self.log_view = TerminalView()
        ll.addWidget(self.log_view)
        self.term_tabs.addTab(log_cont, "Log")

        bl.addWidget(self.term_tabs, 1)

        self.progress = QProgressBar()
        self.progress.setFixedHeight(14)
        self.progress.setFormat("0/0")
        bl.addWidget(self.progress)

        self.split.addWidget(bottom)
        self.split.setStretchFactor(0, 3)
        self.split.setStretchFactor(1, 2)

    def _apply_theme(self):
        self.setStyleSheet("""
            QMainWindow { background: #1e1e1e; color: #d4d4d4; }
            QLabel { color: #d4d4d4; }
            QCheckBox { color: #d4d4d4; }
            QPlainTextEdit, QLineEdit, QComboBox {
                background: #252526; color: #d4d4d4; border: 1px solid #3a3a3a;
            }
            QPushButton {
                background: #0078d4; color: white; border: none; padding: 4px 10px;
                min-height: 22px; max-height: 26px;
            }
            QPushButton:hover { background: #1a8cff; }
            QToolButton { background: #252526; border: 1px solid #3a3a3a; }
            QTabWidget::pane { border: 1px solid #3a3a3a; }
            QTabBar::tab { background: #2d2d30; color: #d4d4d4; padding: 6px 12px; }
            QTabBar::tab:selected { background: #1e1e1e; border-bottom: 2px solid #0078d4; }
            QStatusBar { background: #252526; color: #d4d4d4; }
        """)

    def _apply_terminal_limits(self):
        n = self.settings.terminal_max_lines
        for w in (self.terminal_text, self.hex_rx, self.hex_tx, self.log_view):
            w.set_max_lines(n)

    def _new_tab(self):
        tab = EditorTab(self.settings)
        idx = self.tabs.addTab(tab, tab.title())
        self.tabs.setCurrentIndex(idx)
        tab.editor.document().modificationChanged.connect(self._refresh_tab_titles)

    def _current_tab(self) -> EditorTab:
        return self.tabs.currentWidget()

    def _refresh_tab_titles(self):
        for i in range(self.tabs.count()):
            tab = self.tabs.widget(i)
            title = tab.title()
            if tab.is_modified():
                title = "* " + title
            self.tabs.setTabText(i, title)

    def _close_tab_index(self, idx):
        if idx < 0:
            return
        tab = self.tabs.widget(idx)
        if tab.is_modified():
            if QMessageBox.question(self, "Close", f"Save changes to {tab.title()}?") != QMessageBox.Yes:
                return
        self.tabs.removeTab(idx)
        if self.tabs.count() == 0:
            self._new_tab()

    def _close_current_tab(self):
        self._close_tab_index(self.tabs.currentIndex())

    def _tab_changed(self, _):
        tab = self._current_tab()
        # You can sync language combo here if you add one

    def _open_file(self):
        path, _ = QFileDialog.getOpenFileName(self, "Open")
        if not path:
            return
        with open(path, encoding="utf-8") as f:
            self._current_tab().editor.setPlainText(f.read())
        tab = self._current_tab()
        tab.file_path = path
        tab.editor.document().setModified(False)
        self._refresh_tab_titles()

    def _save_file(self):
        tab = self._current_tab()
        if not tab.file_path:
            self._save_as_file()
            return
        with open(tab.file_path, "w", encoding="utf-8") as f:
            f.write(tab.editor.toPlainText())
        tab.editor.document().setModified(False)
        self._refresh_tab_titles()

    def _save_as_file(self):
        path, _ = QFileDialog.getSaveFileName(self, "Save As")
        if path:
            self._current_tab().file_path = path
            self._save_file()

    def _open_config(self):
        dlg = ConfigDialog(self, self.settings)
        if dlg.exec():
            dlg.apply()
            self.settings_mgr.save()
            self._apply_terminal_limits()
            self.view_combo.setCurrentText(self.settings.terminal_view)
            self.eol_combo.setCurrentText(self.settings.eol)

    def _refresh_ports(self):
        self.port_combo.clear()
        for p in serial.tools.list_ports.comports():
            self.port_combo.addItem(p.device)

    def _update_mode_ui(self):
        tcp = self.mode_combo.currentText() == "TCP"
        for w in (self.port_combo, self.baud_combo, self.refresh_btn):
            w.setVisible(not tcp)
        for w in (self.ip_input, self.tcp_port_input):
            w.setVisible(tcp)

    def _toggle_connect(self):
        if self.io.is_connected():
            self.io.disconnect()
            self.connect_btn.setText("Start")
            self.connect_btn.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_MediaPlay))
        else:
            try:
                if self.mode_combo.currentText() == "Serial":
                    self.io.connect_serial(self.port_combo.currentText(), int(self.baud_combo.currentText()))
                else:
                    self.io.connect_tcp(self.ip_input.text().strip(), int(self.tcp_port_input.text().strip()))
                self.connect_btn.setText("Stop")
                self.connect_btn.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_MediaStop))
            except Exception as e:
                QMessageBox.critical(self, "Connection", str(e))
        self._update_statusbar()

    def _on_rx(self, data: bytes):
        if not data:
            return
        self.rx_total += len(data)

        # HEX
        lines, self.hex_rx_offset = hex_dump_lines(data, self.hex_rx_offset)
        for line in lines:
            self.hex_rx.insertPlainText(line + "\n")

        decoded = data.decode("utf-8", errors="replace")
        text = decoded
        if self.settings.strip_ansi:
            text = ANSI_RE.sub("", text)
        if self.settings.normalize_crlf_for_display:
            text = text.replace("\r\n", "\n").replace("\r", "\n")

        ts = time.strftime("[%H:%M:%S] ") if self.settings.terminal_timestamp else ""
        view = self.settings.terminal_view

        if view in ("Text", "Both"):
            self.terminal_text.insertPlainText(ts + text)

        if view in ("Hex", "Both"):
            self.terminal_text.insertPlainText(ts + bytes_to_hex(data) + "\n")

        if self.logging_enabled:
            log_ts = time.strftime("[%Y-%m-%d %H:%M:%S] ") if self.log_ts_cb.isChecked() else ""
            self.log_writer.log(log_ts + text)
            self.log_view.insertPlainText(log_ts + text)

        if self.settings.terminal_autoscroll:
            for w in (self.terminal_text, self.hex_rx):
                if w.smart_should_autoscroll(True):
                    w.moveCursor(QTextCursor.MoveOperation.End)

        self._update_statusbar()

    def _send_line(self):
        line = self.cmd_input.text().strip()
        if not line or not self.io.is_connected():
            return
        try:
            payload = build_payload_from_line(line, self.settings)
            self.io.write(payload)
            self.tx_total += len(payload)

            self.terminal_text.insertPlainText("> " + line + "\n")

            lines, self.hex_tx_offset = hex_dump_lines(payload, self.hex_tx_offset)
            for l in lines:
                self.hex_tx.insertPlainText(l + "\n")

            self.cmd_input.clear()
            self._update_statusbar()
        except Exception as e:
            self.terminal_text.insertPlainText(f"[ERR] {e}\n")

    def _select_log_file(self):
        path, _ = QFileDialog.getSaveFileName(self, "Log File", "", "Text (*.txt)")
        if path:
            self.log_file_path = path
            self.log_file_label.setText(os.path.basename(path))

    def _toggle_logging(self):
        if self.logging_enabled:
            self.log_writer.stop_logging()
            self.logging_enabled = False
            self.log_start_btn.setText("Start Logging")
        else:
            if not self.log_file_path:
                QMessageBox.warning(self, "Logging", "Select file first")
                return
            self.log_writer.start_logging(self.log_file_path)
            self.logging_enabled = True
            self.log_start_btn.setText("Stop Logging")

    def _upload_editor(self):
        if not self.io.is_connected():
            QMessageBox.warning(self, "Upload", "Connect first")
            return
        if self.upload_worker and self.upload_worker.isRunning():
            return

        lines = self._current_tab().editor.toPlainText().splitlines()
        if not lines:
            return

        self.progress.setRange(0, len(lines))
        self.progress.setValue(0)

        self.rx_worker.set_paused(True)

        self.upload_worker = UploadWorker(self.io, self.settings, lines)
        self.upload_worker.progress.connect(lambda cur, tot: self.progress.setValue(cur))
        self.upload_worker.finished_ok.connect(lambda: (self.progress.setValue(len(lines)), self.terminal_text.insertPlainText("[OK] Upload finished\n"), self._finish_upload()))
        self.upload_worker.finished_fail.connect(lambda msg: (self.terminal_text.insertPlainText(f"[FAIL] {msg}\n"), self._finish_upload()))
        self.upload_worker.start()

        self.terminal_text.insertPlainText(f"[*] Uploading {len(lines)} lines...\n")

    def _cancel_upload(self):
        if self.upload_worker and self.upload_worker.isRunning():
            self.upload_worker.cancel()

    def _finish_upload(self):
        self.rx_worker.set_paused(False)

    def _reset_counters(self):
        self.rx_total = self.tx_total = self._rx_last = self._tx_last = 0
        self.rx_kbs = self.tx_kbs = 0.0
        self.hex_rx_offset = self.hex_tx_offset = 0
        self.hex_rx.clear()
        self.hex_tx.clear()
        self.terminal_text.clear()
        self.log_view.clear()
        self._update_statusbar()

    def _update_rates(self):
        rx_d = self.rx_total - self._rx_last
        tx_d = self.tx_total - self._tx_last
        self._rx_last = self.rx_total
        self._tx_last = self.tx_total
        self.rx_kbs = rx_d / 1024
        self.tx_kbs = tx_d / 1024
        self._update_statusbar()

    def _update_statusbar(self):
        conn = f"Serial {self.io.serial_conn.port}@{self.io.serial_conn.baudrate}" if self.io.serial_conn else \
               f"TCP {self.ip_input.text()}:{self.tcp_port_input.text()}" if self.io.tcp_sock else "Disconnected"
        self.statusBar().showMessage(f"{conn}  |  RX: {self.rx_total:,} B ({self.rx_kbs:.1f} KB/s)  TX: {self.tx_total:,} B ({self.tx_kbs:.1f} KB/s)")

    def _about(self):
        QMessageBox.about(self, "About", f"{APP_NAME} v{VERSION}\n{BUILD}\n\nThreaded RX • HEX view • Logging • Upload with ACK")

    def closeEvent(self, event):
        if any(tab.is_modified() for tab in (self.tabs.widget(i) for i in range(self.tabs.count()))):
            if QMessageBox.question(self, "Exit", "Unsaved tabs. Quit?") != QMessageBox.Yes:
                event.ignore()
                return
        self.rx_worker.stop()
        self.rx_worker.wait(500)
        self.io.disconnect()
        self.log_writer.stop_logging()
        self.settings_mgr.save()
        super().closeEvent(event)


if __name__ == "__main__":
    app = QApplication(sys.argv)
    win = AdvancedIDEWindow()
    win.show()
    sys.exit(app.exec())