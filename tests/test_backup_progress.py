"""Unit tests for backup/switch progress reporting (stdlib only, fully mocked).

These tests never touch the real Antigravity session, real profile folders,
config.json, or running Antigravity processes.
"""

import http.client
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

import server


def make_cfg(profiles_root: str):
    return {
        "active_profile_id": "aktif",
        "profiles_root": profiles_root,
        "profiles": [
            {
                "id": "aktif",
                "name": "Aktif Hesap",
                "live_quota": None,
                "manual_quota_percent": None,
                "manual_reset_at": None,
                "last_opened_at": None,
            },
            {
                "id": "hedef",
                "name": "Hedef Hesap",
                "live_quota": None,
                "manual_quota_percent": None,
                "manual_reset_at": None,
                "last_opened_at": None,
            },
        ],
        "initial_backup": {
            "verified": False,
            "timestamp": None,
            "path": str(Path(profiles_root) / "_initial_backup"),
            "file_count": 0,
            "total_bytes": 0,
        },
    }


class ProgressReporterTests(unittest.TestCase):
    def test_reporter_throttles_and_swallows_callback_errors(self):
        now = {"t": 0.0}
        events = []
        reporter = server._ProgressReporter(
            events.append, min_interval=0.2, clock=lambda: now["t"]
        )
        reporter.emit({"phase": "a"}, force=True)
        reporter.emit({"phase": "b"})  # within interval -> skipped
        now["t"] = 0.25
        reporter.emit({"phase": "c"})
        self.assertEqual([e["phase"] for e in events], ["a", "c"])

        def broken(_payload):
            raise BrokenPipeError("client disconnected")

        failing = server._ProgressReporter(broken, min_interval=0.0)
        failing.emit({"phase": "x"}, force=True)  # must not raise


