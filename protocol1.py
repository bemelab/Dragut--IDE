"""yaZEKA protocol 1. The IDE's RXWorker remains the only serial reader."""
import os
import queue
import re
import threading
import time
import zlib
from datetime import datetime
from pathlib import Path

from PyQt6.QtCore import QThread, pyqtSignal


def crc(data):
    return f"{zlib.crc32(data):08X}".encode()


def canonical(data):
    rows = data.splitlines()
    if len(rows) > 1000:
        raise ValueError("En fazla 1000 satır")
    previous = 0
    for index, row in enumerate(rows, 1):
        m = re.fullmatch(rb"([1-9][0-9]{0,9}) ([!-~][ -~]*)", row)
        if not m or len(row) > 512 or row.endswith(b" "):
            raise ValueError(f"Satır {index}: numara, boşluk, ASCII metin gerekli (en çok 512 bayt)")
        if not previous < int(m[1]) <= 2147483647:
            raise ValueError(f"Satır {index}: numara sıralaması veya aralığı geçersiz")
        previous = int(m[1])
    return b"".join(row + b"\n" for row in rows)


def differences(remote, local):
    def lines(data):
        return {int(row.split()[0]): row.decode() for row in data.splitlines()}
    a, b = lines(remote), lines(local)
    diff = []
    for n in sorted(a.keys() | b.keys()):
        if n not in a:
            diff.append("+ " + b[n])
        elif n not in b:
            diff.append("- " + a[n])
        elif a[n] != b[n]:
            diff.extend(["- " + a[n], "+ " + b[n]])
    return "\n".join(diff)


