"""Unit tests for system tray, autostart and single-instance helpers.

No real registry value, tray icon, browser, Antigravity process or credential
is touched: Windows registry access is replaced with an in-memory fake and
server endpoints are exercised against a temporary config on port 0.
"""

import http.client
import json
import tempfile
import threading
import unittest
import uuid
from pathlib import Path
from unittest import mock

import server
import tray


class FakeWinregKey:
    def __init__(self, fake, path, access):
        self.fake = fake
        self.path = path
        self.access = access

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class FakeWinreg:
    HKEY_CURRENT_USER = object()
    KEY_READ = 1
    KEY_SET_VALUE = 2
    REG_SZ = 1

    def __init__(self):
        self.values = {}

    def OpenKey(self, root, path, reserved, access):
        return FakeWinregKey(self, path, access)

    def CreateKeyEx(self, root, path, reserved, access):
        return FakeWinregKey(self, path, access)

    def QueryValueEx(self, key, name):
        try:
            return self.values[(key.path, name)], self.REG_SZ
        except KeyError:
            raise FileNotFoundError(name)

    def SetValueEx(self, key, name, reserved, value_type, value):
        self.values[(key.path, name)] = value

    def DeleteValue(self, key, name):
        try:
            del self.values[(key.path, name)]
        except KeyError:
            raise FileNotFoundError(name)


