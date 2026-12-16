# ============================================================
# Dragut IDE
# Version : 1.1.1
# Build   : 2026-02-17 00:30
# License : MIT
# ============================================================

import sys
import os
import socket
import time
import re
import serial
import serial.tools.list_ports

from PyQt6.QtWidgets import *
from PyQt6.QtCore import *
from PyQt6.QtGui import *

# =========================
# Utility
# =========================

def parse_custom_eol(text):
    text = text.strip()
    if not text:
        return b""

    tokens = re.split(r"[ ,]+", text)
    out = b""

    for t in tokens:
        if t == r"\n":
            out += b"\n"
        elif t == r"\r":
            out += b"\r"
        elif t == r"\t":
            out += b"\t"
        elif t.startswith(r"\x") and len(t) == 4:
            out += bytes([int(t[2:], 16)])
        elif t.startswith("0x"):
            out += bytes([int(t[2:], 16)])
        elif t.isdigit():
            out += bytes([int(t)])
        elif len(t) == 1:
            out += t.encode()
        else:
            raise ValueError("Invalid custom EOL token: " + t)

    return out


# =========================
# Terminal View
# =========================

class TerminalView(QTextEdit):
    def __init__(self):
        super().__init__()
        self.setReadOnly(True)
        self.setFont(QFont("Consolas", 10))

    def contextMenuEvent(self, event):
        menu = QMenu(self)

        copy_action = menu.addAction("Copy")
        select_action = menu.addAction("Select All")
        menu.addSeparator()
        clear_action = menu.addAction("Clear")
        save_action = menu.addAction("Save Log")

        action = menu.exec(event.globalPos())

        if action == copy_action:
            self.copy()
        elif action == select_action:
            self.selectAll()
        elif action == clear_action:
            self.clear()
        elif action == save_action:
            path, _ = QFileDialog.getSaveFileName(self, "Save Log", "", "Text (*.txt)")
            if path:
                with open(path, "w", encoding="utf-8") as f:
                    f.write(self.toPlainText())


# =========================
# Main Window
# =========================