class Transfer(QThread):
    status = pyqtSignal(str)
    sent = pyqtSignal(int)
    progress = pyqtSignal(int, int)

    def __init__(self, io, action, source="", path=None):
        super().__init__()
        self.io = io
        self.action = action
        self.source = source
        self.path = Path(path) if path else Path.home() / "Dragut Backups" / "device.bas"
        self.inbox = queue.Queue(1024)
        self.overflow = threading.Event()
        self.cancelled = threading.Event()
        self.timeout = 5
        self.result = self.error = self.diff = ""
        self.download = self.backup = None
        self.cleanup = False

    def cancel(self):
        self.cancelled.set()

    def check(self, receiving=False):
        if not self.io.is_connected():
            raise ConnectionError("Bağlantı kesildi")
        if not self.cleanup:
            if not receiving and self.cancelled.is_set():
                raise InterruptedError("İptal edildi")
            if self.overflow.is_set():
                raise BufferError("RX kuyruğu doldu")

    def request(self, command):
        self.check()
        self.io.write(command + b"\r")
        self.sent.emit(len(command) + 1)
        deadline = time.monotonic() + self.timeout
        data = bytearray()
        while True:
            # Finish this response before ABORT or ECHO to keep framing aligned.
            self.check(receiving=True)
            try:
                chunk = self.inbox.get(timeout=0.05)
            except queue.Empty:
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"{command[:12]!r}: Ready. zaman aşımı")
                continue
            deadline = time.monotonic() + self.timeout
            data.extend(chunk)
            if len(data) > 600000:
                raise ValueError("Yanıt sınırı aşıldı")
            if data.endswith((b"Ready.\r\n", b"Ready.\n")):
                lines = bytes(data).replace(b"\r\n", b"\n").split(b"\n")
                if lines[-2] == b"Ready.":
                    return b"\n".join(lines[:-2]) + (b"\n" if len(lines) > 2 else b"")

    def expect(self, command, expected):
        reply = self.request(command)
        if reply != expected + b"\n":
            raise RuntimeError(f"{command[:14]!r}: {reply[:120]!r}")

    def read_program(self):
        self.status.emit("LIST • CRC32 kontrolü")
        raw = self.request(b"LIST")
        if canonical(raw) != raw:
            raise ValueError("Geçersiz LIST")
        digest = crc(raw)
        self.expect(b"CRC32", b"CRC32 " + digest)
        self.expect(b"VERIFY " + digest, b"VERIFIED " + digest)
        return raw

    def store_backup(self, remote):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        path = self.path.with_suffix(datetime.now().strftime(".%Y%m%d-%H%M%S-%f.bak.bas"))
        with path.open("xb") as out:
            out.write(remote)
            out.flush()
            os.fsync(out.fileno())
        if path.read_bytes() != remote:
            raise IOError("Yedek doğrulanamadı")
        self.backup = path
        self.status.emit(f"Yedek: {path}")

    def upload(self, data):
        digest = crc(data)
        rows = data.splitlines(True)
        ending = False
        try:
            self.expect(b"UPLOAD BEGIN " + digest, b"UPLOAD READY")
            for i, row in enumerate(rows, 1):
                frame = b"@" + crc(row) + b" " + row[:-1]
                ack = b"ACK " + row.split()[0]
                for attempt in range(4):
                    try:
                        self.expect(frame, ack)
                        break
                    except (RuntimeError, TimeoutError):
                        if attempt == 3:
                            raise
                        self.status.emit(f"Satır {i} • tekrar {attempt+1}/3")
                self.progress.emit(i, len(rows))
            self.check()
            ending = True
            self.expect(b"UPLOAD END", b"VERIFIED " + digest)
        except Exception as exc:
            self.cleanup = True
            try:
                self.request(b"UPLOAD ABORT")
            except Exception as abort_error:
                self.status.emit(f"ABORT: {abort_error}")
            if ending:
                raise RuntimeError(f"Sonuç belirsiz. Tekrar yüklemeden Verify kullanın. {exc}") from exc
            raise
        self.status.emit("UPLOAD END doğrulandı • LIST okunuyor")
        if self.read_program() != data:
            raise ValueError("Yükleme sonrası LIST farklı")

    def execute(self):
        action = self.action
        local = None
        if action in ("Upload", "Verify", "Diff"):
            local = canonical(self.source.encode("utf8"))
            if action == "Upload" and not local:
                raise ValueError("Boş yükleme reddedildi")
        self.status.emit("ECHO sorgulanıyor")
        state = self.request(b"ECHO")
        if state not in (b"ECHO\nECHO ON\n", b"ECHO OFF\n"):
            raise RuntimeError("ECHO desteklenmiyor. Eski cihaz için Legacy Upload kullanın.")
        enabled = state.endswith(b"ON\n")
        if action in ("ECHO ON", "ECHO OFF"):
            if enabled != (action == "ECHO ON"):
                self.expect(action.encode(), b"ECHO OFF\nECHO OFF" if enabled else b"ECHO ON")
            return action
        try:
            if enabled:
                self.expect(b"ECHO OFF", b"ECHO OFF\nECHO OFF")
            info = self.request(b"INFO")
            if b" PROTOCOL 1 " not in info:
                raise ValueError("Protokol 1 bulunamadı. Otomatik eski yükleme yapılmadı.")
            if action == "INFO/SIZE":
                return (info + self.request(b"SIZE")).decode().strip()
            if action == "CRC32":
                reply = self.request(b"CRC32")
                if not re.fullmatch(rb"CRC32 [A-F0-9]{8}\n", reply):
                    raise ValueError("CRC32 yanıtı geçersiz")
                return reply.decode().strip()
            remote = self.read_program()
            summary = f"{len(remote.splitlines())} satır • CRC32 {crc(remote).decode()}"
            if action == "Download":
                self.download = remote.decode()
                return "Download • " + summary
            if local == remote:
                return "Aynı program • aktarım gerekmedi • " + summary
            if action in ("Verify", "Diff"):
                self.diff = differences(remote, local)
                return "Farklı • cihaz " + summary + " • editör " + crc(local).decode()
            if action != "Upload":
                raise ValueError(action)
            self.store_backup(remote)
            self.upload(local)
            return f"Doğrulandı • {len(local.splitlines())} satır • CRC32 {crc(local).decode()}"
        finally:
            if enabled:
                self.cleanup = True
                try:
                    self.expect(b"ECHO ON", b"ECHO ON")
                except Exception as exc:
                    self.error = f"ECHO ON geri yüklemesi doğrulanamadı: {exc}"

    def run(self):
        try:
            self.result = self.execute()
        except Exception as exc:
            self.error = f"{exc} {self.error}".strip()
