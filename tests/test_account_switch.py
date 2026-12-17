"""Unit tests for account-only profile switching (stdlib only, fully mocked).

The real Windows Credential Manager entry, real profile folders and config.json
are never touched: every credential read/write/delete call is mocked.
"""

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import server


def make_cfg(profiles_root: str):
    return {
        "active_profile_id": "varsayilan",
        "profiles_root": profiles_root,
        "profiles": [
            {
                "id": "varsayilan",
                "name": "Varsayılan Hesap",
                "email": "",
                "account_email": "ceva@example.com",
                "live_quota": {
                    "percent": 8.7,
                    "account_email": "old@example.com",
                    "last_synced_at": "2026-12-16T18:38:58+03:00",
                },
                "manual_quota_percent": None,
                "manual_reset_at": None,
                "last_opened_at": None,
            },
            {
                "id": "ana",
                "name": "ana",
                "email": "",
                "account_email": None,
                "live_quota": None,
                "manual_quota_percent": 100,
                "manual_reset_at": None,
                "last_opened_at": None,
            },
        ],
        "quota_cache": {},
    }


def blob_for(email: str, token: str = "dummy-token-value") -> bytes:
    return json.dumps({"id_token_email": email, "token": token}).encode("utf-8")


class CredentialEmailParsingTests(unittest.TestCase):
    def test_extracts_email_from_utf8_and_utf16_json(self):
        raw = blob_for("user@example.com")
        self.assertEqual(server.credential_blob_email(raw), "user@example.com")
        raw16 = raw.decode("utf-8").encode("utf-16-le")
        self.assertEqual(server.credential_blob_email(raw16), "user@example.com")

    def test_invalid_blob_or_missing_email_returns_none(self):
        self.assertIsNone(server.credential_blob_email(b""))
        self.assertIsNone(server.credential_blob_email(b"not json"))
        self.assertIsNone(server.credential_blob_email(b'{"token": "x"}'))
        self.assertIsNone(server.credential_blob_email(b'{"id_token_email": "not-an-email"}'))


