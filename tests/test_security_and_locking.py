"""Tests for HTTP security hardening, locking, and vault cleanup."""

from __future__ import annotations

import http.client
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import server  # noqa: E402


class SecurityAndLockingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.tmp.name)
        self.profiles_root = self.tmp_path / "profiles"
        self.profiles_root.mkdir(parents=True, exist_ok=True)
        self.cfg = {
            "antigravity_exe": str(self.tmp_path / "Antigravity.exe"),
            "extensions_dir": str(self.tmp_path / "ext"),
            "profiles_root": str(self.profiles_root),
            "active_profile_id": "aktif",
            "initial_backup": {"verified": False},
            "profiles": [
                {
                    "id": "aktif",
                    "name": "Aktif Hesap",
                    "email": "aktif@example.com",
                    "account_email": "aktif@example.com",
                    "note": "",
                },
                {
                    "id": "diger",
                    "name": "Diğer Hesap",
                    "email": "diger@example.com",
                    "account_email": "diger@example.com",
                    "note": "",
                },
            ],
        }
        self.httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), server.PanelHandler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=2)
        self.tmp.cleanup()

    def _request(
        self,
        method: str,
        path: str,
        body: bytes | None = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, dict[str, str], bytes]:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request(method, path, body=body, headers=headers or {})
            resp = conn.getresponse()
            raw = resp.read()
            resp_headers = {k.lower(): v for k, v in resp.getheaders()}
            return resp.status, resp_headers, raw
        finally:
            conn.close()

    def test_rejects_dns_rebinding_host_header(self) -> None:
        status, _, raw = self._request(
            "GET", "/api/state", headers={"Host": "evil.example.com:8765"}
        )
        self.assertEqual(status, 403)
        self.assertIn("Host", json.loads(raw.decode("utf-8"))["error"])

    def test_rejects_cross_origin_post(self) -> None:
        status, _, raw = self._request(
            "POST",
            "/api/settings",
            body=b"{}",
            headers={
                "Content-Type": "application/json",
                "Origin": "https://evil.example.com",
            },
        )
        self.assertEqual(status, 403)
        self.assertIn("Origin", json.loads(raw.decode("utf-8"))["error"])

    def test_rejects_cross_site_sec_fetch_site(self) -> None:
        status, _, _ = self._request(
            "POST",
            "/api/settings",
            body=b"{}",
            headers={
                "Content-Type": "application/json",
                "Sec-Fetch-Site": "cross-site",
            },
        )
        self.assertEqual(status, 403)

    def test_rejects_non_json_content_type_on_post(self) -> None:
        status, _, _ = self._request(
            "POST",
            "/api/settings",
            body=b'{"antigravity_exe":"calc.exe"}',
            headers={"Content-Type": "text/plain"},
        )
        self.assertEqual(status, 415)

    def test_malformed_json_and_non_object_return_400(self) -> None:
        status1, _, _ = self._request(
            "POST",
            "/api/settings",
            body=b"{not-json",
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(status1, 400)

        status2, _, _ = self._request(
            "POST",
            "/api/settings",
            body=b"[1, 2, 3]",
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(status2, 400)

    def test_oversized_content_length_returns_413(self) -> None:
        status, _, _ = self._request(
            "POST",
            "/api/settings",
            body=b"",
            headers={
                "Content-Type": "application/json",
                "Content-Length": str(server.MAX_JSON_BODY_BYTES + 1),
            },
        )
        self.assertEqual(status, 413)

    def test_security_headers_present_on_get(self) -> None:
        with mock.patch.object(server, "load_config", return_value=self.cfg), \
             mock.patch.object(server, "sync_active_credential"), \
             mock.patch.object(server, "detect_blocking_processes", return_value=[]):
            status, headers, _ = self._request("GET", "/api/state")
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("x-content-type-options"), "nosniff")
        self.assertEqual(headers.get("x-frame-options"), "DENY")
        self.assertEqual(headers.get("referrer-policy"), "no-referrer")

    def test_path_traversal_returns_403(self) -> None:
        status, _, _ = self._request("GET", "/../server.py")
        self.assertEqual(status, 403)

    def test_open_inactive_profile_respects_switch_lock(self) -> None:
        self.assertTrue(server._SWITCH_LOCK.acquire(blocking=False))
        try:
            with mock.patch.object(server, "load_config", return_value=self.cfg):
                status, _, raw = self._request(
                    "POST",
                    "/api/profiles/diger/open",
                    body=b"{}",
                    headers={"Content-Type": "application/json"},
                )
        finally:
            server._SWITCH_LOCK.release()
        self.assertEqual(status, 409)
        self.assertIn("devam ediyor", json.loads(raw.decode("utf-8"))["error"])

    def test_delete_profile_with_files_removes_unused_vault_entry(self) -> None:
        vault_path = server._vault_file(self.cfg, "diger@example.com")
        vault_path.parent.mkdir(parents=True, exist_ok=True)
        vault_path.write_bytes(b"encrypted-placeholder")
        self.assertTrue(vault_path.exists())

        with mock.patch.object(server, "load_config", return_value=self.cfg), \
             mock.patch.object(server, "save_config"), \
             mock.patch.object(server, "detect_blocking_processes", return_value=[]):
            status, _, _ = self._request(
                "POST",
                "/api/profiles/diger/delete",
                body=json.dumps({"delete_files": True}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            )
        self.assertEqual(status, 200)
        self.assertFalse(vault_path.exists())


class TrayQuickSwitchAndQuotaTests(unittest.TestCase):
    def test_tray_menu_includes_switch_targets(self) -> None:
        import tray

        items = tray.build_menu_items(
            "Aktif: Work (%75)",
            True,
            switch_targets=[
                {"id": "ana", "label": "Geç: ana (~%100 Hazır)"},
                {"id": "alt", "label": "Geç: Personal (Giriş gerekli)"},
            ],
        )
        switch_items = [i for i in items if "profile_id" in i]
        self.assertEqual(len(switch_items), 2)
        self.assertEqual(switch_items[0]["id"], tray.MENU_SWITCH_BASE)
        self.assertEqual(switch_items[0]["profile_id"], "ana")
        self.assertEqual(switch_items[1]["id"], tray.MENU_SWITCH_BASE + 1)
        self.assertEqual(switch_items[1]["profile_id"], "alt")

    def test_tray_quota_badge_estimates_100_when_reset_expired(self) -> None:
        past_profile = {
            "live_quota": {
                "percent": 8.7,
                "reset_at": "2020-01-01T00:00:00+00:00",
                "pools": [
                    {
                        "name": "Gemini Havuzu",
                        "percent": 8.7,
                        "reset_at": "2020-01-01T00:00:00+00:00",
                    },
                    {
                        "name": "Claude Havuzu",
                        "percent": 100.0,
                        "reset_at": "2020-01-01T01:00:00+00:00",
                    },
                ],
            }
        }
        self.assertEqual(server._tray_quota_badge(past_profile), "~%100 Hazır")

    def test_tray_switch_profile_respects_switch_lock(self) -> None:
        self.assertTrue(server._SWITCH_LOCK.acquire(blocking=False))
        try:
            with self.assertRaises(RuntimeError):
                server.tray_switch_profile("ana")
        finally:
            server._SWITCH_LOCK.release()


if __name__ == "__main__":
    unittest.main()
