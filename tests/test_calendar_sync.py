import io
import json
import os
import runpy
import stat
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import date, datetime, timedelta
from unittest.mock import patch

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.append(PROJECT_ROOT)

from core.calendar_sync import CalendarSync
from core.google_auth import SCOPES
from core.mailer import Mailer
from core.notifier import Notifier


class TestCalendarSync(unittest.TestCase):
    def test_parse_deadline_various_formats(self):
        cases = [
            ("2026-12-10", date(2026, 12, 10)),
            ("03.Nov.2026", date(2026, 11, 3)),
            ("Monday, September 28, 2026", date(2026, 9, 28)),
            ("Sunday, October 4, 2026", date(2026, 10, 4)),
            ("2026-11-27", date(2026, 11, 27)),
            ("2026-12-15", date(2026, 12, 15)),
            ("Unspecified", None),
            ("unspecified", None),
            (None, None),
            ("", None),
        ]
        for raw, expected in cases:
            with self.subTest(raw=raw):
                parsed = CalendarSync.parse_deadline(raw)
                self.assertEqual(parsed, expected)

    def test_build_event_body(self):
        sample_offering = {
            "id": 80,
            "title": "PhD Student in Theoretical Physics: Quantum Sensing with Anharmonic Systems",
            "institution": "Stockholm University",
            "location": "Stockholm, Sweden",
            "deadline": "2026-11-03",
            "url": "https://example.com/stockholm-job"
        }
        sample_eval = {
            "total_score": 9.1,
            "score_academic": 9.5,
            "score_geography": 10.0,
            "score_financial": 8.0,
            "evaluation_summary": "Strong synergy with non-perturbative quantum models."
        }
        event = CalendarSync.build_event_body(sample_offering, sample_eval)
        self.assertIsNotNone(event)
        self.assertEqual(event["start"]["date"], "2026-11-03")
        self.assertEqual(event["end"]["date"], "2026-11-04") # Google Calendar all-day exclusive end
        self.assertIn("Stockholm University", event["summary"])
        self.assertIn("9.1/10", event["summary"])
        self.assertEqual(event["colorId"], "11")
        self.assertEqual(event["extendedProperties"]["private"]["hypatia_offering_id"], "80")

    def test_build_event_body_unspecified_deadline(self):
        sample = {
            "id": 67,
            "title": "Research Fellowship: Theoretical Physics",
            "institution": "CERN",
            "deadline": "Unspecified"
        }
        event = CalendarSync.build_event_body(sample)
        self.assertIsNone(event)

    def test_mailer_refresh_preserves_calendar_scopes(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            token_path = os.path.join(tmpdir, "token.json")
            token_payload = {
                "token": "expired-access-token",
                "refresh_token": "dummy-refresh-token",
                "token_uri": "https://oauth2.googleapis.com/token",
                "client_id": "dummy-client-id",
                "client_secret": "dummy-client-secret",
                "scopes": list(SCOPES),
                "expiry": (datetime.utcnow() - timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ"),
            }
            with open(token_path, "w", encoding="utf-8") as f:
                json.dump(token_payload, f)

            def fake_refresh_grant(
                request, token_uri, refresh_token, client_id, client_secret,
                scopes=None, rapt_token=None, enable_reauth_refresh=False
            ):
                # Ensure refresh requests ALL scopes stored in token.json, not just gmail.send
                self.assertEqual(set(scopes or []), set(SCOPES))
                return (
                    "new-access-token",
                    refresh_token,
                    datetime.utcnow() + timedelta(hours=1),
                    {"scope": " ".join(SCOPES)},
                    None,
                )

            with patch("core.mailer.GMAIL_TOKEN_PATH", token_path), \
                 patch("core.calendar_sync.GMAIL_TOKEN_PATH", token_path), \
                 patch("google.oauth2.reauth.refresh_grant", side_effect=fake_refresh_grant), \
                 patch("googleapiclient.discovery.build", side_effect=lambda api, ver, credentials=None: (api, ver, list(credentials.scopes or []))):
                gmail_svc = Mailer._get_gmail_service()
                self.assertIsNotNone(gmail_svc)
                self.assertEqual(gmail_svc[0], "gmail")

                with open(token_path, "r", encoding="utf-8") as f:
                    refreshed_data = json.load(f)
                self.assertEqual(set(refreshed_data["scopes"]), set(SCOPES))
                self.assertEqual(stat.S_IMODE(os.stat(token_path).st_mode), 0o600)

                # Force expiry again and verify CalendarSync refresh also keeps gmail.send
                refreshed_data["expiry"] = (datetime.utcnow() - timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
                with open(token_path, "w", encoding="utf-8") as f:
                    json.dump(refreshed_data, f)

                cal_svc = CalendarSync.get_calendar_service()
                self.assertIsNotNone(cal_svc)
                self.assertEqual(cal_svc[0], "calendar")

                with open(token_path, "r", encoding="utf-8") as f:
                    cal_refreshed_data = json.load(f)
                self.assertEqual(set(cal_refreshed_data["scopes"]), set(SCOPES))

    def test_calendar_service_logs_when_scope_missing(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            token_path = os.path.join(tmpdir, "token.json")
            with open(token_path, "w", encoding="utf-8") as f:
                json.dump({
                    "token": "valid-access-token",
                    "refresh_token": "dummy-refresh-token",
                    "token_uri": "https://oauth2.googleapis.com/token",
                    "client_id": "dummy-client-id",
                    "client_secret": "dummy-client-secret",
                    "scopes": ["https://www.googleapis.com/auth/gmail.send"],
                    "expiry": (datetime.utcnow() + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                }, f)

            buf = io.StringIO()
            with patch("core.calendar_sync.GMAIL_TOKEN_PATH", token_path), \
                 redirect_stdout(buf):
                svc = CalendarSync.get_calendar_service()

            self.assertIsNone(svc)
            self.assertIn("lacks 'calendar' scope", buf.getvalue())

    def test_notifier_warns_when_calendar_sync_returns_none(self):
        offering = {
            "id": 999,
            "title": "PhD in QCD",
            "institution": "Test Uni",
            "location": "Stockholm",
            "deadline": "2027-01-15",
            "url": "https://example.com",
        }
        evaluation = {
            "total_score": 8.5,
            "score_academic": 9.0,
            "score_geography": 9.0,
            "score_financial": 8.0,
            "evaluation_summary": "Good fit.",
        }
        buf = io.StringIO()
        with patch.object(Mailer, "send_phd_alert", return_value=True), \
             patch.object(CalendarSync, "sync_offering", return_value=None), \
             patch.object(Notifier, "_append_to_alerts_md", return_value=None), \
             redirect_stdout(buf):
            Notifier.notify_high_score(offering, evaluation)

        self.assertIn("Google Calendar sync skipped or failed", buf.getvalue())

    def test_cli_entry_does_not_shadow_date_parser(self):
        buf = io.StringIO()
        with patch.object(sys, "argv", ["core/calendar_sync.py", "--status"]), \
             patch("core.google_auth.get_google_credentials", return_value=None), \
             redirect_stdout(buf):
            ns = runpy.run_path(
                os.path.join(PROJECT_ROOT, "core", "calendar_sync.py"),
                run_name="__main__",
            )
        self.assertEqual(ns["CalendarSync"].parse_deadline("2026-12-06"), date(2026, 12, 6))


if __name__ == "__main__":
    unittest.main()