class DragutIDE(QMainWindow):
    def __init__(self):
        super().__init__()

        self.setWindowTitle("Dragut IDE v1.1.1")
        self.resize(1200, 800)

        self.serial_conn = None
        self.tcp_conn = None

        self.build_ui()
        self.apply_theme()

        self.rx_timer = QTimer()
        self.rx_timer.timeout.connect(self.poll_rx)
        self.rx_timer.start(30)

    # =========================
    # UI
    # =========================

    def build_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)

        # Top bar
        top = QHBoxLayout()

        self.mode = QComboBox()
        self.mode.addItems(["Serial", "TCP"])
        self.mode.currentIndexChanged.connect(self.update_mode)
        top.addWidget(self.mode)

        self.port_combo = QComboBox()
        self.refresh_ports()
        top.addWidget(self.port_combo)

        self.baud = QComboBox()
        self.baud.addItems(["9600","19200","38400","57600","115200"])
        self.baud.setCurrentText("115200")
        top.addWidget(self.baud)

        self.ip = QLineEdit("127.0.0.1")
        self.port_tcp = QLineEdit("9000")

        top.addWidget(self.ip)
        top.addWidget(self.port_tcp)

        self.connect_btn = QPushButton("Connect")
        self.connect_btn.clicked.connect(self.toggle_connection)
        top.addWidget(self.connect_btn)

        self.upload_btn = QPushButton("Upload")
        self.upload_btn.clicked.connect(self.upload_text)
        top.addWidget(self.upload_btn)

        root.addLayout(top)

        # Splitter
        self.splitter = QSplitter(Qt.Orientation.Vertical)
        root.addWidget(self.splitter)

        # Editor
        self.editor = QPlainTextEdit()
        self.editor.setFont(QFont("Consolas", 11))
        self.splitter.addWidget(self.editor)

        # Terminal tabs
        self.tabs = QTabWidget()

        self.tab_all = TerminalView()
        self.tab_serial = TerminalView()
        self.tab_tcp = TerminalView()
        self.tab_hex = TerminalView()

        self.tabs.addTab(self.tab_all, "Terminal")
        self.tabs.addTab(self.tab_serial, "Serial")
        self.tabs.addTab(self.tab_tcp, "TCP")
        self.tabs.addTab(self.tab_hex, "HEX")

        self.splitter.addWidget(self.tabs)
        self.splitter.setStretchFactor(0, 3)
        self.splitter.setStretchFactor(1, 1)

        # Command row
        cmd_row = QHBoxLayout()

        self.cmd = QLineEdit()
        self.cmd.returnPressed.connect(self.send_command)
        cmd_row.addWidget(self.cmd)

        self.send_btn = QPushButton("Send")
        self.send_btn.clicked.connect(self.send_command)
        cmd_row.addWidget(self.send_btn)

        root.addLayout(cmd_row)

        # Progress
        self.progress = QProgressBar()
        self.progress.setFixedHeight(14)
        self.progress.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.progress.setFormat("0/0")
        root.addWidget(self.progress)

        # Ctrl+J toggle
        toggle = QAction(self)
        toggle.setShortcut("Ctrl+J")
        toggle.triggered.connect(self.toggle_panel)
        self.addAction(toggle)

        self.update_mode()

    def apply_theme(self):
        self.setStyleSheet("""
        QMainWindow { background: #1e1e1e; }
        QPlainTextEdit, QTextEdit {
            background: #1e1e1e;
            color: #d4d4d4;
        }
        QLineEdit, QComboBox {
            background: #252526;
            color: #d4d4d4;
        }
        QPushButton {
            background: #0e639c;
            color: white;
        }
        QTabBar::tab { background: #2d2d30; color: #d4d4d4; }
        QTabBar::tab:selected { background: #252526; }
        """)

    # =========================
    # Connection
    # =========================

    def refresh_ports(self):
        self.port_combo.clear()
        for p in serial.tools.list_ports.comports():
            self.port_combo.addItem(p.device)

    def update_mode(self):
        is_tcp = self.mode.currentText() == "TCP"
        self.port_combo.setVisible(not is_tcp)
        self.baud.setVisible(not is_tcp)
        self.ip.setVisible(is_tcp)
        self.port_tcp.setVisible(is_tcp)

    def toggle_connection(self):
        if self.serial_conn or self.tcp_conn:
            self.disconnect()
        else:
            self.connect()

    def connect(self):
        try:
            if self.mode.currentText() == "Serial":
                port = self.port_combo.currentText()
                baud = int(self.baud.currentText())
                self.serial_conn = serial.Serial(port, baud, timeout=0)
                self.log(self.tab_serial, f"Connected {port}")
            else:
                ip = self.ip.text()
                port = int(self.port_tcp.text())
                self.tcp_conn = socket.socket()
                self.tcp_conn.connect((ip, port))
                self.tcp_conn.setblocking(False)
                self.log(self.tab_tcp, f"Connected {ip}:{port}")

            self.connect_btn.setText("Disconnect")
        except Exception as e:
            QMessageBox.critical(self, "Error", str(e))

    def disconnect(self):
        if self.serial_conn:
            self.serial_conn.close()
            self.serial_conn = None
        if self.tcp_conn:
            self.tcp_conn.close()
            self.tcp_conn = None

        self.connect_btn.setText("Connect")

    # =========================
    # RX
    # =========================

    def poll_rx(self):
        try:
            data = b""
            if self.serial_conn:
                data = self.serial_conn.read(4096)
            elif self.tcp_conn:
                try:
                    data = self.tcp_conn.recv(4096)
                except BlockingIOError:
                    return

            if data:
                text = data.decode(errors="ignore")
                self.log(self.tab_all, text)
                if self.serial_conn:
                    self.log(self.tab_serial, text)
                else:
                    self.log(self.tab_tcp, text)

                self.tab_hex.append(" ".join(f"{b:02X}" for b in data))

        except:
            pass

    # =========================
    # TX
    # =========================

    def send_command(self):
        if not (self.serial_conn or self.tcp_conn):
            return

        text = self.cmd.text()
        if not text:
            return

        payload = text.encode() + b"\r\n"

        if self.serial_conn:
            self.serial_conn.write(payload)
        else:
            self.tcp_conn.sendall(payload)

        self.tab_all.append("> " + text)
        self.cmd.clear()

    # =========================
    # Upload
    # =========================

    def upload_text(self):
        if not (self.serial_conn or self.tcp_conn):
            return

        lines = self.editor.toPlainText().splitlines()
        total = len(lines)
        self.progress.setMaximum(total)
        self.progress.setValue(0)
        self.progress.setFormat(f"0/{total}")

        for i, line in enumerate(lines):
            payload = line.encode() + b"\r\n"

            if self.serial_conn:
                self.serial_conn.write(payload)
            else:
                self.tcp_conn.sendall(payload)

            self.progress.setValue(i+1)
            self.progress.setFormat(f"{i+1}/{total}")
            QApplication.processEvents()

        self.tab_all.append("Upload done")

    # =========================

    def log(self, widget, text):
        widget.append(text.strip())


# =========================
# Main
# =========================

def main():
    app = QApplication(sys.argv)
    win = DragutIDE()
    win.show()
    sys.exit(app.exec())

if __name__ == "__main__":
    main()
