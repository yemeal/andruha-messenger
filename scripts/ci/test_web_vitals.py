"""Проверки группировки и фильтрации браузерных метрик."""

import json
import unittest

from web_vitals import summarize


class WebVitalsTests(unittest.TestCase):
    def test_p75_uses_valid_samples_by_build_device_and_route(self):
        def sample(key, values, status=204):
            return json.dumps({"status": status, "vitals": f"{key}/{values}"})

        key = "aBcd_1-2/mobile/app"
        rows = [sample(key, f"-/-/{v}/-/800") for v in [100, 0, 900, 20]]
        rows.extend([
            sample(key, "-/-/300/-/800", 400),
            sample(key, "-/-/300/-/800?secret"),
            sample(key, "-/-/300/-/1234567"),
            sample("aBcd_1-2/desktop/app", "-/-/-/160/-"),
            sample("aBcd_1-2/mobile/home", "-/-/10/-/-"),
            sample("01234567/mobile/app", "500/-/-/-/-"),
            '{"status":204,"vitals":[]}',
            "invalid",
        ])
        result = list(summarize(rows))
        self.assertEqual(len(result), 5)
        self.assertIn({
            "build": "aBcd_1-2", "device": "mobile", "page": "app",
            "metric": "CLS", "n": 4, "p75": 0.1,
        }, result)
        self.assertNotIn("LCP", [row["metric"] for row in result])