class AutostartCommandTests(unittest.TestCase):
    def test_resolve_pythonw_prefers_sibling_pythonw(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            py = root / "python.exe"
            pyw = root / "pythonw.exe"
            py.write_bytes(b"")
            self.assertEqual(tray.resolve_pythonw(py), py)  # pythonw yokken python
            pyw.write_bytes(b"")
            self.assertEqual(tray.resolve_pythonw(py), pyw)

    def test_autostart_command_uses_pythonw_and_tray_flag(self):
        script = Path(r"C:\antigravity-panel\server.py")
        pyw = Path(r"C:\Python311\pythonw.exe")
        cmd = tray.expected_autostart_command(script, pyw)
        self.assertEqual(cmd, f'"{pyw}" "{script}" --tray')
        self.assertIn("pythonw.exe", cmd)
        self.assertNotIn("--open", cmd)

    def test_enable_disable_and_mismatch_detection_with_fake_registry(self):
        fake = FakeWinreg()
        script = Path(r"C:\antigravity-panel\server.py")
        pyw = Path(r"C:\Python311\pythonw.exe")
        with mock.patch.object(tray, "winreg", fake):
            self.assertFalse(tray.is_autostart_enabled(script, pyw))
            self.assertTrue(tray.set_autostart_enabled(True, script, pyw))
            self.assertTrue(tray.is_autostart_enabled(script, pyw))
            self.assertEqual(
                fake.values[(tray.AUTOSTART_RUN_KEY, tray.AUTOSTART_VALUE_NAME)],
                f'"{pyw}" "{script}" --tray',
            )

            # Farklı bir yola işaret eden eski kayıt "açık" sayılmaz.
            other = tray.expected_autostart_command(
                r"D:\baska\server.py", pyw
            )
            fake.SetValueEx(
                FakeWinregKey(fake, tray.AUTOSTART_RUN_KEY, 0),
                tray.AUTOSTART_VALUE_NAME,
                0,
                fake.REG_SZ,
                other,
            )
            self.assertFalse(tray.is_autostart_enabled(script, pyw))

            self.assertTrue(tray.set_autostart_enabled(False, script, pyw))
            self.assertFalse(tray.is_autostart_enabled(script, pyw))
            # Zaten yokken kapatmak hata vermez.
            self.assertTrue(tray.set_autostart_enabled(False, script, pyw))

    def test_autostart_enabled_safe_swallows_registry_errors(self):
        with mock.patch.object(
            tray, "is_autostart_enabled", side_effect=OSError("registry down")
        ):
            self.assertFalse(tray.autostart_enabled_safe())


class SingleInstanceTests(unittest.TestCase):
    @unittest.skipUnless(tray.IS_WINDOWS, "Windows mutex testi")
    def test_second_instance_is_rejected_until_released(self):
        name = f"Local\\AntigravityPanelTest_{uuid.uuid4().hex}"
        first = tray.SingleInstance(name)
        second = tray.SingleInstance(name)
        third = tray.SingleInstance(name)
        self.assertTrue(first.acquire())
        try:
            self.assertFalse(second.acquire())
        finally:
            first.release()
        self.assertTrue(third.acquire())
        third.release()


class TrayMenuModelTests(unittest.TestCase):
    def test_menu_items_include_status_autostart_and_exit(self):
        items = tray.build_menu_items("Aktif: ana", True)
        labels = [i["label"] for i in items if i["kind"] != "sep"]
        self.assertEqual(
            labels,
            [
                "Paneli Aç",
                "Antigravity'yi Aç",
                "Aktif: ana",
                "PC açılışında otomatik başlat",
                "Çıkış",
            ],
        )
        self.assertTrue(items[0]["default"])
        check = next(i for i in items if i["kind"] == "check")
        self.assertTrue(check["checked"])
        self.assertEqual(check["id"], tray.MENU_TOGGLE_AUTOSTART)
        # İki ardışık ayırıcı olmamalı.
        kinds = [i["kind"] for i in items]
        for a, b in zip(kinds, kinds[1:]):
            self.assertFalse(a == "sep" and b == "sep")

    def test_menu_without_status_has_no_empty_gap(self):
        items = tray.build_menu_items("", False)
        kinds = [i["kind"] for i in items]
        self.assertNotIn("disabled", kinds)
        for a, b in zip(kinds, kinds[1:]):
            self.assertFalse(a == "sep" and b == "sep")
        check = next(i for i in items if i["kind"] == "check")
        self.assertFalse(check["checked"])


class FakeUser32:
    def __init__(self):
        self.posts = []
        self.boxes = []

    def PostMessageW(self, hwnd, msg, wparam, lparam):
        self.posts.append((hwnd, msg, wparam, lparam))
        return 1

    def MessageBoxW(self, hwnd, text, title, flags):
        self.boxes.append((text, title, flags))
        return 1


class TrayCommandTests(unittest.TestCase):
    def _make_app(self, **kwargs):
        calls = {"open": 0, "launch": 0, "exit": 0, "auto": []}

        def on_open():
            calls["open"] += 1
            if kwargs.get("open_raises"):
                raise RuntimeError("tarayıcı yok")

        def on_launch():
            calls["launch"] += 1

        auto_state = {"value": bool(kwargs.get("autostart", False))}

        def getter():
            return auto_state["value"]

        def setter(value):
            auto_state["value"] = bool(value)
            calls["auto"].append(bool(value))
            return True

        app = tray.TrayApplication(
            on_open_panel=on_open,
            on_launch_antigravity=on_launch,
            on_exit=lambda: calls.__setitem__("exit", calls["exit"] + 1),
            autostart_getter=getter,
            autostart_setter=setter,
            can_exit=kwargs.get("can_exit"),
        )
        app._hwnd = 4242
        app._user32 = FakeUser32()
        return app, calls, auto_state

    def test_open_panel_and_launch_antigravity_commands(self):
        app, calls, _ = self._make_app()
        app._handle_command(tray.MENU_OPEN_PANEL)
        app._handle_command(tray.MENU_LAUNCH_ANTIGRAVITY)
        self.assertEqual(calls["open"], 1)
        self.assertEqual(calls["launch"], 1)
        self.assertEqual(app._user32.boxes, [])

    def test_open_panel_error_is_reported_in_message_box(self):
        app, _, _ = self._make_app(open_raises=True)
        app._handle_command(tray.MENU_OPEN_PANEL)
        self.assertEqual(len(app._user32.boxes), 1)
        self.assertIn("tarayıcı yok", app._user32.boxes[0][0])

    def test_autostart_toggle_flips_state(self):
        app, calls, state = self._make_app(autostart=False)
        app._handle_command(tray.MENU_TOGGLE_AUTOSTART)
        self.assertTrue(state["value"])
        app._handle_command(tray.MENU_TOGGLE_AUTOSTART)
        self.assertFalse(state["value"])
        self.assertEqual(calls["auto"], [True, False])

    def test_exit_is_blocked_while_operation_in_progress(self):
        app, _, _ = self._make_app(can_exit=lambda: "işlem sürüyor")
        app._handle_command(tray.MENU_EXIT)
        self.assertEqual(app._user32.posts, [])
        self.assertEqual(len(app._user32.boxes), 1)
        self.assertIn("işlem sürüyor", app._user32.boxes[0][0])

    def test_exit_posts_close_when_allowed(self):
        app, _, _ = self._make_app(can_exit=lambda: None)
        app._handle_command(tray.MENU_EXIT)
        self.assertEqual(
            app._user32.posts, [(4242, tray.WM_CLOSE, 0, 0)]
        )


class AutostartApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.orig_config_path = server.CONFIG_PATH
        server.CONFIG_PATH = root / "config.json"
        self.cfg = {
            "antigravity_exe": "",
            "extensions_dir": "",
            "profiles_root": str(root / "profiles"),
            "active_profile_id": "a",
            "initial_backup": {"verified": True},
            "profiles": [
                {
                    "id": "a",
                    "name": "A",
                    "email": "",
                    "note": "",
                    "manual_quota_percent": 100,
                    "manual_reset_at": None,
                    "last_opened_at": None,
                }
            ],
        }
        server.CONFIG_PATH.write_text(json.dumps(self.cfg), encoding="utf-8")
        self.httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), server.PanelHandler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(
            target=self.httpd.serve_forever, daemon=True
        )
        self.thread.start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=2)
        server.CONFIG_PATH = self.orig_config_path
        self.tmp.cleanup()

    def _post(self, path, body):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request(
                "POST",
                path,
                body=json.dumps(body).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            )
            resp = conn.getresponse()
            raw = resp.read().decode("utf-8")
            return resp.status, json.loads(raw)
        finally:
            conn.close()

    def test_settings_endpoint_enables_autostart(self):
        fake_state = {"settings": {"autostart_enabled": True}}
        with mock.patch.object(
            server.tray, "set_autostart_enabled", return_value=True
        ) as set_mock, mock.patch.object(
            server, "build_state_payload", return_value=fake_state
        ):
            status, payload = self._post("/api/settings", {"autostart": True})
        self.assertEqual(status, 200)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["state"], fake_state)
        set_mock.assert_called_once_with(True)

    def test_settings_endpoint_disables_autostart(self):
        with mock.patch.object(
            server.tray, "set_autostart_enabled", return_value=True
        ) as set_mock, mock.patch.object(
            server, "build_state_payload", return_value={"settings": {}}
        ):
            status, _ = self._post("/api/settings", {"autostart": False})
        self.assertEqual(status, 200)
        set_mock.assert_called_once_with(False)

    def test_settings_endpoint_reports_unsupported_and_registry_errors(self):
        with mock.patch.object(
            server.tray, "set_autostart_enabled", return_value=False
        ):
            status, payload = self._post("/api/settings", {"autostart": True})
        self.assertEqual(status, 400)
        self.assertIn("Windows", payload["error"])

        with mock.patch.object(
            server.tray,
            "set_autostart_enabled",
            side_effect=OSError("kayıt defteri kapalı"),
        ):
            status, payload = self._post("/api/settings", {"autostart": True})
        self.assertEqual(status, 500)
        self.assertIn("kaydedilemedi", payload["error"])

    def test_state_payload_exposes_autostart_and_tray_support(self):
        with mock.patch.object(
            server, "get_live_unified_account", return_value={"present": False, "email": None}
        ), mock.patch.object(
            server, "inspect_profile_readonly", return_value={}
        ), mock.patch.object(
            server, "detect_blocking_processes", return_value=[]
        ), mock.patch.object(
            server, "check_same_volume", return_value=(True, "C:")
        ), mock.patch.object(
            server.tray, "autostart_enabled_safe", return_value=True
        ):
            payload = server.build_state_payload(self.cfg)
        self.assertTrue(payload["settings"]["autostart_enabled"])
        self.assertEqual(payload["settings"]["tray_supported"], tray.IS_WINDOWS)


