"""Offline integration tests. Set YAZEKA_ROOT to the interpreter project containing .pio/bridge.exe."""
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from test_dragut import d, app
from protocol1 import Transfer, canonical, crc, differences


class Bridge:
    def __init__(self, exe):
        self.proc = subprocess.Popen([str(exe)], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self.commands = []
        self.faults = []
        self.legacy = False
        self.patch = True
        self.echo = True
        self.consumer = None

    def is_connected(self):
        return self.proc.poll() is None

    def close(self):
        self.proc.stdin.close()
        self.proc.wait(timeout=3)
        self.proc.stdout.close()

    def write(self, data):
        assert data.endswith(b"\r")
        command = data[:-1]
        self.commands.append(command)
        fault = self.faults.pop(0) if command.startswith(b"@") and self.faults else ""
        if fault == "corrupt":
            command = command[:-1] + b"X"
        self.proc.stdin.write(command + b"\n")
        self.proc.stdin.flush()
        response = bytearray()
        while True:
            line = self.proc.stdout.readline()
            if not line:
                raise EOFError()
            response.extend(line)
            if line.strip() == b"Ready.":
                break
        if command in (b"ECHO OFF", b"ECHO ON"):
            self.echo = command == b"ECHO ON"
        if self.legacy and command == b"INFO":
            response = b"Unknown command\r\nReady.\r\n"
        if not self.patch and command == b"INFO":
            response = response.replace(b" PATCH", b"")
        if fault == "lost":
            return
        if fault == "wrong":
            response = b"ACK 99999\r\nReady.\r\n"
        if fault == "cancel":
            self.consumer.cancel()
        self.consumer.inbox.put(bytes(response[:-3]))
        self.consumer.inbox.put(bytes(response[-3:]))


class Validation(unittest.TestCase):
    def test_bounds(self):
        for text in (b"0 A", b"10 A\n10 B", b"20 A\n10 B", b"10 A ", b"10 " + b"A"*510,
                     b"2147483648 A", b"10 \xff"):
            with self.assertRaises(ValueError):
                canonical(text)
        self.assertEqual(crc(canonical(b"10 PRINT 1\r\n20 END")), b"092ECBF6")

    def test_session_limits(self):
        from protocol1 import Session, read_key
        from unittest.mock import patch
        with patch.object(Path, "read_bytes", return_value=b"deviceKey[32] = {1" + b",0"*31 + b"};"):
            key = read_key("fixture.h")
        self.assertEqual(key, bytes([1])+bytes(31))
        session = Session(key, b"0"*32)
        with self.assertRaises(ValueError):
            session.sign(b"LIST\rNEW")
        session.last -= 301
        with self.assertRaises(PermissionError):
            session.sign(b"LIST")

    def test_diff(self):
        self.assertEqual(differences(b"1 A\n3 B\n", b"2 C\n3 D\n"), "- 1 A\n+ 2 C\n- 3 B\n+ 3 D")


@unittest.skipUnless(os.getenv("YAZEKA_ROOT"), "Set YAZEKA_ROOT for C++ bridge tests")
class Protocol(unittest.TestCase):
    def setUp(self):
        self.root = Path(os.environ["YAZEKA_ROOT"])
        self.bridge = Bridge(self.root / ".pio" / os.getenv("YAZEKA_BRIDGE", "bridge.exe"))
        self.addCleanup(self.bridge.close)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "source.bas"

    def perform(self, action, source="", fail=False):
        job = Transfer(self.bridge, action, source, self.path)
        job.timeout = 0.12
        self.bridge.consumer = job
        job.run()
        self.assertEqual(bool(job.error), fail, job.error)
        return job

    def test_patch(self):
        src = (self.root / "test progs/programs/complex_algorithms.bas").read_text()
        self.perform("Upload", src)
        rows = src.splitlines()
        number = rows[0].split()[0]
        rows[0] = number + " REM modified"
        del rows[1]
        rows.append("10001 END")
        edited = "\n".join(rows)
        self.bridge.faults = ["lost"]
        job = self.perform("Upload", edited)
        self.assertEqual(job.mode, "PATCH (3 işlem)")
        self.assertEqual(job.backup.read_bytes(), canonical(src.encode()))
        self.assertEqual(self.perform("Download").download, edited + "\n")
        self.bridge.patch = False
        self.assertEqual(self.perform("Upload", src).mode, "Tam yükleme")

    def test_auth(self):
        bridge = Bridge(self.root / ".pio/authbridge.exe")
        self.addCleanup(bridge.close)
        self.bridge = bridge
        def login(key):
            job = Transfer(bridge, "Login")
            job.login_key = key
            bridge.consumer = job
            job.run()
            return job
        # Public fixture from the Windows host bridge.
        auth = login(bytes([1]) + bytes(31))
        self.assertFalse(auth.error, auth.error)
        source = "10 PRINT 1\n20 PRINT 2\n30 PRINT 3\n40 END\n"
        self.perform("Upload", source)
        updated = source.replace("PRINT 1", "PRINT 9")
        self.assertIn("PATCH", self.perform("Upload", updated).mode)
        self.assertEqual(self.perform("Download").download, updated)
        self.perform("Logout")
        self.assertIsNone(bridge.session)
        self.assertEqual(bridge.commands[:2], [b"AUTH STATUS", b"LOGIN"])
        for i, command in enumerate(bridge.commands[2:]):
            self.assertTrue(command.startswith(f"!{i:08x} ".encode()))
        self.assertTrue(login(bytes(32)).error)
        self.assertIsNone(bridge.session)

    def test_reference(self):
        old = b""
        for name, count, digest in (("factorial5000", 25, b"CE2DBDD9"),
                                    ("complex_algorithms", 448, b"BD0D9EF6")):
            source = (self.root / "test progs" / "programs" / (name + ".bas")).read_text()
            data = canonical(source.encode())
            self.assertEqual((len(data.splitlines()), crc(data)), (count, digest))
            self.bridge.faults = ["corrupt", "lost", "wrong"]
            job = self.perform("Upload", source)
            self.assertEqual(job.backup.read_bytes(), old)
            self.assertEqual(self.perform("Download").download.encode(), data)
            self.assertFalse(self.perform("Verify", source).diff)
            self.assertTrue(self.perform("Diff", "1 END").diff)
            self.assertIsNone(self.perform("Upload", source).backup)
            self.assertIn(digest.decode(), self.perform("CRC32").result)
            self.assertIn(f"LINES {count}", self.perform("INFO/SIZE").result)
            self.assertTrue(self.bridge.echo)
            old = data
        self.assertNotIn(b"NEW", self.bridge.commands)
        self.assertEqual(self.bridge.commands.count(b"UPLOAD END"), 2)

    def test_abort(self):
        original = "10 END\n"
        self.perform("Upload", original)
        for faults in (["cancel"], ["corrupt"]*4):
            self.bridge.faults = faults
            self.perform("Upload", "1 END\n2 END", True)
            self.assertEqual(self.bridge.commands[-2:], [b"UPLOAD ABORT", b"ECHO ON"])
            self.assertEqual(self.perform("Download").download, original)

    def test_invalid_upload_sends_nothing(self):
        for text in ("", "10 A\n10 B", "BAD"):
            self.perform("Upload", text, True)
        self.assertEqual(self.bridge.commands, [])

    def test_unsupported_protocol(self):
        self.perform("ECHO OFF")
        self.perform("Download")
        self.assertFalse(self.bridge.echo)
        self.perform("ECHO ON")
        self.bridge.legacy = True
        self.perform("Upload", "10 END", True)
        self.assertTrue(self.bridge.echo)
        self.assertFalse(any(cmd.startswith(b"UPLOAD") for cmd in self.bridge.commands))

    def test_backup_failure(self):
        self.path.write_text("not a directory")
        self.path = self.path / "blocked.bas"
        self.perform("Upload", "10 END", True)
        self.assertFalse(any(cmd.startswith(b"UPLOAD") for cmd in self.bridge.commands))
        self.assertTrue(self.bridge.echo)

    def test_disasm(self):
        empty = self.perform("DISASM")
        self.assertEqual(empty.disasm, ("", ""))
        self.assertEqual(self.bridge.commands, [b"DISASM"])
        self.perform("Upload", "10 LET A=2+3*4\n20 PRINT A\n30 END")
        self.perform("ECHO OFF")
        job = self.perform("DISASM")
        self.assertIn("10 12 LET A=2+3*4", job.disasm[0])
        self.assertFalse(self.bridge.echo)
        self.assertEqual(self.perform("Download").download, "10 LET A=2+3*4\n20 PRINT A\n30 END\n")

    def test_gui(self):
        with patch.object(d, "_default_config_path", return_value=str(self.path.with_suffix(".json"))):
            w = d.AdvancedIDEWindow()
        try:
            w.show()
            app.processEvents()
            tab = w._current_tab()
            tab.file_path = str(self.path)
            source = canonical((self.root / "test progs" / "programs" / "complex_algorithms.bas").read_bytes()).decode()
            tab.editor.insertPlainText(source)
            w.port_combo.addItem("SIM")
            w.port_combo.setCurrentText("SIM")
            w.baud_combo.setCurrentText("9600")
            from unittest.mock import Mock
            device = Mock(port="SIM", baudrate=9600, is_open=True)
            pending = []
            device.read.side_effect = lambda size: pending.pop(0) if pending else b""
            def write(data):
                self.bridge.consumer = Mock(inbox=Mock(put=pending.append))
                self.bridge.write(data)
                return len(data)
            device.write.side_effect = write
            w.io_mgr.serial_conn = device
            w._on_rx_data(b"Ready.\r\n")
            ticks = []
            timer = d.QTimer(w)
            timer.timeout.connect(lambda: ticks.append(time.monotonic()))
            timer.start(50)
            for action in ("Upload", "Verify", "Download", "DISASM"):
                with patch.object(d.QMessageBox, "question", return_value=d.QMessageBox.StandardButton.Yes):
                    w._protocol(action)
                end = time.monotonic()+30
                while w.transfer is not None and time.monotonic()<end:
                    app.processEvents()
                    time.sleep(.005)
                self.assertIsNone(w.transfer)
                self.assertNotIn("Hata", w.protocol_label.text())
            dialog = next(x for x in w.findChildren(d.QDialog) if x.windowTitle().startswith("DISASM"))
            views = dialog.findChildren(d.QPlainTextEdit)
            self.assertEqual(len(views), 2)
            self.assertTrue(all(view.isReadOnly() for view in views))
            self.assertTrue(any("9999 05 END" in view.toPlainText() for view in views))
            self.assertGreater(len(ticks), 10)
            self.assertIsNot(tab, w._current_tab())
            self.assertTrue(tab.is_modified())
            self.assertEqual(w._current_tab().editor.toPlainText(), source)
            device.open.assert_not_called()
            device.close.assert_not_called()
        finally:
            with patch.object(d.QMessageBox, "question", return_value=d.QMessageBox.StandardButton.Yes):
                w.close()
            app.processEvents()