class VaultTests(unittest.TestCase):
    @unittest.skipUnless(server.os.name == "nt", "DPAPI is Windows only")
    def test_dpapi_vault_roundtrip_hides_plaintext(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = {"profiles_root": td}
            data = blob_for("vault@example.com", token="super-secret-token")
            self.assertFalse(server.vault_has_credential(cfg, "vault@example.com"))
            self.assertIsNone(server.vault_load_credential(cfg, "vault@example.com"))

            self.assertTrue(server.vault_save_credential(cfg, "vault@example.com", data))
            self.assertTrue(server.vault_has_credential(cfg, "vault@example.com"))
            self.assertEqual(server.vault_load_credential(cfg, "vault@example.com"), data)

            stored = server._vault_file(cfg, "vault@example.com").read_bytes()
            self.assertNotIn(b"super-secret-token", stored)
            self.assertNotIn(b"vault@example.com", stored)
            # Saving the same blob again is idempotent.
            self.assertTrue(server.vault_save_credential(cfg, "vault@example.com", data))
            self.assertEqual(server.vault_load_credential(cfg, "vault@example.com"), data)

    def test_vault_rejects_empty_inputs(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = {"profiles_root": td}
            self.assertFalse(server.vault_save_credential(cfg, "", b"x"))
            self.assertFalse(server.vault_save_credential(cfg, "a@example.com", b""))
            self.assertFalse(server.vault_has_credential(cfg, ""))
            self.assertIsNone(server.vault_load_credential(cfg, ""))


class SyncCredentialTests(unittest.TestCase):
    def test_sync_binds_active_profile_and_moves_mismatched_quota(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = make_cfg(td)
            live_blob = blob_for("ceva@example.com")
            old_snapshot = cfg["profiles"][0]["live_quota"]

            with mock.patch.object(server, "_win_read_credential", return_value={"blob": live_blob, "username": "antigravity-unified"}), \
                    mock.patch.object(server, "vault_save_credential") as vault_save, \
                    mock.patch.object(server, "save_config") as save_mock:
                result = server.sync_active_credential(cfg)

            self.assertTrue(result["present"])
            self.assertEqual(result["email"], "ceva@example.com")
            self.assertTrue(result["changed"])
            self.assertNotIn("token", json.dumps(result))
            vault_save.assert_called_once_with(cfg, "ceva@example.com", live_blob)
            save_mock.assert_called_once_with(cfg)
            active = cfg["profiles"][0]
            self.assertEqual(active["account_email"], "ceva@example.com")
            # Snapshot from a different account is not shown on the active card.
            self.assertIsNone(active["live_quota"])
            self.assertEqual(cfg["quota_cache"]["old@example.com"], old_snapshot)

    def test_sync_restores_cached_quota_for_matching_account(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = make_cfg(td)
            cached = {"percent": 55.0, "account_email": "ceva@example.com", "last_synced_at": "2026-12-16T20:00:00+03:00"}
            cfg["quota_cache"]["ceva@example.com"] = cached
            live_blob = blob_for("ceva@example.com")

            with mock.patch.object(server, "_win_read_credential", return_value={"blob": live_blob, "username": "antigravity-unified"}), \
                    mock.patch.object(server, "vault_save_credential"), \
                    mock.patch.object(server, "save_config"):
                server.sync_active_credential(cfg)

            self.assertEqual(cfg["profiles"][0]["account_email"], "ceva@example.com")
            self.assertEqual(cfg["profiles"][0]["live_quota"], cached)
            self.assertEqual(cfg["quota_cache"]["old@example.com"]["percent"], 8.7)

    def test_sync_follows_live_account_to_empty_profile_without_overwriting_old_binding(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = make_cfg(td)
            live_blob = blob_for("ericc@example.com")
            with mock.patch.object(server, "_win_read_credential", return_value={"blob": live_blob, "username": "antigravity-unified"}), \
                    mock.patch.object(server, "vault_save_credential"), \
                    mock.patch.object(server, "save_config") as save_mock:
                result = server.sync_active_credential(cfg)

            self.assertTrue(result["changed"])
            save_mock.assert_called_once_with(cfg)
            self.assertEqual(cfg["active_profile_id"], "ana")
            self.assertEqual(cfg["profiles"][1]["account_email"], "ericc@example.com")
            # The original account stays bound to its own profile.
            self.assertEqual(cfg["profiles"][0]["account_email"], "ceva@example.com")

    def test_sync_follows_live_account_to_existing_bound_profile(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = make_cfg(td)
            cfg["profiles"][1]["account_email"] = "ericc@example.com"
            live_blob = blob_for("ericc@example.com")
            with mock.patch.object(server, "_win_read_credential", return_value={"blob": live_blob, "username": "antigravity-unified"}), \
                    mock.patch.object(server, "vault_save_credential"), \
                    mock.patch.object(server, "save_config"):
                server.sync_active_credential(cfg)

            self.assertEqual(cfg["active_profile_id"], "ana")
            self.assertEqual(cfg["profiles"][0]["account_email"], "ceva@example.com")
            self.assertEqual(cfg["profiles"][1]["account_email"], "ericc@example.com")

    def test_sync_never_overwrites_binding_without_free_profile(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = make_cfg(td)
            cfg["profiles"] = [cfg["profiles"][0]]
            live_blob = blob_for("ericc@example.com")
            with mock.patch.object(server, "_win_read_credential", return_value={"blob": live_blob, "username": "antigravity-unified"}), \
                    mock.patch.object(server, "vault_save_credential"), \
                    mock.patch.object(server, "save_config"):
                server.sync_active_credential(cfg)

            self.assertEqual(cfg["active_profile_id"], "varsayilan")
            self.assertEqual(cfg["profiles"][0]["account_email"], "ceva@example.com")

    def test_sync_without_live_credential_keeps_previous_binding(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = make_cfg(td)
            with mock.patch.object(server, "_win_read_credential", return_value=None), \
                    mock.patch.object(server, "vault_save_credential") as vault_save, \
                    mock.patch.object(server, "save_config") as save_mock:
                result = server.sync_active_credential(cfg)
            self.assertFalse(result["present"])
            self.assertIsNone(result["email"])
            self.assertFalse(result["changed"])
            vault_save.assert_not_called()
            save_mock.assert_not_called()


class ApplyLiveSnapshotTests(unittest.TestCase):
    def test_matching_account_stores_snapshot(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = make_cfg(td)
            active = cfg["profiles"][0]
            active["live_quota"] = None
            snap = {"percent": 77.0, "account_email": "ceva@example.com"}
            with mock.patch.object(server, "sync_active_credential", return_value={"present": True, "email": "ceva@example.com"}) as sync_mock:
                stored, warning = server.apply_live_snapshot(cfg, active, snap)
            self.assertEqual(stored, snap)
            self.assertIsNone(warning)
            self.assertEqual(active["live_quota"], snap)
            self.assertEqual(cfg["quota_cache"]["ceva@example.com"], snap)
            sync_mock.assert_called_once_with(cfg, fallback_email="ceva@example.com")

    def test_mismatched_account_is_cached_under_its_own_account(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = make_cfg(td)
            active = cfg["profiles"][0]
            active["live_quota"] = None
            snap = {"percent": 12.0, "account_email": "diger@example.com"}
            with mock.patch.object(server, "sync_active_credential", return_value={"present": True, "email": "ceva@example.com"}):
                stored, warning = server.apply_live_snapshot(cfg, active, snap)
            self.assertIsNone(stored)
            self.assertIsNone(active["live_quota"])
            self.assertIn("eşleşmiyor", warning)
            self.assertEqual(cfg["quota_cache"]["diger@example.com"], snap)


class SwapToProfileTests(unittest.TestCase):
    def test_swap_without_saved_login_clears_credential_for_sign_in(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = make_cfg(td)
            live_blob = blob_for("ceva@example.com")
            with mock.patch.object(server, "detect_blocking_processes", return_value=[]), \
                    mock.patch.object(server, "detect_locked_files", return_value=[]), \
                    mock.patch.object(server, "_win_read_credential", return_value={"blob": live_blob, "username": "antigravity-unified"}), \
                    mock.patch.object(server, "_win_write_credential") as write_mock, \
                    mock.patch.object(server, "_win_delete_credential", return_value=True) as delete_mock, \
                    mock.patch.object(server, "vault_save_credential") as vault_save, \
                    mock.patch.object(server, "vault_load_credential") as vault_load, \
                    mock.patch.object(server, "save_config") as save_mock:
                result = server.swap_to_profile(cfg, "ana")

            self.assertTrue(result["swapped"])
            self.assertTrue(result["needs_sign_in"])
            self.assertFalse(result["login_restored"])
            self.assertIsNone(result["account_email"])
            self.assertEqual(result["previous_account_email"], "ceva@example.com")
            write_mock.assert_not_called()
            delete_mock.assert_called_once_with(server.UNIFIED_CRED_TARGET)
            vault_save.assert_called_once_with(cfg, "ceva@example.com", live_blob)
            vault_load.assert_not_called()
            save_mock.assert_called_once_with(cfg)
            self.assertEqual(cfg["active_profile_id"], "ana")
            target = cfg["profiles"][1]
            self.assertIsNone(target["account_email"])
            self.assertIsNone(target["live_quota"])

    def test_swap_restores_saved_login_and_cached_quota(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = make_cfg(td)
            target = cfg["profiles"][1]
            target["account_email"] = "ana@example.com"
            cached = {"percent": 64.0, "account_email": "ana@example.com"}
            cfg["quota_cache"]["ana@example.com"] = cached
            live_blob = blob_for("ceva@example.com")
            target_blob = blob_for("ana@example.com", token="other-token")
            with mock.patch.object(server, "detect_blocking_processes", return_value=[]), \
                    mock.patch.object(server, "detect_locked_files", return_value=[]), \
                    mock.patch.object(server, "_win_read_credential", return_value={"blob": live_blob, "username": "antigravity-unified"}), \
                    mock.patch.object(server, "_win_write_credential") as write_mock, \
                    mock.patch.object(server, "_win_delete_credential") as delete_mock, \
                    mock.patch.object(server, "vault_save_credential"), \
                    mock.patch.object(server, "vault_load_credential", return_value=target_blob) as vault_load, \
                    mock.patch.object(server, "save_config"):
                result = server.swap_to_profile(cfg, "ana")

            self.assertTrue(result["swapped"])
            self.assertTrue(result["login_restored"])
            self.assertFalse(result["needs_sign_in"])
            self.assertEqual(result["account_email"], "ana@example.com")
            write_mock.assert_called_once_with(server.UNIFIED_CRED_TARGET, target_blob, "antigravity-unified")
            delete_mock.assert_not_called()
            vault_load.assert_called_once_with(cfg, "ana@example.com")
            self.assertEqual(target["live_quota"], cached)

    def test_swap_rolls_back_credential_and_state_on_save_error(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = make_cfg(td)
            target = cfg["profiles"][1]
            target["account_email"] = "ana@example.com"
            live_blob = blob_for("ceva@example.com")
            target_blob = blob_for("ana@example.com", token="other-token")
            writes = []

            def fake_write(_target, blob, username):
                writes.append((blob, username))

            with mock.patch.object(server, "detect_blocking_processes", return_value=[]), \
                    mock.patch.object(server, "detect_locked_files", return_value=[]), \
                    mock.patch.object(server, "_win_read_credential", return_value={"blob": live_blob, "username": "antigravity-unified"}), \
                    mock.patch.object(server, "_win_write_credential", side_effect=fake_write), \
                    mock.patch.object(server, "_win_delete_credential") as delete_mock, \
                    mock.patch.object(server, "vault_save_credential"), \
                    mock.patch.object(server, "vault_load_credential", return_value=target_blob), \
                    mock.patch.object(server, "save_config", side_effect=OSError("disk full")):
                with self.assertRaises(RuntimeError) as ctx:
                    server.swap_to_profile(cfg, "ana")

            self.assertIn("geri alındı", str(ctx.exception))
            delete_mock.assert_not_called()
            self.assertEqual(len(writes), 2)
            self.assertEqual(writes[0][0], target_blob)
            self.assertEqual(writes[1][0], live_blob)
            self.assertEqual(cfg["active_profile_id"], "varsayilan")
            self.assertEqual(target["account_email"], "ana@example.com")

    def test_swap_preserves_active_binding_when_live_account_differs(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = make_cfg(td)
            target = cfg["profiles"][1]
            target["account_email"] = "ericc@example.com"
            live_blob = blob_for("ericc@example.com")
            target_blob = blob_for("ericc@example.com", token="other-token")
            with mock.patch.object(server, "detect_blocking_processes", return_value=[]), \
                    mock.patch.object(server, "detect_locked_files", return_value=[]), \
                    mock.patch.object(server, "_win_read_credential", return_value={"blob": live_blob, "username": "antigravity-unified"}), \
                    mock.patch.object(server, "_win_write_credential"), \
                    mock.patch.object(server, "_win_delete_credential"), \
                    mock.patch.object(server, "vault_save_credential"), \
                    mock.patch.object(server, "vault_load_credential", return_value=target_blob), \
                    mock.patch.object(server, "save_config"):
                result = server.swap_to_profile(cfg, "ana")

            self.assertTrue(result["swapped"])
            self.assertEqual(cfg["active_profile_id"], "ana")
            # Signing into another account must not relabel the previous profile.
            self.assertEqual(cfg["profiles"][0]["account_email"], "ceva@example.com")
            self.assertEqual(cfg["profiles"][1]["account_email"], "ericc@example.com")

    def test_swap_blocked_by_running_process_touches_nothing(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = make_cfg(td)
            with mock.patch.object(server, "detect_blocking_processes", return_value=[{"pid": 9, "name": "Antigravity.exe"}]), \
                    mock.patch.object(server, "_win_read_credential") as read_mock, \
                    mock.patch.object(server, "_win_write_credential") as write_mock, \
                    mock.patch.object(server, "_win_delete_credential") as delete_mock, \
                    mock.patch.object(server, "vault_save_credential") as vault_save, \
                    mock.patch.object(server, "save_config") as save_mock:
                with self.assertRaises(RuntimeError):
                    server.swap_to_profile(cfg, "ana")
            read_mock.assert_not_called()
            write_mock.assert_not_called()
            delete_mock.assert_not_called()
            vault_save.assert_not_called()
            save_mock.assert_not_called()
            self.assertEqual(cfg["active_profile_id"], "varsayilan")


class StatePayloadTests(unittest.TestCase):
    def _build(self, cfg, live_account):
        with mock.patch.object(server, "get_live_unified_account", return_value=live_account), \
                mock.patch.object(server, "vault_has_credential", return_value=False), \
                mock.patch.object(server, "detect_blocking_processes", return_value=[]), \
                mock.patch.object(server, "check_same_volume", return_value=(True, "C:")):
            return server.build_state_payload(cfg)

    def test_active_profile_shows_live_account_and_inactive_shows_no_login(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = make_cfg(td)
            live_blob = blob_for("ceva@example.com")
            with mock.patch.object(server, "_win_read_credential", return_value={"blob": live_blob, "username": "antigravity-unified"}), \
                    mock.patch.object(server, "vault_save_credential"), \
                    mock.patch.object(server, "save_config"):
                server.sync_active_credential(cfg)
            payload = self._build(cfg, {"present": True, "email": "ceva@example.com"})
            active = next(p for p in payload["profiles"] if p["id"] == "varsayilan")
            inactive = next(p for p in payload["profiles"] if p["id"] == "ana")

            self.assertEqual(active["account_email"], "ceva@example.com")
            self.assertTrue(active["signed_in_hint"])
            self.assertFalse(active["needs_sign_in"])
            # The stale snapshot belonged to another account and is not shown here.
            self.assertIsNone(active["live_quota"])
            self.assertEqual(active["quota_mode"], "manual")
            self.assertEqual(cfg["quota_cache"]["old@example.com"]["percent"], 8.7)

            self.assertIsNone(inactive["account_email"])
            self.assertFalse(inactive["saved_account_email"])
            self.assertFalse(inactive["has_saved_login"])
            self.assertFalse(inactive["signed_in_hint"])
            self.assertIn("Kayıtlı hesap yok", inactive["quota_status_text"])

            dumped = json.dumps(payload, ensure_ascii=False).lower()
            for forbidden in ("csrf", "id_token", "access_token", "refresh_token", "credentialblob"):
                self.assertNotIn(forbidden, dumped)

    def test_active_profile_needs_sign_in_when_no_credential(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = make_cfg(td)
            payload = self._build(cfg, {"present": False, "email": None})
            active = next(p for p in payload["profiles"] if p["id"] == "varsayilan")
            self.assertIsNone(active["account_email"])
            self.assertFalse(active["signed_in_hint"])
            self.assertTrue(active["needs_sign_in"])
            self.assertIn("giriş", active["quota_status_text"].lower())

    def test_inactive_profile_with_saved_vault_login_reports_saved_account(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = make_cfg(td)
            target = cfg["profiles"][1]
            target["account_email"] = "diger@example.com"
            with mock.patch.object(server, "get_live_unified_account", return_value={"present": True, "email": "ceva@example.com"}), \
                    mock.patch.object(server, "vault_has_credential", side_effect=lambda _cfg, email: email == "diger@example.com"), \
                    mock.patch.object(server, "detect_blocking_processes", return_value=[]), \
                    mock.patch.object(server, "check_same_volume", return_value=(True, "C:")):
                payload = server.build_state_payload(cfg)
            inactive = next(p for p in payload["profiles"] if p["id"] == "ana")
            self.assertEqual(inactive["account_email"], "diger@example.com")
            self.assertTrue(inactive["has_saved_login"])
            self.assertTrue(inactive["signed_in_hint"])
            self.assertEqual(inactive["quota_status_text"], "Pasif profil — son canlı snapshot kullanılır")


class RefreshEndpointTests(unittest.TestCase):
    def setUp(self):
        import http.client
        import threading
        self.http_client = http.client
        self.tmp = tempfile.TemporaryDirectory()
        tmp_path = Path(self.tmp.name)
        self.orig_config_path = server.CONFIG_PATH
        server.CONFIG_PATH = tmp_path / "config.json"
        self.cfg = make_cfg(str(tmp_path / "profiles"))
        self.cfg["profiles"][0]["live_quota"] = None
        server.CONFIG_PATH.write_text(json.dumps(self.cfg), encoding="utf-8")
        self.httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), server.PanelHandler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=2)
        server.CONFIG_PATH = self.orig_config_path
        self.tmp.cleanup()

    def _post_refresh(self):
        conn = self.http_client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request("POST", "/api/refresh", body=b"{}", headers={"Content-Type": "application/json"})
            resp = conn.getresponse()
            raw = resp.read().decode("utf-8")
            return resp.status, json.loads(raw)
        finally:
            conn.close()

    def _common_patches(self, snapshot):
        return [
            mock.patch.object(server, "fetch_live_quota", return_value=snapshot),
            mock.patch.object(server, "sync_active_credential", return_value={"present": True, "email": "ceva@example.com"}),
            mock.patch.object(server, "get_live_unified_account", return_value={"present": True, "email": "ceva@example.com"}),
            mock.patch.object(server, "vault_has_credential", return_value=False),
            mock.patch.object(server, "detect_blocking_processes", return_value=[]),
            mock.patch.object(server, "check_same_volume", return_value=(True, "C:")),
        ]

    def test_refresh_stores_matching_snapshot_on_active_profile(self):
        snap = {"source": "language_server", "percent": 33.0, "account_email": "ceva@example.com", "last_synced_at": "2026-12-16T20:10:00+03:00"}
        patches = self._common_patches(snap)
        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5]:
            status, data = self._post_refresh()
        self.assertEqual(status, 200)
        self.assertIsNone(data["live_quota_error"])
        self.assertEqual(data["live_quota"]["percent"], 33.0)
        active = next(p for p in data["profiles"] if p["id"] == "varsayilan")
        self.assertEqual(active["live_quota"]["percent"], 33.0)

    def test_refresh_reports_mismatch_instead_of_showing_wrong_account_quota(self):
        snap = {"source": "language_server", "percent": 91.0, "account_email": "diger@example.com", "last_synced_at": "2026-12-16T20:10:00+03:00"}
        patches = self._common_patches(snap)
        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5]:
            status, data = self._post_refresh()
        self.assertEqual(status, 200)
        self.assertIn("eşleşmiyor", data["live_quota_error"])
        self.assertIsNone(data["live_quota"])
        active = next(p for p in data["profiles"] if p["id"] == "varsayilan")
        self.assertIsNone(active["live_quota"])
        saved_cfg = json.loads(server.CONFIG_PATH.read_text(encoding="utf-8"))
        self.assertEqual(saved_cfg["quota_cache"]["diger@example.com"]["percent"], 91.0)


class ProcessDetectionTests(unittest.TestCase):
    def test_powershell_and_unrelated_processes_are_not_flagged(self):
        fake_list = [
            (10, "powershell.exe"),
            (11, "python.exe"),
            (12, "Antigravity.exe"),
            (13, "language_server.exe"),
            (14, "daemon.exe"),
            (15, "daemon.exe"),
            (16, "agy.exe"),
        ]
        paths = {
            10: r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe",
            11: r"C:\Python311\python.exe",
            12: r"C:\Users\test\AppData\Local\Programs\Antigravity\Antigravity.exe",
            13: r"C:\Users\test\AppData\Local\Programs\Antigravity\resources\bin\language_server.exe",
            14: r"C:\Users\test\.gemini\antigravity\daemon.exe",
            15: r"C:\Windows\System32\unrelated\daemon.exe",
            16: r"C:\Users\test\.gemini\antigravity\bin\agy.exe",
        }
        with mock.patch.object(server, "_iter_windows_processes", return_value=fake_list), \
                mock.patch.object(server, "_process_image_path", side_effect=lambda pid: paths.get(pid, "")):
            hits = server.detect_blocking_processes()
        self.assertEqual({h["pid"] for h in hits}, {12, 13, 14, 16})
        self.assertTrue(all("powershell" not in h["name"].lower() for h in hits))


if __name__ == "__main__":
    unittest.main()
