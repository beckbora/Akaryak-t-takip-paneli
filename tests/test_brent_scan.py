import unittest
from datetime import datetime, timezone, timedelta
from unittest.mock import patch, Mock

from brent_scan import _parse_cif_med, _fetch_chart, _signed_expectation, scan_brent


def spot_page(price, previous, day="18 Dec 2026", prior="17 Dec 2026"):
    return f"""<h2>Latest assessment</h2><div>{price} USD/mt</div>
    <div>{day} · assessment range 1000 – 1100</div>
    <table><tr><th>Date</th><th>Low</th><th>High</th><th>Mid</th><th>Change</th></tr>
    <tr><td>{day}</td><td>1,000</td><td>1,100</td><td>{price}</td><td>1</td></tr>
    <tr><td>{prior}</td><td>1,000</td><td>1,100</td><td>{previous}</td><td>1</td></tr></table>
    <table><tr><th>Date</th><th>Mid</th></tr><tr><td>{day}</td><td>12345</td></tr></table>"""


class BrentTests(unittest.TestCase):
    def test_december_spot_page(self):
        for fuel, price, previous in (
            ("diesel", "1,045.9", "1,047.46"), ("gasoline", "901.09", "897.96")
        ):
            with self.subTest(fuel=fuel):
                data = _parse_cif_med(spot_page(price, previous), fuel)
                self.assertEqual(data["price_usd_mt"], float(price.replace(",", "")))
                self.assertEqual(data["previous_price_usd_mt"], float(previous.replace(",", "")))
                self.assertEqual(data["assessment_date"], "2026-12-18")
                self.assertEqual(data["previous_assessment_date"], "2026-12-17")

    def test_mismatched_latest_row_rejected(self):
        html = spot_page("901.09", "897.96").replace("<td>901.09</td>", "<td>999.09</td>")
        with self.assertRaises(ValueError):
            _parse_cif_med(html, "gasoline")

    def test_legacy_assessment_prose(self):
        html = "<p>latest indicative daily assessment is 900 USD/mt dated 18 Dec 2026, up $5 from the previous daily assessment (17 Dec 2026)</p>"
        self.assertEqual(_parse_cif_med(html, "gasoline")["previous_price_usd_mt"], 895)

    def test_yahoo_daily_previous_not_range_start(self):
        day = datetime(2026, 12, 18, 12, tzinfo=timezone.utc)
        response = Mock()
        response.json.return_value = {"chart": {"result": [{
            "meta": {"regularMarketPrice": 90, "regularMarketTime": int(day.timestamp()), "chartPreviousClose": 120},
            "timestamp": [int((day - timedelta(days=1)).timestamp()), int(day.timestamp())],
            "indicators": {"quote": [{"close": [91, 90]}]}
        }]}}
        with patch("brent_scan.requests.get", return_value=response):
            self.assertEqual(_fetch_chart("BZ=F")["previous_close"], 91)

    def test_partial_feed_keeps_market_quotes_and_one_model(self):
        now = datetime.now(timezone.utc)
        dates = [(now - timedelta(days=i)) for i in (2, 1)]
        def quote(symbol):
            price = 85 if symbol == "BZ=F" else 50
            return {"symbol": symbol, "price": price, "previous_close": price-1,
                    "market_time": int(now.timestamp()),
                    "history": [{"timestamp": int(dt.timestamp()), "price": price} for dt in dates]}
        def cif(fuel):
            if fuel == "diesel":
                raise ValueError("source failed")
            return _parse_cif_med(spot_page("901.09", "897.96",
                dates[1].strftime("%d %b %Y"), dates[0].strftime("%d %b %Y")), fuel)
        with patch("brent_scan._fetch_chart", side_effect=quote), patch("brent_scan._fetch_cif_med", side_effect=cif):
            result = scan_brent(saved={"fuel_models":{"diesel":{"estimated_impact_tl_l":999}}})
        self.assertFalse(result["live_ok"])
        self.assertEqual(result["brent"]["price_usd_bbl"], 85)
        self.assertEqual(result["usdtry"]["rate"], 50)
        self.assertNotIn("diesel", result["fuel_models"])
        self.assertIn("gasoline", result["fuel_models"])
        self.assertNotIn("error", result)

    def test_no_news_comparison_from_single_source(self):
        item = {"fuel_key":"diesel","status":"up","amount":2,"confirmation_count":1,"sources_detail":[{"domain":"haberturk.com"}]}
        self.assertIsNone(_signed_expectation({"items":[item]}, "diesel"))

    def test_no_fictitious_zero_when_all_sources_fail(self):
        with patch("brent_scan._fetch_chart", side_effect=RuntimeError("network")), patch("brent_scan._fetch_cif_med", side_effect=RuntimeError("network")):
            data = scan_brent(saved={"brent":{"price_usd_bbl":90},"fuel_models":{"diesel":{"estimated_impact_tl_l":3}}})
        self.assertFalse(data["live_ok"])
        self.assertEqual(data["brent"], {})
        self.assertEqual(data["fuel_models"], {})


if __name__ == "__main__":
    unittest.main()