class TrayModeGuardTests(unittest.TestCase):
    def test_second_tray_launch_signals_existing_instance(self):
        with mock.patch.object(
            tray.SingleInstance, "acquire", return_value=False
        ), mock.patch.object(
            server, "_signal_or_open_existing"
        ) as sig:
            code = server._run_tray_mode(open_panel=True)
        self.assertEqual(code, 0)
        sig.assert_called_once_with(True)

    def test_existing_instance_signal_opens_panel_only_when_requested(self):
        with mock.patch.object(
            tray, "signal_existing_instance", return_value=True
        ) as signal_mock, mock.patch.object(
            server, "_open_panel_safely"
        ) as open_mock:
            server._signal_or_open_existing(False)
            signal_mock.assert_called_once_with(show_panel=False)
            open_mock.assert_not_called()

        with mock.patch.object(
            tray, "signal_existing_instance", return_value=False
        ) as signal_mock, mock.patch.object(
            server, "_panel_is_reachable", return_value=True
        ), mock.patch.object(
            server, "_open_panel_safely"
        ) as open_mock:
            server._signal_or_open_existing(True)
            signal_mock.assert_called_once_with(show_panel=True)
            open_mock.assert_called_once_with()

    @unittest.skipUnless(tray.IS_WINDOWS, "Windows port çakışması testi")
    def test_server_does_not_share_port_with_second_process(self):
        self.assertFalse(server.PanelHTTPServer.allow_reuse_address)

    def test_tray_exit_blocked_while_switch_lock_held(self):
        server._SWITCH_LOCK.acquire()
        try:
            self.assertIsNotNone(server.tray_can_exit())
        finally:
            server._SWITCH_LOCK.release()
        self.assertIsNone(server.tray_can_exit())


if __name__ == "__main__":
    unittest.main()
