"""Unit tests for weekly quota parsing (stdlib only, no live daemon calls)."""

import unittest
from unittest import mock

import server


SAMPLE_SUMMARY = {
    "response": {
        "groups": [
            {
                "displayName": "Gemini Models",
                "buckets": [
                    {
                        "bucketId": "gemini-weekly",
                        "displayName": "Weekly Limit Remaining",
                        "window": "weekly",
                        "remainingFraction": 0.95436835,
                        "resetTime": "2026-12-24T11:50:56Z",
                    },
                    {
                        "bucketId": "gemini-5h",
                        "displayName": "Five Hour Limit Remaining",
                        "window": "5h",
                        "remainingFraction": 0.85106665,
                        "resetTime": "2026-12-17T16:50:56Z",
                    },
                ],
            },
            {
                "displayName": "Claude and GPT models",
                "buckets": [
                    {
                        "bucketId": "3p-weekly",
                        "displayName": "Weekly Limit Remaining",
                        "window": "weekly",
                        "remainingFraction": 1,
                    },
                    {
                        "bucketId": "3p-5h",
                        "displayName": "Five Hour Limit Remaining",
                        "window": "5h",
                        "remainingFraction": 1,
                    },
                ],
            },
        ]
    }
}

SAMPLE_USER_STATUS = {
    "userStatus": {
        "email": "user@example.com",
        "cascadeModelConfigData": {
            "clientModelConfigs": [
                {
                    "label": "Gemini 4 Neon (High)",
                    "modelId": "gemini-4-neon-high",
                    "quotaInfo": {
                        "remainingFraction": 0.5,
                        "resetTime": "2026-12-17T16:50:56Z",
                    },
                }
            ]
        },
    }
}


class QuotaSummaryParseTests(unittest.TestCase):
    def test_parses_weekly_buckets_per_brand(self):
        weekly = server._parse_quota_summary(SAMPLE_SUMMARY)
        self.assertEqual(weekly["gemini"]["percent"], 95.44)
        self.assertEqual(weekly["gemini"]["reset_at"], "2026-12-24T11:50:56Z")
        self.assertEqual(weekly["gemini"]["source"], "live")
        self.assertEqual(weekly["claude"]["percent"], 100.0)
        self.assertIsNone(weekly["claude"]["reset_at"])

    def test_zero_fraction_with_reset_becomes_zero_percent(self):
        response = {
            "response": {
                "groups": [
                    {
                        "displayName": "Gemini Models",
                        "buckets": [
                            {
                                "bucketId": "gemini-weekly",
                                "window": "weekly",
                                "resetTime": "2026-12-24T11:50:56Z",
                            }
                        ],
                    }
                ]
            }
        }
        weekly = server._parse_quota_summary(response)
        self.assertEqual(weekly["gemini"]["percent"], 0.0)

    def test_missing_or_bad_response_returns_empty(self):
        self.assertEqual(server._parse_quota_summary({}), {})
        self.assertEqual(server._parse_quota_summary({"response": {"groups": "x"}}), {})


class RecordWeeklyLimitsTests(unittest.TestCase):
    def test_record_uses_direct_snapshot_weekly_limits(self):
        profile = {}
        snapshot = {
            "last_synced_at": "2026-12-17T12:00:00+03:00",
            "weekly_limits": {
                "gemini": {
                    "percent": 95.44,
                    "reset_at": "2026-12-24T11:50:56Z",
                    "source": "live",
                }
            },
        }
        server._record_live_weekly_limits(profile, snapshot)
        entry = profile["weekly_limits"]["gemini"]
        self.assertEqual(entry["percent"], 95.44)
        self.assertEqual(entry["reset_at"], "2026-12-24T11:50:56Z")
        self.assertEqual(entry["source"], "live")
        self.assertEqual(entry["synced_at"], "2026-12-17T12:00:00+03:00")

    def test_pool_fallback_still_records_long_window(self):
        profile = {}
        snapshot = {
            "last_synced_at": "2026-12-17T12:00:00Z",
            "pools": [
                {
                    "name": "Gemini Havuzu",
                    "percent": 80.0,
                    "reset_at": "2026-12-24T12:00:00Z",
                }
            ],
        }
        server._record_live_weekly_limits(profile, snapshot)
        self.assertEqual(profile["weekly_limits"]["gemini"]["percent"], 80.0)


class FetchLiveQuotaTests(unittest.TestCase):
    def test_merges_weekly_summary_into_snapshot(self):
        daemon = {"csrfToken": "dummy", "httpsPort": 12345, "httpPort": 0, "pid": 1}
        calls = []

        def fake_request(port, scheme, path, token, payload):
            calls.append(path)
            if path == server.LANGUAGE_SERVER_GET_USER_STATUS:
                return SAMPLE_USER_STATUS
            if path == server.LANGUAGE_SERVER_QUOTA_SUMMARY:
                return SAMPLE_SUMMARY
            raise AssertionError(path)

        with mock.patch.object(server, "find_live_daemon", return_value=daemon), \
                mock.patch.object(server, "_local_json_request", side_effect=fake_request):
            snap = server.fetch_live_quota()

        self.assertEqual(snap["percent"], 50.0)
        self.assertEqual(len(snap["pools"]), 1)
        self.assertIn(server.LANGUAGE_SERVER_QUOTA_SUMMARY, calls)
        self.assertEqual(snap["weekly_limits"]["gemini"]["percent"], 95.44)
        self.assertEqual(snap["weekly_limits"]["claude"]["percent"], 100.0)

    def test_summary_failure_keeps_five_hour_quota(self):
        daemon = {"csrfToken": "dummy", "httpsPort": 12345, "httpPort": 0, "pid": 1}

        def fake_request(port, scheme, path, token, payload):
            if path == server.LANGUAGE_SERVER_GET_USER_STATUS:
                return SAMPLE_USER_STATUS
            raise OSError("summary unavailable")

        with mock.patch.object(server, "find_live_daemon", return_value=daemon), \
                mock.patch.object(server, "_local_json_request", side_effect=fake_request):
            snap = server.fetch_live_quota()

        self.assertEqual(snap["percent"], 50.0)
        self.assertIsNone(snap["weekly_limits"])

    def test_apply_live_snapshot_records_weekly_limits_on_profile(self):
        cfg = {
            "active_profile_id": "varsayilan",
            "profiles": [{"id": "varsayilan"}],
            "quota_cache": {},
        }
        active = cfg["profiles"][0]
        active["account_email"] = "user@example.com"
        active["live_quota"] = None
        snap = {
            "percent": 50.0,
            "reset_at": "2026-12-17T16:50:56Z",
            "last_synced_at": "2026-12-17T12:00:00+03:00",
            "account_email": "user@example.com",
            "pools": [],
            "weekly_limits": {
                "gemini": {"percent": 95.44, "reset_at": "2026-12-24T11:50:56Z", "source": "live"},
                "claude": {"percent": 100.0, "reset_at": None, "source": "live"},
            },
        }
        with mock.patch.object(
            server,
            "sync_active_credential",
            return_value={"present": True, "email": "user@example.com"},
        ):
            stored, warning = server.apply_live_snapshot(cfg, active, snap)

        self.assertEqual(stored, snap)
        self.assertIsNone(warning)
        self.assertEqual(active["weekly_limits"]["gemini"]["percent"], 95.44)
        self.assertEqual(active["weekly_limits"]["gemini"]["source"], "live")
        self.assertEqual(active["weekly_limits"]["claude"]["percent"], 100.0)


if __name__ == "__main__":
    unittest.main()
