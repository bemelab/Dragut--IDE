import importlib.util
import os
import socket
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

os.environ["QT_QPA_PLATFORM"] = "offscreen"
source = Path(__file__).resolve().parent / "dragut IDE.py"
spec = importlib.util.spec_from_file_location("dragut", source)
d = importlib.util.module_from_spec(spec)
sys.modules["dragut"] = d
spec.loader.exec_module(d)
app = d.QApplication.instance() or d.QApplication([])


class Stability(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        with patch.object(d, "_default_config_path", return_value=str(self.root / "cfg.json")):
            self.w = d.AdvancedIDEWindow()
        self.tab = self.w._current_tab()

    def tearDown(self):
        with patch.object(d.QMessageBox, "question", return_value=d.QMessageBox.StandardButton.Yes):
            self.w.close()
        app.processEvents()

    def test_open(self):
        self.tab.editor.insertPlainText("draft")
        path = self.root / "demo.bas"
        d.save_utf8(path, "10 END")
        with patch.object(d.QFileDialog, "getOpenFileName", return_value=(str(path), "")):
            self.w._open_file()
        self.assertEqual(self.tab.editor.toPlainText(), "draft")
        self.assertTrue(self.tab.is_modified())
        self.assertEqual(self.w._current_tab().editor.toPlainText(), "10 END")

    def test_save_failure(self):
        self.tab.editor.insertPlainText("draft")
        self.tab.file_path = "old"
        with patch.object(d.QMessageBox, "critical") as error:
            self.w._save_to_path(str(self.root / "missing" / "demo"))
            error.assert_called_once()
        self.assertEqual(self.tab.file_path, "old")
        self.assertTrue(self.tab.is_modified())

    def test_preflight(self):
        self.w.settings.esp32_reset_before_upload = True
        with patch.object(self.w.io_mgr, "is_connected", return_value=True), \
                patch.object(self.w.io_mgr, "write") as write, \
                patch.object(self.w, "_esp32_reset") as reset, \
                patch.object(d.QMessageBox, "warning") as warn:
            for text in ["", " \n", "41\nZZ"]:
                self.w.settings.send_mode = "HEX"
                self.tab.editor.setPlainText(text)
                self.w._upload_editor()
            self.assertEqual(warn.call_count, 3)
            reset.assert_not_called()
            write.assert_not_called()

    def test_settings(self):
        dlg = d.ConfigDialog(self.w, self.w.settings)
        dlg.send_mode.setCurrentText("HEX")
        dlg.delay_ms.setText("abc")
        with self.assertRaises(ValueError):
            dlg.apply_to_settings()
        self.assertEqual(self.w.settings.send_mode, "ASCII")
        dlg.delay_ms.setText("25")
        dlg.apply_to_settings()
        self.assertEqual(self.w.settings.delay_ms, 25)

    def test_stream(self):
        for byte in "çğ\r\nü".encode():
            self.w._on_rx_data(bytes([byte]))
        self.assertEqual(self.w.terminal_text.toPlainText(), "çğ\nü")

    def test_tcp_close(self):
        a, b = socket.socketpair()
        a.setblocking(False)
        self.w.io_mgr.tcp_sock = a
        b.close()
        for _ in range(100):
            if not self.w.io_mgr.is_connected():
                break
            time.sleep(0.01)
        self.assertFalse(self.w.io_mgr.is_connected())

    def test_log_drain(self):
        for label in ("a", "b"):
            path = self.root / label
            self.w.log_writer.start_logging(str(path))
            for _ in range(500):
                self.w.log_writer.log(label)
            self.w.log_writer.stop_logging()
            self.assertEqual(path.read_text(), label * 500)

    def worker(self):
        return d.UploadWorker(Mock(), d.Settings(ack_enabled=True, ack_timeout_ms=80), [b"A"])

    def test_ack(self):
        worker = self.worker()
        for data in [b"O", b"k.\r", b"\n"]:
            worker.ack_queue.put(data)
        worker._wait_for_ack()
        for data in [b"NOT OK\r\n", b"token\r\n", b"ok"]:
            worker.ack_queue.put(data)
            start = time.monotonic()
            with self.assertRaises(OSError):
                worker._wait_for_ack()
            self.assertLess(time.monotonic() - start, 0.5)

    def test_new_failure(self):
        worker = self.worker()
        worker.io_mgr.write.side_effect = OSError("failed")
        errors = []
        worker.finished_fail.connect(errors.append)
        worker.run()
        self.assertEqual(errors, ["failed"])
        worker.io_mgr.write.assert_called_once_with(b"NEW\r\n")

    def test_cancel(self):
        worker = self.worker()
        worker.cancel()
        worker.run()
        worker.io_mgr.write.assert_not_called()

    def test_decline_new(self):
        self.tab.editor.setPlainText("10 END")
        with patch.object(self.w.io_mgr, "is_connected", return_value=True), \
                patch.object(self.w.io_mgr, "write") as write, \
                patch.object(d.QMessageBox, "question", return_value=d.QMessageBox.StandardButton.No):
            self.w._upload_editor()
            write.assert_not_called()
            self.assertIsNone(self.w.upload_worker)

    def test_unverified(self):
        w = self.w
        w.settings.send_new_before_upload = False
        self.tab.editor.setPlainText("10 END")
        with patch.object(w.io_mgr, "is_connected", return_value=True), \
                patch.object(w.io_mgr, "write") as write:
            w._upload_editor()
            self.assertIsNone(w.rx_worker.ack_queue)
            self.assertTrue(w.upload_worker.wait(1000))
            app.processEvents()
            write.assert_called_once_with(b"10 END\r\n")
            self.assertIn("ACK disabled", w.terminal_text.toPlainText())

    def test_missing_new_ack(self):
        worker = self.worker()
        errors = []
        worker.finished_fail.connect(errors.append)
        worker.run()
        worker.io_mgr.write.assert_called_once_with(b"NEW\r\n")
        self.assertEqual(errors, ["ACK zaman aşımı"])

    def test_cancel_during_delay(self):
        worker = d.UploadWorker(Mock(), d.Settings(send_new_before_upload=False,
            delay_enabled=True, delay_ms=60000), [b"a", b"b"])
        worker.start()
        for _ in range(100):
            if worker.io_mgr.write.called:
                break
            time.sleep(0.01)
        worker.cancel()
        self.assertTrue(worker.wait(1000))
        worker.io_mgr.write.assert_called_once_with(b"a")

    def test_port_lock(self):
        w = self.w
        w.rx_worker.stop()
        w.rx_worker.wait()
        w.port_combo.clear()
        w.port_combo.addItems(["COM2", "COM3"])
        w.port_combo.setCurrentText("COM3")
        w.baud_combo.setCurrentText("9600")
        w.settings.esp32_reset_on_monitor_start = False
        device = Mock(port="COM3", baudrate=9600, is_open=True)
        with patch.object(d.serial, "Serial", return_value=device):
            w._connect()
        self.assertFalse(w.port_combo.isEnabled())
        self.assertFalse(w.refresh_btn.isEnabled())
        self.assertFalse(w.baud_combo.isEnabled())
        self.assertEqual(w.settings.last_port, "COM3")
        w.port_combo.setCurrentText("COM2")
        with patch.object(d.QMessageBox, "warning") as warn:
            w._upload_editor()
            warn.assert_called_once()
        device.write.assert_not_called()
        w._disconnect()
        self.assertTrue(w.port_combo.isEnabled())

    def test_ready_handshake(self):
        w = self.w
        w.rx_worker.stop()
        w.rx_worker.wait()
        w.port_combo.addItem("COM3")
        w.port_combo.setCurrentText("COM3")
        w.baud_combo.setCurrentText("9600")
        device = Mock(port="COM3", baudrate=9600, is_open=True)
        w.io_mgr.serial_conn = device
        self.tab.editor.setPlainText("112 PRINT 1\n113 END")
        def echo(data):
            w.rx_worker.ack_queue.put(data + b"Rea")
            w.rx_worker.ack_queue.put(b"dy.\r\n")
            return len(data)
        device.write.side_effect = echo
        with patch.object(d.QMessageBox, "question", return_value=d.QMessageBox.StandardButton.Yes):
            w._upload_editor()
        self.assertTrue(w.upload_worker.wait(1500))
        app.processEvents()
        self.assertEqual(device.write.call_count, 3)
        self.assertIn("Upload OK (ACK)", w.terminal_text.toPlainText())

    def test_end_to_end(self):
        w = self.w
        w.settings.ack_enabled = True
        self.tab.editor.setPlainText("10 END")
        a, b = socket.socketpair()
        a.setblocking(False)
        b.settimeout(2)
        self.addCleanup(b.close)
        w.io_mgr.tcp_sock = a
        with patch.object(d.QMessageBox, "question", return_value=d.QMessageBox.StandardButton.Yes):
            w._upload_editor()
        w._send_command("RUN")
        with b.makefile("rb") as reader:
            for packet in (b"NEW\r\n", b"10 END\r\n"):
                self.assertEqual(reader.readline(), packet)
                b.sendall(b"Ok.\r\n")
        self.assertTrue(w.upload_worker.wait(2000))
        app.processEvents()
        self.assertEqual(w.tx_total, 13)
        self.assertIn("Upload OK (ACK)", w.terminal_text.toPlainText())


if __name__ == "__main__":
    unittest.main()
