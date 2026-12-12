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


class RainAlertTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {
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
        readings = [{"station_id": key, "value": 1} for key in app.RAINFALL_STATIONS]
        wet = {"items": [{"timestamp": "now", "readings": readings}]}
        self.fetch.side_effect = [wet, TimeoutError(), wet, TimeoutError()]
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