class BackupProgressTests(unittest.TestCase):
    def _make_workspace(self, root: Path):
        live_appdata = root / "live_appdata"
        live_gemini = root / "live_gemini"
        (live_appdata / "sub").mkdir(parents=True)
        (live_appdata / "a.txt").write_bytes(b"a" * 1000)
        (live_appdata / "sub" / "b.bin").write_bytes(b"b" * 5000)
        live_gemini.mkdir()
        (live_gemini / "c.dat").write_bytes(b"c" * 3000)
        session = root / "antigravity-unified-session"
        session.write_bytes(b"s" * 100)
        profiles_root = root / "profiles"
        profiles_root.mkdir()
        return live_appdata, live_gemini, session, profiles_root

    def test_backup_emits_real_byte_progress_and_verifies(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            live_appdata, live_gemini, session, profiles_root = self._make_workspace(root)
            cfg = make_cfg(str(profiles_root))
            events = []

            with mock.patch.object(server, "LIVE_APPDATA", live_appdata), \
                    mock.patch.object(server, "LIVE_GEMINI", live_gemini), \
                    mock.patch.object(server, "LIVE_UNIFIED_SESSION", session), \
                    mock.patch.object(server, "detect_blocking_processes", return_value=[]), \
                    mock.patch.object(server, "detect_locked_files", return_value=[]), \
                    mock.patch.object(server, "save_config") as save_mock:
                meta = server.perform_safe_initial_backup(cfg, on_progress=events.append)

            phases = [e["phase"] for e in events]
            self.assertEqual(phases[0], "backup_scan")
            self.assertIn("backup_copy", phases)
            self.assertIn("backup_verify", phases)
            self.assertEqual(phases[-1], "backup_finalize")
            self.assertLess(phases.index("backup_verify"), phases.index("backup_finalize"))

            copy_events = [e for e in events if e["phase"] == "backup_copy"]
            self.assertGreaterEqual(len(copy_events), 2)
            self.assertEqual(copy_events[0]["bytes_done"], 0)
            self.assertEqual(copy_events[0]["bytes_total"], 9100)
            self.assertEqual(copy_events[-1]["bytes_done"], 9100)
            self.assertEqual(copy_events[-1]["files_done"], 4)
            self.assertEqual(copy_events[-1]["files_total"], 4)
            self.assertEqual(copy_events[-1]["percent"], 100.0)
            self.assertTrue(all(0.0 <= e["percent"] <= 100.0 for e in copy_events))

            self.assertTrue(meta["verified"])
            self.assertEqual(meta["file_count"], 4)
            self.assertEqual(meta["total_bytes"], 9100)
            self.assertEqual(cfg["initial_backup"], meta)
            save_mock.assert_called_once()
            self.assertEqual(cfg["active_profile_id"], "aktif")

            backup = profiles_root / "_initial_backup"
            self.assertTrue((backup / "appdata" / "a.txt").exists())
            self.assertEqual(
                (backup / "appdata" / "sub" / "b.bin").read_bytes(), b"b" * 5000
            )
            self.assertEqual((backup / "gemini" / "c.dat").read_bytes(), b"c" * 3000)
            self.assertEqual((backup / "antigravity-unified-session").read_bytes(), b"s" * 100)
            self.assertTrue((backup / "backup_meta.json").exists())
            self.assertFalse((profiles_root / "_initial_backup_tmp").exists())

    def test_copy_failure_cleans_temp_and_never_verifies(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            live_appdata, live_gemini, session, profiles_root = self._make_workspace(root)
            cfg = make_cfg(str(profiles_root))
            events = []
            with mock.patch.object(server, "LIVE_APPDATA", live_appdata), \
                    mock.patch.object(server, "LIVE_GEMINI", live_gemini), \
                    mock.patch.object(server, "LIVE_UNIFIED_SESSION", session), \
                    mock.patch.object(server, "detect_blocking_processes", return_value=[]), \
                    mock.patch.object(server, "detect_locked_files", return_value=[]), \
                    mock.patch.object(server, "save_config"), \
                    mock.patch.object(server.shutil, "copytree", side_effect=OSError("disk dolu")):
                with self.assertRaises(OSError):
                    server.perform_safe_initial_backup(cfg, on_progress=events.append)
            phases = [e["phase"] for e in events]
            self.assertIn("backup_scan", phases)
            self.assertIn("backup_copy", phases)
            self.assertNotIn("backup_verify", phases)
            self.assertNotIn("backup_finalize", phases)
            self.assertFalse((profiles_root / "_initial_backup_tmp").exists())
            self.assertFalse((profiles_root / "_initial_backup").exists())
            self.assertFalse(cfg["initial_backup"]["verified"])

    def test_swap_never_moves_work_data_and_only_switches_credential(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            live_appdata, live_gemini, session, profiles_root = self._make_workspace(root)
            target = profiles_root / "hedef"
            (target / "appdata").mkdir(parents=True)
            (target / "gemini").mkdir(parents=True)
            (target / "appdata" / "target.txt").write_bytes(b"TARGET")
            (target / "gemini" / "target2.txt").write_bytes(b"TARGET2")

            cfg = make_cfg(str(profiles_root))
            cfg["profiles"][0]["account_email"] = "aktif@example.com"
            cfg["profiles"][1]["account_email"] = "hedef@example.com"
            live_blob = json.dumps({"id_token_email": "aktif@example.com", "token": "x"}).encode("utf-8")
            target_blob = json.dumps({"id_token_email": "hedef@example.com", "token": "y"}).encode("utf-8")
            events = []

            saved = {}
            def fake_save_vault(_cfg, email, blob):
                saved[email] = blob
                return True

            def fake_load_vault(_cfg, email):
                return target_blob if email == "hedef@example.com" else None

            with mock.patch.object(server, "LIVE_APPDATA", live_appdata), \
                    mock.patch.object(server, "LIVE_GEMINI", live_gemini), \
                    mock.patch.object(server, "LIVE_UNIFIED_SESSION", session), \
                    mock.patch.object(server, "detect_blocking_processes", return_value=[]), \
                    mock.patch.object(server, "detect_locked_files", return_value=[]), \
                    mock.patch.object(server, "_win_read_credential", return_value={"blob": live_blob, "username": "antigravity-unified"}), \
                    mock.patch.object(server, "_win_write_credential") as write_mock, \
                    mock.patch.object(server, "vault_save_credential", side_effect=fake_save_vault), \
                    mock.patch.object(server, "vault_load_credential", side_effect=fake_load_vault), \
                    mock.patch.object(server, "perform_safe_initial_backup") as backup_mock, \
                    mock.patch.object(server, "save_config"):
                result = server.swap_to_profile(cfg, "hedef", on_progress=events.append)

            self.assertTrue(result["swapped"])
            self.assertTrue(result["login_restored"])
            self.assertFalse(result["data_moved"])
            self.assertEqual(cfg["active_profile_id"], "hedef")
            self.assertEqual(saved.get("aktif@example.com"), live_blob)
            write_mock.assert_called_once_with(server.UNIFIED_CRED_TARGET, target_blob, "antigravity-unified")
            backup_mock.assert_not_called()
            self.assertEqual([e["phase"] for e in events], ["profile_swap"])

            # Work data stayed in the live folders; nothing was moved or copied.
            self.assertEqual((live_appdata / "a.txt").read_bytes(), b"a" * 1000)
            self.assertEqual((live_appdata / "sub" / "b.bin").read_bytes(), b"b" * 5000)
            self.assertEqual((live_gemini / "c.dat").read_bytes(), b"c" * 3000)
            self.assertFalse((live_appdata / "target.txt").exists())
            self.assertFalse((profiles_root / "_initial_backup").exists())
            self.assertFalse(cfg["initial_backup"]["verified"])


class BackupEndpointTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        tmp_path = Path(self.tmp.name)
        self.orig_config_path = server.CONFIG_PATH
        server.CONFIG_PATH = tmp_path / "config.json"
        self.cfg = make_cfg(str(tmp_path / "profiles"))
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

    def _post_backup(self, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            payload = json.dumps(body if body is not None else {}).encode("utf-8")
            hdrs = {"Content-Type": "application/json"}
            if headers:
                hdrs.update(headers)
            conn.request("POST", "/api/backup", body=payload, headers=hdrs)
            resp = conn.getresponse()
            raw = resp.read().decode("utf-8")
            return resp.status, resp.getheader("Content-Type"), raw
        finally:
            conn.close()

    def test_backup_streams_progress_ndjson_and_done(self):
        meta = {"verified": True, "file_count": 4, "total_bytes": 9100}

        def fake_backup(cfg, on_progress=None):
            on_progress({"phase": "backup_scan", "bytes_done": 0, "bytes_total": 0, "files_done": 0, "files_total": 0, "percent": 0.0})
            on_progress({"phase": "backup_copy", "bytes_done": 4550, "bytes_total": 9100, "files_done": 2, "files_total": 4, "percent": 50.0})
            on_progress({"phase": "backup_verify", "bytes_done": 9100, "bytes_total": 9100, "files_done": 4, "files_total": 4, "percent": 100.0})
            return meta

        with mock.patch.object(server, "perform_safe_initial_backup", side_effect=fake_backup) as b, \
                mock.patch.object(server, "build_state_payload", return_value={"mock_state": True}):
            status, ctype, raw = self._post_backup({"stream": True})
        self.assertEqual(status, 200)
        self.assertIn("application/x-ndjson", ctype)
        self.assertNotIn("csrf", raw.lower())
        events = [json.loads(line) for line in raw.splitlines() if line.strip()]
        progress = [e for e in events if e.get("type") == "progress"]
        self.assertEqual([e["phase"] for e in progress], ["backup_scan", "backup_copy", "backup_verify"])
        self.assertEqual(progress[1]["percent"], 50.0)
        self.assertEqual(progress[1]["bytes_done"], 4550)
        self.assertEqual(events[-1]["type"], "done")
        self.assertTrue(events[-1]["ok"])
        self.assertEqual(events[-1]["initial_backup"], meta)
        self.assertEqual(events[-1]["state"], {"mock_state": True})
        b.assert_called_once()
        # Lock must be released after the stream finishes.
        self.assertTrue(server._SWITCH_LOCK.acquire(blocking=False))
        server._SWITCH_LOCK.release()

    def test_backup_stream_error_event(self):
        def failing(cfg, on_progress=None):
            on_progress({"phase": "backup_scan", "bytes_done": 0, "bytes_total": 0, "files_done": 0, "files_total": 0, "percent": 0.0})
            raise RuntimeError("disk dolu")

        with mock.patch.object(server, "perform_safe_initial_backup", side_effect=failing):
            status, ctype, raw = self._post_backup({"stream": True})
        self.assertEqual(status, 200)
        self.assertIn("application/x-ndjson", ctype)
        events = [json.loads(line) for line in raw.splitlines() if line.strip()]
        self.assertEqual(events[0]["type"], "progress")
        self.assertEqual(events[-1]["type"], "error")
        self.assertFalse(events[-1]["ok"])
        self.assertIn("disk dolu", events[-1]["error"])

    def test_backup_json_fallback_stays_compatible(self):
        meta = {"verified": True, "file_count": 4, "total_bytes": 9100}
        with mock.patch.object(server, "perform_safe_initial_backup", return_value=meta) as b, \
                mock.patch.object(server, "build_state_payload", return_value={"mock_state": True}):
            status, ctype, raw = self._post_backup({})
        self.assertEqual(status, 200)
        self.assertIn("application/json", ctype)
        data = json.loads(raw)
        self.assertTrue(data["ok"])
        self.assertEqual(data["initial_backup"], meta)
        self.assertEqual(data["state"], {"mock_state": True})
        b.assert_called_once()

    def test_backup_rejected_while_switch_or_backup_in_progress(self):
        self.assertTrue(server._SWITCH_LOCK.acquire(blocking=False))
        try:
            with mock.patch.object(server, "perform_safe_initial_backup") as b:
                status, ctype, raw = self._post_backup({"stream": True})
            data = json.loads(raw)
        finally:
            server._SWITCH_LOCK.release()
        self.assertEqual(status, 409)
        self.assertIn("application/json", ctype)
        self.assertIn("devam ediyor", data["error"])
        b.assert_not_called()


if __name__ == "__main__":
    unittest.main()
