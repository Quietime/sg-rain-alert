from datetime import datetime, timedelta
import io
import json
import os
import smtplib
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

import rain_alert as app

AREAS = ["Demo North", "Demo South"]
STATIONS = {"S001": "Demo North", "S002": "Demo South"}


class RainAlertTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {
            "RAIN_LOCATIONS": json.dumps({"areas": AREAS, "stations": STATIONS}),
            "SMTP_SERVER": "smtp.example.org", "SMTP_USER": "sender@example.org",
            "SMTP_PASS": "test", "SMTP_PORT": "465", "TO_EMAIL": "",
        }, clear=True))
        self.secure = self.enterContext(patch.object(smtplib, "SMTP_SSL"))
        self.starttls = self.enterContext(patch.object(smtplib, "SMTP"))
        self.fetch = self.enterContext(patch.object(app, "fetch_json"))
        self.logs = self.enterContext(redirect_stdout(io.StringIO()))
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(app, "STATE_FILE", str(Path(tmp) / "state.json")))

    def test_tls_and_default_address(self):
        app.send_email([], [], "", {})
        client = self.secure.return_value.__enter__.return_value
        self.assertEqual(client.sendmail.call_args.args[1], ["sender@example.org"])
        self.assertTrue(self.secure.call_args.kwargs["context"].check_hostname)
        self.starttls.assert_not_called()

    def test_explicit_recipient_and_starttls(self):
        os.environ.update(SMTP_PORT="587", TO_EMAIL="reader@example.org")
        app.send_email([], [], "", {})
        client = self.starttls.return_value.__enter__.return_value
        self.assertTrue(client.starttls.call_args.kwargs["context"].check_hostname)
        self.assertEqual(client.sendmail.call_args.args[1], ["reader@example.org"])
        self.secure.assert_not_called()

    def test_rejection_does_not_print_address(self):
        client = self.secure.return_value.__enter__.return_value
        client.sendmail.side_effect = smtplib.SMTPRecipientsRefused({"reader@example.org": (550, b"no")})
        with self.assertRaises(RuntimeError) as err:
            app.send_email([], [], "", {})
        self.assertNotIn("@", str(err.exception))

    def test_partial_failure_alert_and_cooldown(self):
        readings = [{"station_id": key, "value": 1} for key in STATIONS]
        wet = {"items": [{"timestamp": datetime.now(app.SGT).isoformat(), "readings": readings}]}
        self.fetch.side_effect = [wet, TimeoutError(), TimeoutError()] * 2
        app.main()
        app.main()
        self.secure.assert_called_once()
        self.assertGreater(json.loads(Path(app.STATE_FILE).read_text())["last_email_ts"], 0)
        self.assertNotIn("@", self.logs.getvalue())

    def test_missing_data_is_not_dry(self):
        self.fetch.return_value = {"items": [{"timestamp": "", "readings": [], "forecasts": [], "valid_period": {}}]}
        with self.assertRaisesRegex(RuntimeError, "Both weather sources"):
            app.main()
        self.secure.assert_not_called()

    def test_reject_header_injection(self):
        os.environ["TO_EMAIL"] = "reader@example.org\nBcc: other@example.org"
        with self.assertRaises(ValueError):
            app.send_email([], [], "", {})
        self.secure.assert_not_called()

    @staticmethod
    def readings(values, minutes=0, v2=False):
        now = datetime.now(app.SGT) - timedelta(minutes=minutes)
        rows = [{"stationId" if v2 else "station_id": k, "value": v} for k, v in values.items()]
        if v2:
            return {"code": 0, "data": {"readings": [{"timestamp": now.isoformat(), "data": rows}]}}
        return {"items": [{"timestamp": now.isoformat(), "readings": rows}]}

    @staticmethod
    def forecast(start, end, weather="Showers"):
        now = datetime.now(app.SGT)
        return {"valid_period": {"start": (now + timedelta(minutes=start)).isoformat(),
                                 "end": (now + timedelta(minutes=end)).isoformat()},
                "forecasts": [{"area": area, "forecast": weather} for area in AREAS]}

    def test_incomplete_stations_use_v2_preserving_more_recent_observations(self):
        self.fetch.side_effect = [
            self.readings({"S001": 2, "another": 10}, minutes=2),
            self.readings({"S001": 0, "S002": 1}, minutes=5, v2=True),
        ]
        alerts, rows, timestamp = app.check_realtime_rainfall(STATIONS)
        self.assertEqual([r["rainfall_mm"] for r in alerts], [2, 1])
        self.assertEqual(len(rows), 2)
        self.assertIn("S001", timestamp)
        self.assertIn("S002", timestamp)
        self.assertEqual(self.fetch.call_count, 2)

    def test_unavailable_fallback_does_not_hide_a_valid_wet_station(self):
        self.fetch.side_effect = [self.readings({"S002": 1}), TimeoutError()]
        alerts, rows, _ = app.check_realtime_rainfall(STATIONS)
        self.assertEqual(len(rows), 1)
        self.assertEqual(alerts[0]["station_id"], "S002")
        self.assertIn("Missing rainfall stations::1 unavailable", self.logs.getvalue())

    def test_fresh_snapshot_wins_over_stale_or_future_items_without_extra_request(self):
        items = []
        for age, value in [(55, 50), (-15, 40), (8, 2), (3, 0)]:
            items += self.readings(dict.fromkeys(STATIONS, value), age)["items"]
        self.fetch.return_value = {"items": items}
        alerts, rows, _ = app.check_realtime_rainfall(STATIONS)
        self.assertEqual(alerts, [])
        self.assertEqual(len(rows), 2)
        self.fetch.assert_called_once()

    def test_invalid_readings_cannot_create_an_alert_or_claim_dry_weather(self):
        for value in (True, "thunder", -1, float("nan"), float("inf"), None):
            with self.subTest(value=value):
                self.fetch.return_value = self.readings(dict.fromkeys(STATIONS, value))
                with self.assertRaises(ValueError):
                    app.check_realtime_rainfall(STATIONS)

    def test_expired_and_future_forecasts_are_never_sent(self):
        self.fetch.return_value = {"items": [self.forecast(-130, -10), self.forecast(10, 130)]}
        with self.assertRaises(ValueError):
            app.check_forecast(AREAS)

    def test_invalid_primary_forecast_can_recover_via_v2(self):
        self.fetch.side_effect = [
            {"items": [self.forecast(-140, -20)]},
            {"code": 0, "data": {"items": [self.forecast(-60, 60, "Cloudy")]}},
        ]
        alerts, rows, _ = app.check_forecast(AREAS)
        self.assertFalse(alerts)
        self.assertEqual(len(rows), 2)
        self.assertEqual(self.fetch.call_count, 2)

    def test_stale_rain_and_expired_forecast_fail_without_smtp(self):
        old = self.readings(dict.fromkeys(STATIONS, 1), minutes=50)
        expired = {"items": [self.forecast(-130, -10)]}
        self.fetch.side_effect = [old, old, expired, expired]
        with self.assertRaisesRegex(RuntimeError, "Both weather sources"):
            app.main()
        self.secure.assert_not_called()

    def test_invalid_cooldown_never_disables_alerts_indefinitely(self):
        for raw in ('truncated', 'null', '[]', '{"last_email_ts": "later"}', '{"last_email_ts": Infinity}',
                    '{"last_email_ts": 9999999999999}'):
            with self.subTest(raw=raw):
                Path(app.STATE_FILE).write_text(raw)
                self.assertFalse(app.is_in_cooldown(app.load_state()))
        with patch.object(app.time, "time", return_value=10000):
            self.assertTrue(app.is_in_cooldown({"last_email_ts": 8201}))
            self.assertFalse(app.is_in_cooldown({"last_email_ts": 8200}))

    def test_failed_delivery_does_not_consume_the_cooldown(self):
        self.fetch.side_effect = [self.readings(dict.fromkeys(STATIONS, 0.3)),
                                  {"items": [self.forecast(-15, 105)]}]
        client = self.secure.return_value.__enter__.return_value
        client.sendmail.side_effect = smtplib.SMTPServerDisconnected("connection lost")
        with self.assertRaisesRegex(RuntimeError, "Mail delivery failed"):
            app.main()
        self.assertFalse(Path(app.STATE_FILE).exists())

    def test_full_fresh_payload_needs_no_fallback(self):
        wet = self.readings({"S002": 0, "S001": 0.5})
        self.fetch.side_effect = [wet, {"items": [self.forecast(-10, 110, "Cloudy")]}]
        with patch.object(app, "send_email") as deliver:
            app.main()
            self.assertEqual(self.fetch.call_count, 2)
            self.assertEqual([r["station_id"] for r in deliver.call_args.args[0]], ["S001"])
            self.assertEqual(deliver.call_args.args[1], [])

    def test_invalid_v2_status_cannot_expose_stale_results(self):
        payload = self.readings({"S002": 1, "S001": 0}, v2=True)
        payload["code"] = 400
        self.fetch.side_effect = [TimeoutError(), payload]
        with self.assertRaises(ValueError):
            app.check_realtime_rainfall(STATIONS)

    def test_partial_forecast_combines_only_matching_periods(self):
        forecast = self.forecast(-50, 70)
        a, b = forecast["forecasts"]
        self.fetch.side_effect = [{"items": [{**forecast, "forecasts": [a]}]},
                                  {"code": 0, "data": {"items": [{**forecast, "forecasts": [b]}]}}]
        self.assertEqual(len(app.check_forecast(AREAS)[0]), 2)
        self.fetch.side_effect = [{"items": [{**forecast, "forecasts": [a]}]},
                                  {"items": [{**self.forecast(-10, 110), "forecasts": [b]}]}]
        alerts, rows, period = app.check_forecast(AREAS)
        self.assertEqual([row["area"] for row in alerts], [b["area"]])
        self.assertNotEqual(period["start"], forecast["valid_period"]["start"])

    def test_unconfigured_runner_never_contacts_network_or_guesses_locations(self):
        os.environ.pop("RAIN_LOCATIONS", None)
        os.environ["GITHUB_ACTIONS"] = "true"
        app.main()
        self.fetch.assert_not_called()
        self.secure.assert_not_called()
        self.assertIn("RAIN_LOCATIONS", self.logs.getvalue())

    def test_invalid_preference_is_rejected_without_echoing_the_value(self):
        for value in ["not valid", "[]", '{"areas": [], "stations": {}}',
                      '{"areas":["Private place"], "stations":{"wrong":"bad"}}']:
            with self.subTest(value=value):
                os.environ["RAIN_LOCATIONS"] = value
                with self.assertRaises(ValueError) as caught:
                    app.main()
                self.assertNotIn("Private place", str(caught.exception))
        self.fetch.assert_not_called()

    def test_dry_run_hides_location_and_does_not_change_cooldown(self):
        self.fetch.side_effect = [self.readings({"S001": 2, "S002": 1}),
                                  {"items": [self.forecast(-25, 95)]}]
        app.main(dry_run=True)
        self.secure.assert_not_called()
        self.starttls.assert_not_called()
        self.assertFalse(Path(app.STATE_FILE).exists())
        for label in ["S001", "S002", "Demo North", "Demo South"]:
            self.assertNotIn(label, self.logs.getvalue())

    def test_github_runner_ignores_untracked_local_preferences(self):
        import locations
        os.environ.pop("RAIN_LOCATIONS", None)
        config = Path(app.STATE_FILE).with_name("preferences.json")
        config.write_text(json.dumps({"areas": AREAS, "stations": STATIONS}))
        with patch.object(locations, "LOCAL_FILE", config):
            self.assertEqual(locations.load_locations().stations, STATIONS)
            with patch.dict(os.environ, {"GITHUB_ACTIONS": "true"}):
                self.assertIsNone(locations.load_locations())

    def test_environment_takes_precedence_and_duplicates_do_not_duplicate_alerts(self):
        import locations
        os.environ["RAIN_LOCATIONS"] = json.dumps({"areas": AREAS + [AREAS[0]], "stations": STATIONS})
        with patch.object(locations, "LOCAL_FILE", Path(app.STATE_FILE)):
            self.assertEqual(locations.load_locations().areas, tuple(AREAS))

    def test_partial_source_failure_does_not_log_private_names(self):
        self.fetch.side_effect = [self.readings({"S002": 1}), TimeoutError(), TimeoutError(), TimeoutError()]
        app.main(dry_run=True)
        logs = self.logs.getvalue()
        self.assertIn("Missing rainfall stations", logs)
        for value in list(STATIONS) + AREAS:
            self.assertNotIn(value, logs)
