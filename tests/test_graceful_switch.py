"""Unit tests for graceful switch flow (stdlib only, fully mocked).

These tests never touch the real Antigravity session, profile folders, or
config.json. All process/file/network/launch operations are mocked.
"""

import http.client
import inspect
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

import server


def make_cfg():
    return {
        "active_profile_id": "aktif",
        "profiles_root": r"C:\fake\AntigravityProfiles",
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
    }


SNAPSHOT = {
    "source": "language_server",
    "percent": 42.5,
    "reset_at": "2026-12-20T08:51:37Z",
    "last_synced_at": "2026-12-16T12:00:00+03:00",
    "pools": [],
    "models": [],
}


class GracefulSwitchTests(unittest.TestCase):
    def test_defaults_are_15_seconds_and_500ms(self):
        params = inspect.signature(server.wait_for_graceful_shutdown).parameters
        self.assertEqual(params["timeout"].default, 15.0)
        self.assertEqual(params["interval"].default, 0.5)

    def test_request_graceful_close_uses_taskkill_without_force(self):
        if server.os.name != "nt":
            self.skipTest("Windows only")
        fake_proc = mock.Mock(returncode=0, stdout="", stderr="")
        with mock.patch.object(server.subprocess, "run", return_value=fake_proc) as run:
            result = server.request_graceful_close()
        self.assertTrue(result["sent"])
        cmd = run.call_args.args[0]
        self.assertEqual(cmd, ["taskkill", "/IM", "Antigravity.exe"])
        self.assertNotIn("/F", cmd)
        self.assertFalse(run.call_args.kwargs.get("shell", False))

    def test_detect_antigravity_processes_matches_related_names(self):
        fake_list = [
            (1, "Antigravity.exe"),
            (2, "language_server.exe"),
            (3, "daemon.exe"),
            (4, "agy.exe"),
            (5, "python.exe"),
            (6, "chrome.exe"),
            (7, "daemon.exe"),
        ]
        paths = {
            3: r"C:\Users\test\.gemini\antigravity\daemon.exe",
            7: r"C:\Windows\System32\unrelated\daemon.exe",
        }
        with mock.patch.object(server, "_iter_windows_processes", return_value=fake_list), \
                mock.patch.object(server, "_process_image_path", side_effect=lambda pid: paths.get(pid, "")):
            hits = server.detect_antigravity_processes()
        self.assertEqual({h["pid"] for h in hits}, {1, 2, 3, 4})

    def test_wait_polls_at_interval_and_succeeds_when_clean(self):
        procs = iter([[{"pid": 1, "name": "Antigravity.exe"}], [], []])
        with mock.patch.object(server, "detect_antigravity_processes", side_effect=lambda: next(procs, [])), \
                mock.patch.object(server, "detect_locked_files", return_value=[]), \
                mock.patch.object(server.time, "sleep") as sleep:
            ok, detail = server.wait_for_graceful_shutdown(timeout=15.0, interval=0.5)
        self.assertTrue(ok)
        self.assertEqual(detail, "temiz")
        sleep.assert_called_once_with(0.5)

    def test_full_flow_order_snapshot_close_lock_swap_launch(self):
        cfg = make_cfg()
        events = []
        proc_calls = {"n": 0}

        def fake_procs():
            proc_calls["n"] += 1
            events.append(("proc_check", proc_calls["n"]))
            if proc_calls["n"] == 1:
                return [{"pid": 42, "name": "Antigravity.exe"}]
            return []

        def fake_fetch():
            events.append(("snapshot", None))
            return dict(SNAPSHOT)

        def fake_save(c):
            events.append(("save_config", dict(c)))

        def fake_close():
            events.append(("graceful_close", None))
            return {"sent": True}

        def fake_locks():
            events.append(("lock_check", None))
            return []

        def fake_swap(c, target_id, on_progress=None):
            events.append(("swap", target_id))
            active = next(p for p in c["profiles"] if p["id"] == "aktif")
            self.assertEqual(active.get("live_quota"), SNAPSHOT)
            if on_progress:
                on_progress(
                    {
                        "phase": "backup_copy",
                        "bytes_done": 25,
                        "bytes_total": 100,
                        "files_done": 1,
                        "files_total": 4,
                        "percent": 25.0,
                    }
                )
            return {"swapped": True, "active_profile_id": target_id}

        def fake_launch(c):
            events.append(("launch", None))
            return {"launched": True}

        step_events = []
        with mock.patch.object(server, "detect_antigravity_processes", side_effect=fake_procs), \
                mock.patch.object(server, "detect_locked_files", side_effect=fake_locks), \
                mock.patch.object(server, "fetch_live_quota", side_effect=fake_fetch), \
                mock.patch.object(server, "sync_active_credential", return_value={"present": True, "email": None}), \
                mock.patch.object(server, "save_config", side_effect=fake_save), \
                mock.patch.object(server, "request_graceful_close", side_effect=fake_close), \
                mock.patch.object(server, "swap_to_profile", side_effect=fake_swap) as swap_mock, \
                mock.patch.object(server, "launch_antigravity", side_effect=fake_launch) as launch_mock, \
                mock.patch.object(server, "build_state_payload", return_value={"mock": True}):
            result = server.graceful_switch_to_profile(
                cfg, "hedef", on_event=step_events.append, timeout=0.05, interval=0.01
            )

        self.assertTrue(result["ok"])
        self.assertIsNone(result["snapshot_warning"])
        swap_mock.assert_called_once()
        launch_mock.assert_called_once()
        names = [e[0] for e in events]
        self.assertLess(names.index("proc_check"), names.index("snapshot"))
        self.assertLess(names.index("snapshot"), names.index("save_config"))
        self.assertLess(names.index("save_config"), names.index("graceful_close"))
        self.assertLess(names.index("graceful_close"), names.index("lock_check"))
        self.assertLess(names.index("lock_check"), names.index("swap"))
        self.assertLess(names.index("swap"), names.index("launch"))
        # Every step transition was emitted in order.
        step_pairs = [
            (e["step"], e["status"]) for e in step_events if e.get("type") == "step"
        ]
        self.assertEqual(
            step_pairs,
            [
                ("snapshot", "start"),
                ("snapshot", "done"),
                ("close", "start"),
                ("close", "done"),
                ("swap", "start"),
                ("swap", "done"),
                ("launch", "start"),
                ("launch", "done"),
            ],
        )
        self.assertEqual(cfg["active_profile_id"], "aktif")  # swap is mocked
        self.assertEqual(cfg["profiles"][0]["live_quota"], SNAPSHOT)
        self.assertIsNotNone(cfg["profiles"][1]["last_opened_at"])
        progress_events = [e for e in step_events if e.get("type") == "progress"]
        self.assertEqual(len(progress_events), 1)
        self.assertEqual(progress_events[0]["phase"], "backup_copy")
        self.assertEqual(progress_events[0]["percent"], 25.0)

    def test_timeout_never_swaps_or_moves_files(self):
        cfg = make_cfg()
        step_events = []
        running = [{"pid": 7, "name": "Antigravity.exe"}]

        with mock.patch.object(server, "detect_antigravity_processes", return_value=running), \
                mock.patch.object(server, "detect_locked_files", return_value=[]), \
                mock.patch.object(server, "fetch_live_quota", return_value=dict(SNAPSHOT)), \
                mock.patch.object(server, "sync_active_credential", return_value={"present": True, "email": None}), \
                mock.patch.object(server, "save_config") as save_mock, \
                mock.patch.object(server, "request_graceful_close") as close_mock, \
                mock.patch.object(server, "swap_to_profile") as swap_mock, \
                mock.patch.object(server, "launch_antigravity") as launch_mock, \
                mock.patch.object(server.os, "rename") as rename_mock, \
                mock.patch.object(server.os, "replace") as replace_mock:
            with self.assertRaises(RuntimeError) as ctx:
                server.graceful_switch_to_profile(
                    cfg,
                    "hedef",
                    on_event=step_events.append,
                    timeout=0.03,
                    interval=0.01,
                )

        self.assertEqual(
            str(ctx.exception),
            "Antigravity 15 sn içinde kapanmadı, açık işlemi kontrol edip manuel kapatın.",
        )
        close_mock.assert_called_once()
        swap_mock.assert_not_called()
        launch_mock.assert_not_called()
        rename_mock.assert_not_called()
        replace_mock.assert_not_called()
        self.assertEqual(cfg["active_profile_id"], "aktif")
        # Snapshot step ran before graceful close, per required order.
        self.assertGreaterEqual(save_mock.call_count, 1)
        self.assertEqual(cfg["profiles"][0]["live_quota"], SNAPSHOT)
        self.assertEqual(cfg["profiles"][1]["last_opened_at"], None)
        self.assertNotIn(("swap", "start"), [(e.get("step"), e.get("status")) for e in step_events])

    def test_file_lock_timeout_also_blocks_swap(self):
        cfg = make_cfg()
        proc_calls = {"n": 0}

        def fake_procs():
            proc_calls["n"] += 1
            if proc_calls["n"] == 1:
                return [{"pid": 7, "name": "Antigravity.exe"}]
            return []

        with mock.patch.object(server, "detect_antigravity_processes", side_effect=fake_procs), \
                mock.patch.object(server, "detect_locked_files", return_value=[r"C:\lock\lockfile"]), \
                mock.patch.object(server, "fetch_live_quota", return_value=dict(SNAPSHOT)), \
                mock.patch.object(server, "sync_active_credential", return_value={"present": True, "email": None}), \
                mock.patch.object(server, "save_config"), \
                mock.patch.object(server, "request_graceful_close"), \
                mock.patch.object(server, "swap_to_profile") as swap_mock, \
                mock.patch.object(server, "launch_antigravity") as launch_mock, \
                mock.patch.object(server.os, "rename") as rename_mock:
            with self.assertRaises(RuntimeError):
                server.graceful_switch_to_profile(
                    cfg, "hedef", timeout=0.03, interval=0.01
                )
        swap_mock.assert_not_called()
        launch_mock.assert_not_called()
        rename_mock.assert_not_called()

    def test_snapshot_failure_warns_and_continues(self):
        cfg = make_cfg()
        events = []
        proc_calls = {"n": 0}

        def fake_procs():
            proc_calls["n"] += 1
            if proc_calls["n"] == 1:
                return [{"pid": 9, "name": "Antigravity.exe"}]
            return []

        def fail_fetch():
            raise RuntimeError("daemon bulunamadı")

        with mock.patch.object(server, "detect_antigravity_processes", side_effect=fake_procs), \
                mock.patch.object(server, "detect_locked_files", return_value=[]), \
                mock.patch.object(server, "fetch_live_quota", side_effect=fail_fetch), \
                mock.patch.object(server, "save_config") as save_mock, \
                mock.patch.object(server, "request_graceful_close") as close_mock, \
                mock.patch.object(server, "swap_to_profile", return_value={"swapped": True}) as swap_mock, \
                mock.patch.object(server, "launch_antigravity", return_value={"launched": True}) as launch_mock, \
                mock.patch.object(server, "build_state_payload", return_value={"mock": True}):
            result = server.graceful_switch_to_profile(
                cfg, "hedef", on_event=events.append, timeout=0.05, interval=0.01
            )

        self.assertTrue(result["ok"])
        self.assertIn("Snapshot alınamadı", result["snapshot_warning"])
        self.assertIn("daemon bulunamadı", result["snapshot_warning"])
        self.assertTrue(any(e.get("type") == "warning" for e in events))
        close_mock.assert_called_once()
        swap_mock.assert_called_once()
        launch_mock.assert_called_once()
        self.assertEqual(cfg["profiles"][0]["live_quota"], None)

    def test_not_running_skips_snapshot_and_close(self):
        cfg = make_cfg()
        events = []
        with mock.patch.object(server, "detect_antigravity_processes", return_value=[]), \
                mock.patch.object(server, "detect_locked_files", return_value=[]), \
                mock.patch.object(server, "fetch_live_quota") as fetch_mock, \
                mock.patch.object(server, "save_config"), \
                mock.patch.object(server, "request_graceful_close") as close_mock, \
                mock.patch.object(server, "swap_to_profile", return_value={"swapped": True}) as swap_mock, \
                mock.patch.object(server, "launch_antigravity", return_value={"launched": True}) as launch_mock, \
                mock.patch.object(server, "build_state_payload", return_value={"mock": True}):
            result = server.graceful_switch_to_profile(cfg, "hedef", on_event=events.append)
        self.assertTrue(result["ok"])
        fetch_mock.assert_not_called()
        close_mock.assert_not_called()
        swap_mock.assert_called_once()
        launch_mock.assert_called_once()
        step_pairs = [(e.get("step"), e.get("status")) for e in events if e.get("type") == "step"]
        self.assertIn(("close", "skipped"), step_pairs)


class SwitchEndpointTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        tmp_path = Path(self.tmp.name)
        self.orig_config_path = server.CONFIG_PATH
        server.CONFIG_PATH = tmp_path / "config.json"
        self.cfg = make_cfg()
        self.cfg["profiles_root"] = str(tmp_path / "profiles")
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

    def _post_switch(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request(
                "POST",
                "/api/profiles/hedef/switch",
                body=b"{}",
                headers={"Content-Type": "application/json"},
            )
            resp = conn.getresponse()
            raw = resp.read().decode("utf-8")
            return resp.status, resp.getheader("Content-Type"), raw
        finally:
            conn.close()

    def test_switch_endpoint_streams_ndjson_steps(self):
        def fake_switch(cfg, target_id, on_event=None):
            on_event({"type": "step", "step": "snapshot", "status": "start"})
            on_event({"type": "step", "step": "snapshot", "status": "done"})
            on_event({"type": "step", "step": "close", "status": "start"})
            on_event({"type": "step", "step": "close", "status": "done"})
            on_event({"type": "step", "step": "swap", "status": "start"})
            on_event({"type": "step", "step": "swap", "status": "done"})
            on_event({"type": "step", "step": "launch", "status": "start"})
            on_event({"type": "step", "step": "launch", "status": "done"})
            return {
                "ok": True,
                "swap": {"swapped": True, "message": "geçildi"},
                "launch": {"launched": True},
                "snapshot_warning": None,
                "state": {"mock_state": True},
            }

        with mock.patch.object(server, "graceful_switch_to_profile", side_effect=fake_switch) as sw:
            status, ctype, raw = self._post_switch()
        self.assertEqual(status, 200)
        self.assertIn("application/x-ndjson", ctype)
        self.assertNotIn("csrf", raw.lower())
        events = [json.loads(line) for line in raw.splitlines() if line.strip()]
        step_pairs = [(e["step"], e["status"]) for e in events if e.get("type") == "step"]
        self.assertEqual(
            step_pairs,
            [
                ("snapshot", "start"),
                ("snapshot", "done"),
                ("close", "start"),
                ("close", "done"),
                ("swap", "start"),
                ("swap", "done"),
                ("launch", "start"),
                ("launch", "done"),
            ],
        )
        self.assertEqual(events[-1]["type"], "done")
        self.assertTrue(events[-1]["ok"])
        self.assertEqual(events[-1]["state"], {"mock_state": True})
        sw.assert_called_once()

    def test_switch_endpoint_rejects_concurrent_request(self):
        self.assertTrue(server._SWITCH_LOCK.acquire(blocking=False))
        try:
            with mock.patch.object(server, "graceful_switch_to_profile") as sw:
                status, ctype, raw = self._post_switch()
            data = json.loads(raw)
        finally:
            server._SWITCH_LOCK.release()
        self.assertEqual(status, 409)
        self.assertIn("application/json", ctype)
        self.assertIn("zaten devam ediyor", data["error"])
        sw.assert_not_called()

    def test_switch_endpoint_returns_error_event_on_timeout(self):
        def fake_switch(cfg, target_id, on_event=None):
            on_event({"type": "step", "step": "snapshot", "status": "start"})
            on_event({"type": "step", "step": "snapshot", "status": "done"})
            on_event({"type": "step", "step": "close", "status": "start"})
            raise RuntimeError(
                "Antigravity 15 sn içinde kapanmadı, açık işlemi kontrol edip manuel kapatın."
            )

        with mock.patch.object(server, "graceful_switch_to_profile", side_effect=fake_switch):
            status, ctype, raw = self._post_switch()
        self.assertEqual(status, 200)
        events = [json.loads(line) for line in raw.splitlines() if line.strip()]
        self.assertEqual(events[-1]["type"], "error")
        self.assertFalse(events[-1]["ok"])
        self.assertIn("15 sn içinde kapanmadı", events[-1]["error"])


if __name__ == "__main__":
    unittest.main()
