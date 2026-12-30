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

    def test_theme_switch(self):
        w = self.w
        self.tab.editor.insertPlainText("10 END")
        w.terminal_text.setPlainText("Ready.")
        for name in ("Arctic", "Carbon", "Midnight"):
            w.theme_actions[name].trigger()
            self.assertEqual(w.settings.theme, name)
            self.assertEqual(d.SettingsManager(w.settings_mgr.path).load().theme, name)
            self.assertEqual(w.files.isHidden(), name != "Arctic")
            self.assertEqual(w.main_split.orientation() == d.Qt.Orientation.Horizontal, name == "Carbon")
            self.assertEqual(self.tab.editor.toPlainText(), "10 END")
            self.assertTrue(self.tab.is_modified())
            self.assertEqual(w.terminal_text.toPlainText(), "Ready.")
            self.assertEqual(self.tab.editor.colors, d.THEMES[name])
        w._new_tab()
        w._select_theme("Arctic")
        w.files.setCurrentRow(0)
        self.assertIs(w._current_tab(), self.tab)
        self.assertEqual(w.files.count(), 2)

    def test_theme_settings(self):
        w = self.w
        dlg = d.ConfigDialog(w, w.settings)
        dlg.theme_combo.setCurrentText("Carbon")
        dlg.reject()
        self.assertEqual(w.settings.theme, "Midnight")
        dlg.accept()
        self.assertEqual(w.settings.theme, "Carbon")
        w._apply_theme()
        self.assertTrue(w.theme_actions["Carbon"].isChecked())

    def test_inspector_theme(self):
        from types import SimpleNamespace
        w = self.w
        w.transfer = SimpleNamespace(error="", diff="", download=None, disasm=("10 05 END", ""),
                                     result="OK", backup=None, deleteLater=lambda: None)
        w._protocol_done()
        self.assertFalse(w.inspector.isWindow())
        w._select_theme("Carbon")
        self.assertTrue(w.inspector.isWindow())
        w._select_theme("Midnight")
        self.assertFalse(w.inspector.isWindow())
        w.inspector.close()
        app.processEvents()
        self.assertIsNone(w.inspector)
        w._select_theme("Arctic")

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

    def test_single_upload(self):
        buttons = [b for b in self.w.findChildren(d.QPushButton) if "Upload" in b.text()]
        self.assertEqual([b.text() for b in buttons], ["Upload"])
        with patch.object(self.w, "_protocol") as action:
            self.assertFalse(buttons[0].isEnabled())
            self.basic_device()
            self.w._on_rx_data(b"Ready.\r\n")
            self.assertTrue(buttons[0].isEnabled())
            buttons[0].click()
            action.assert_called_once_with("Upload")
        self.assertFalse(hasattr(d, "UploadWorker"))

    def test_terminal(self):
        s = self.w.settings
        s.eol = "CRLF"
        self.assertEqual(d.build_payload_from_line("RUN", s), b"RUN\r\n")
        s.send_mode = "HEX"
        s.eol = "Custom"
        s.custom_eol = "0x03"
        self.assertEqual(d.build_payload_from_line("41 42", s), b"AB\x03")

    def test_preferences(self):
        path = self.root / "old.json"
        path.write_text('{"ack_enabled":true,"default_baud":19200}')
        mgr = d.SettingsManager(str(path))
        self.assertEqual(mgr.load().default_baud, 19200)
        self.assertFalse(hasattr(mgr.settings, "ack_enabled"))
        mgr.save()
        self.assertTrue(d.json.loads(path.read_text())["ack_enabled"])

    def test_settings(self):
        dlg = d.ConfigDialog(self.w, self.w.settings)
        dlg.send_mode.setCurrentText("HEX")
        dlg.term_max_lines.setText("abc")
        with self.assertRaises(ValueError):
            dlg.apply_to_settings()
        self.assertEqual(self.w.settings.send_mode, "ASCII")
        dlg.term_max_lines.setText("2500")
        dlg.apply_to_settings()
        self.assertEqual(self.w.settings.terminal_max_lines, 2500)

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

    def basic_device(self):
        w = self.w
        w.rx_worker.stop()
        w.rx_worker.wait()
        w.port_combo.addItem("SIM")
        w.port_combo.setCurrentText("SIM")
        w.baud_combo.setCurrentText("9600")
        device = Mock(port="SIM", baudrate=9600, is_open=True)
        device.write.side_effect = len
        w.io_mgr.serial_conn = device
        w._set_console_state("UNKNOWN")
        return device

    def test_rate_sync(self):
        w = self.w
        device = self.basic_device()
        w._scan_rates(115200)
        device.write.assert_called_with(b"\0")
        w._on_rx_data(b"\x02YZB 9600 READY\x03")
        self.assertFalse(w.upload_button.isEnabled())
        from PyQt6.QtTest import QTest
        QTest.qWait(390)
        self.assertEqual(device.baudrate, 9600)
        w._on_rx_data(b"\x02YZB 9600 READY\x03")
        self.assertTrue(w.baud_combo.isEnabled())
        for rate in d.RATES:
            w.settings.save_baud = rate == 115200
            w._select_rate(w.baud_combo.findText(str(rate)))
            device.write.assert_called_with(f"BAUD {rate}\r".encode())
            self.assertFalse(w.upload_button.isEnabled())
            for b in f"\x02YZB SWITCH {rate}\x03".encode():
                w._on_rx_data(bytes([b]))
            self.assertEqual(device.baudrate, rate)
            device.write.assert_called_with(b"\x07" if w.settings.save_baud else b"\x06")
            w._on_rx_data(f"\x02YZB OK {rate}\x03".encode())
            self.assertTrue(w.upload_button.isEnabled())
            self.assertEqual(w.baud_combo.currentText(), str(rate))
        w._select_rate(0)
        w._rate_timeout()
        w._rate_timeout()
        w._on_rx_data(b"\x02YZB 9600 INPUT\x03")
        self.assertFalse(w.baud_combo.isEnabled())
        self.assertFalse(w.upload_button.isEnabled())

    def test_auto_status(self):
        w = self.w
        device = self.basic_device()
        self.assertTrue(w.probe_timer.isActive())
        w._probe_status()
        device.write.assert_called_once_with(b"\x05")
        for byte in b"\x02YZ1 READY\x03":
            w._on_rx_data(bytes([byte]))
        self.assertTrue(w.upload_button.isEnabled())
        self.assertFalse(w.probe_timer.isActive())
        self.assertEqual(w.terminal_text.toPlainText(), "")
        w.btn_run.click()
        w._on_rx_data(b"N=\x02YZ1 IN")
        w._on_rx_data(b"PUT\x03")
        self.assertEqual(w.console_state, "INPUT")
        self.assertTrue(w.terminal_text.toPlainText().endswith("N="))
        self.assertFalse(w.upload_button.isEnabled())
        w._on_rx_data(b"\x02YZ1 RUNNING\x03\x02YZ1 READY\x03")
        self.assertTrue(w.upload_button.isEnabled())
        device.write.reset_mock()
        w._probe_status()
        device.write.assert_not_called()

    def test_probe_fallback(self):
        w = self.w
        device = self.basic_device()
        for _ in range(5):
            w._probe_status()
        self.assertEqual(device.write.call_count, 3)
        self.assertFalse(w.upload_button.isEnabled())
        w.settings.auto_status = False
        w._probe_status()
        self.assertEqual(device.write.call_count, 3)

    def test_input_guard(self):
        w = self.w
        device = self.basic_device()
        w._protocol("Download")
        device.write.assert_not_called()
        w._on_rx_data(b"Rea")
        w._on_rx_data(b"dy.\r\n")
        self.assertTrue(w.upload_button.isEnabled())
        w.btn_run.click()
        self.assertEqual(w.console_state, "RUNNING")
        w._on_rx_data(b"RUN\r\nN")
        w._on_rx_data(b"=")
        self.assertEqual(w.console_state, "INPUT?")
        self.assertFalse(w.upload_button.isEnabled())
        device.write.reset_mock()
        for action in ("DISASM", "Download", "Upload", "Verify", "Login"):
            w._protocol(action)
        w._send_command("NEW")
        w.cmd_input.setText("DISASM")
        w._send_terminal_line()
        device.write.assert_not_called()
        w.cmd_input.setText("5")
        w._send_terminal_line()
        device.write.assert_called_once_with(b"5\r\n")
        w._on_rx_data(b"5\r\n120\r\nN=")
        w.break_btn.click()
        self.assertEqual(device.write.call_args.args[0], b"BREAK\r\n")
        self.assertFalse(w.upload_button.isEnabled())
        w._on_rx_data(b"BREAK\r\n*** BREAK ***\r\nReady.\r")
        self.assertFalse(w.upload_button.isEnabled())
        w._on_rx_data(b"\n")
        self.assertTrue(w.upload_button.isEnabled())
        w._disconnect()
        self.assertFalse(w.upload_button.isEnabled())

    def test_empty_download_preserves_tab(self):
        from types import SimpleNamespace
        w = self.w
        self.basic_device()
        self.tab.editor.insertPlainText("10 END")
        w.transfer = SimpleNamespace(error="", diff="", download="", disasm=None,
                                     result="OK", backup=None, deleteLater=lambda: None)
        w._protocol_done()
        self.assertIs(w._current_tab(), self.tab)
        self.assertTrue(self.tab.is_modified())
        self.assertIn("0 satır", w.protocol_label.text())

    def test_port_lock(self):
        w = self.w
        w.rx_worker.stop()
        w.rx_worker.wait()
        w.port_combo.clear()
        w.port_combo.addItems(["COM2", "COM3"])
        w.port_combo.setCurrentText("COM3")
        w.baud_combo.setCurrentText("9600")
        w.settings.esp32_reset_on_monitor_start = False
        w.settings.auto_baud = False
        device = Mock(port="COM3", baudrate=9600, is_open=True)
        with patch.object(d.serial, "Serial", return_value=device):
            w._connect()
        self.assertFalse(w.port_combo.isEnabled())
        self.assertFalse(w.refresh_btn.isEnabled())
        self.assertFalse(w.baud_combo.isEnabled())
        self.assertEqual(w.settings.last_port, "COM3")
        w.port_combo.setCurrentText("COM2")
        w._protocol("Upload")
        self.assertIsNone(w.transfer)
        self.assertIn("9600", w.protocol_label.text())
        device.write.assert_not_called()
        w._disconnect()
        self.assertTrue(w.port_combo.isEnabled())


if __name__ == "__main__":
    unittest.main()
