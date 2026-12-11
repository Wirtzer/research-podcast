from datetime import date, datetime, timedelta
from decimal import Decimal
import http.client
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time as clock
import unittest
from zoneinfo import ZoneInfo

import episode_sources
import live_context
from live_context import (DEFAULT_MARKETS, EASTERN, collect, forecast, fred_close, fred_observations,
                          load_config, market_snapshot)

PACIFIC = ZoneInfo("America/Los_Angeles")
GROUPS, INDEXES, THEMES = DEFAULT_MARKETS["groups"], DEFAULT_MARKETS["indexes"], DEFAULT_MARKETS["themes"]
NWS = "https://api.weather.gov/gridpoints/SEW/125,68/forecast"


def snapshot_quotes(observed, chip_move=2.0):
    stamp = observed.timestamp()
    quotes = {}
    for group, (proxy, members) in GROUPS.items():
        move = chip_move if group == "Chip stocks" else -0.2
        for symbol in [proxy, *(symbol for _name, symbol in members)]:
            quotes[symbol] = {"price": 100 * (1 + move / 100), "previous": 100.0, "time": stamp}
    for _name, symbol in INDEXES:
        quotes[symbol] = {"price": 101.0, "previous": 100.0, "time": stamp}
    for index, (_name, symbol) in enumerate(THEMES):
        quotes[symbol] = {"price": 100.0 + index - 7, "previous": 100.0, "time": stamp}
    quotes["^VIX"] = {"price": 19.0, "previous": 20.0, "time": stamp}
    quotes["^TNX"] = {"price": 4.25, "previous": 4.2, "time": stamp}
    return quotes


def engine_accepts(row, now):
    return episode_sources._context_entry(row, "markets", now.astimezone(PACIFIC).date(), now, legacy=False)


def restamp(quotes, symbol, when):
    return {**quotes, symbol: {**quotes[symbol], "time": when.timestamp()}}


class WeatherTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 8, 7, 30, tzinfo=PACIFIC)
        self.period = {"isDaytime": True, "startTime": self.now.isoformat(), "temperature": 54,
                       "temperatureUnit": "F", "shortForecast": "Rain", "probabilityOfPrecipitation": {"value": 77}}
        self.properties = {"updateTime": (self.now - timedelta(minutes=5)).isoformat(), "periods": [self.period]}

    def test_forecast_names_the_place_high_and_rain_chance(self):
        row = forecast({"properties": self.properties}, NWS, "Portland", self.now.date(), self.now)
        self.assertEqual(row["summary"], "Portland: Rain, with a high near 54 degrees Fahrenheit. "
                                         "Chance of precipitation: 77 percent.")
        self.assertEqual(row["source"], NWS)

    def test_forecast_updated_late_last_night_is_used(self):
        properties = {**self.properties, "updateTime": "2026-12-07T23:50:36-08:00"}
        row = forecast({"properties": properties}, NWS, "Portland", self.now.date(), self.now)
        self.assertIn("high near 54", row["summary"])

    def test_forecast_issued_yesterday_or_for_tomorrow_is_rejected(self):
        for change in ({"updateTime": (self.now - timedelta(days=1)).isoformat()},
                       {"periods": [{**self.period, "startTime": (self.now + timedelta(days=1)).isoformat()}]}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                forecast({"properties": {**self.properties, **change}}, NWS, "Portland", self.now.date(), self.now)


class FredTests(unittest.TestCase):
    def test_fred_cites_two_dated_prior_closes(self):
        def fetch(series, start, end):
            self.assertEqual((start.isoformat(), end.isoformat()), ("2026-11-30", "2026-12-07"))
            raw = f"observation_date,{series}\n2026-12-03,100.00\n2026-12-04,110.00\n2026-12-07,99.00\n"
            return fred_observations(raw.encode(), series, start, end)

        point = fred_close(date(2026, 12, 8), fetch)
        self.assertEqual((point["session"], point["as_of"]), ("reported_close", "2026-12-07T23:59:59-05:00"))
        self.assertIn("S&P 500 -10.00%", point["summary"])
        self.assertIn("2026-12-04 close", point["summary"])

    def test_fred_uses_the_latest_close_all_three_indexes_share(self):
        def fetch(series, _start, _end):
            sessions = (date(2026, 12, 4), date(2026, 12, 7)) + (() if series == "DJIA" else (date(2026, 12, 8),))
            return {session: Decimal(100 + index) for index, session in enumerate(sessions)}

        self.assertIn("2026-12-07 regular-session close", fred_close(date(2026, 12, 9), fetch)["summary"])

    def test_fred_rejects_stale_or_bad_closes(self):
        close = Decimal("101")
        with self.assertRaises(ValueError):
            fred_close(date(2026, 12, 8), lambda *_: {date(2026, 12, 2): close, date(2026, 12, 3): close})
        start, end = date(2026, 11, 30), date(2026, 12, 7)
        for row in ("2026-12-08,100", "2026-12-07,NaN", "2026-12-07,0", "2026-12-06,99",
                    "2026-12-07,102\n2026-12-07,103"):
            with self.subTest(row=row), self.assertRaises(ValueError):
                fred_observations(f"observation_date,SP500\n{row}\n".encode(), "SP500", start, end)


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        self.observed = datetime(2026, 12, 9, 10, 3, tzinfo=EASTERN)
        self.now = self.observed + timedelta(minutes=1)

    def test_live_snapshot_names_leading_group_and_passes_engine_checks(self):
        row = market_snapshot(snapshot_quotes(self.observed), self.now)
        self.assertEqual(row["session"], "intraday")
        self.assertTrue(row["summary"].startswith("As of 10:03 a.m. Eastern, 33 minutes after the open"))
        self.assertLessEqual(len(row["summary"]), 700)
        self.assertIn("Chip stocks +2.00%", row["summary"])
        self.assertIn(f"Theme funds rising most: {THEMES[-1][0]} +6.00%, {THEMES[-2][0]} +5.00%.", row["summary"])
        self.assertIn(f"Theme funds falling most: {THEMES[0][0]} -7.00%, {THEMES[1][0]} -6.00%.", row["summary"])
        self.assertNotIn("Bitcoin", row["summary"])
        accepted = engine_accepts(row, self.now)
        self.assertEqual(accepted["session"], "intraday")
        self.assertTrue(accepted["lead"]["summary"].startswith("Chip stocks are gaining."))

    def test_crypto_is_spoken_only_while_the_market_is_open(self):
        quotes = snapshot_quotes(self.observed)
        quotes["BTC-USD"] = {"price": 106.0, "previous": 100.0, "time": self.observed.timestamp()}
        self.assertIn("Bitcoin $106.00 (+6.0% since midnight UTC)", market_snapshot(quotes, self.now)["summary"])

    def test_closed_market_snapshot_is_a_dated_reported_close(self):
        now = datetime(2026, 12, 9, 10, 3, tzinfo=EASTERN) - timedelta(hours=4)
        row = market_snapshot(snapshot_quotes(datetime(2026, 12, 8, 16, 0, 5, tzinfo=EASTERN)), now)
        self.assertEqual(row["session"], "reported_close")
        self.assertIn("2026-12-08 regular-session close", row["summary"])
        self.assertEqual(engine_accepts(row, now)["session_date"], "2026-12-08")

    def test_quotes_from_another_moment_are_dropped_or_rejected(self):
        yesterday = self.observed - timedelta(hours=18)
        with self.assertRaises(ValueError):
            market_snapshot(restamp(snapshot_quotes(self.observed), "^DJI", yesterday), self.now)
        chips = GROUPS["Chip stocks"][0]
        quotes = restamp(snapshot_quotes(self.observed, chip_move=9.0), chips, yesterday)
        self.assertNotIn("Chip stocks", market_snapshot(quotes, self.now)["summary"])
        quotes = restamp(snapshot_quotes(self.observed), THEMES[0][1], yesterday)
        self.assertNotIn(THEMES[0][0], market_snapshot(quotes, self.now)["summary"])

    def test_after_close_restamps_are_accepted_but_not_other_days(self):
        quotes = snapshot_quotes(datetime(2026, 12, 9, 16, 0, 1, tzinfo=EASTERN))
        quotes = restamp(quotes, "^GSPC", datetime(2026, 12, 9, 16, 20, 1, tzinfo=EASTERN))
        quotes = restamp(quotes, "^IXIC", datetime(2026, 12, 9, 16, 52, 17, tzinfo=EASTERN))
        now = datetime(2026, 12, 9, 16, 52, 30, tzinfo=EASTERN)
        self.assertEqual(market_snapshot(quotes, now)["session"], "reported_close")
        with self.assertRaises(ValueError):
            market_snapshot(restamp(quotes, "^RUT", datetime(2026, 12, 8, 16, 30, tzinfo=EASTERN)), now)

    def test_stuck_index_on_a_full_day_is_not_taken_for_a_half_day_close(self):
        quotes = snapshot_quotes(datetime(2026, 12, 4, 16, 0, 1, tzinfo=EASTERN))
        quotes = restamp(quotes, "^GSPC", datetime(2026, 12, 4, 13, 30, tzinfo=EASTERN))
        with self.assertRaises(ValueError):
            market_snapshot(quotes, datetime(2026, 12, 5, 10, 0, tzinfo=EASTERN))
        half = snapshot_quotes(datetime(2026, 11, 27, 13, 0, 1, tzinfo=EASTERN))
        half = restamp(half, "^GSPC", datetime(2026, 11, 27, 13, 20, tzinfo=EASTERN))
        row = market_snapshot(half, datetime(2026, 11, 28, 10, 0, tzinfo=EASTERN))
        self.assertIn("2026-11-27 regular-session close", row["summary"])

    def test_one_bad_timestamp_drops_only_that_quote(self):
        quotes = snapshot_quotes(self.observed)
        quotes["AAPL"] = {**quotes["AAPL"], "time": 10 ** 20}
        row = market_snapshot(quotes, self.now)
        self.assertNotIn("Apple", [mover["name"] for mover in row["analysis"]["movers"]])

    def test_missing_or_stale_benchmark_is_rejected(self):
        quotes = snapshot_quotes(self.observed)
        del quotes["^GSPC"]
        with self.assertRaises(ValueError):
            market_snapshot(quotes, self.now)
        with self.assertRaises(ValueError):
            market_snapshot(snapshot_quotes(datetime(2026, 12, 2, 16, 0, tzinfo=EASTERN)), self.now)

    def test_custom_markets_use_your_own_benchmark_and_groups(self):
        markets = load_config(json.dumps({"user_agent": "test app", "markets": {
            "indexes": [["Nasdaq Composite", "^IXIC"]], "themes": [], "signals": [],
            "groups": {"Chip stocks": ["SOXX", [["Nvidia", "NVDA"]]]}}}).encode())["markets"]
        row = market_snapshot(snapshot_quotes(self.observed), self.now, markets)
        self.assertEqual(row["analysis"]["benchmark"]["name"], "Nasdaq Composite")
        self.assertEqual([mover["name"] for mover in row["analysis"]["movers"]], ["Nvidia"])


class FetchAndCollectTests(unittest.TestCase):
    def test_fetch_failures_never_escape_and_stay_within_the_time_budget(self):
        def fetch(symbol):
            if symbol == "^GSPC":
                raise http.client.IncompleteRead(b"")
            if symbol == "^IXIC":
                raise OverflowError("timestamp")
            if symbol == "^DJI":
                clock.sleep(30)
            if symbol == "^RUT":
                raise RecursionError("nested reply")
            return {"price": 1.0, "previous": 1.0, "time": 0}

        started = clock.monotonic()
        quotes = live_context.fetch_snapshot_quotes(DEFAULT_MARKETS, fetch)
        self.assertLess(clock.monotonic() - started, live_context.YAHOO_BUDGET + 2)
        self.assertNotIn("^GSPC", quotes)
        self.assertIn("XLK", quotes)

    def test_yahoo_failure_falls_back_to_fred_and_records_why(self):
        config = load_config(b'{"user_agent": "test app"}')
        now = datetime(2026, 12, 9, 7, 0, tzinfo=PACIFIC)
        fred = {"session": "reported_close", "source": "FRED", "as_of": "x", "summary": "y"}

        def broken(_symbol):
            raise OSError("offline")

        result = collect(config, now.date(), now, fetch_quote=broken, fetch_close=lambda _day: fred)
        self.assertEqual(result["markets"], fred)
        self.assertNotIn("weather", result)
        self.assertTrue(result["notes"][0].startswith("Yahoo snapshot: ValueError"))

    def test_output_fits_the_engine_read_limit(self):
        observed = datetime(2026, 12, 9, 10, 3, tzinfo=EASTERN)
        row = market_snapshot(snapshot_quotes(observed), observed)
        row["analysis"]["movers"] *= 8
        result = live_context.fit({"date": "2026-12-09", "markets": row})
        self.assertLessEqual(len(json.dumps(result).encode()), live_context.OUTPUT_LIMIT)

    def test_a_failed_later_run_keeps_the_parts_fetched_earlier_today(self):
        with tempfile.TemporaryDirectory() as scratch:
            path = Path(scratch) / "today.json"
            path.write_text(json.dumps({"date": "2026-12-09", "weather": {"summary": "w"}, "markets": {"summary": "m"}}))
            kept = live_context.keep_earlier({"date": "2026-12-09", "markets": {"summary": "new"}, "notes": ["x"]}, path)
            self.assertEqual((kept["weather"], kept["markets"]), ({"summary": "w"}, {"summary": "new"}))
            self.assertIn("kept the earlier weather", kept["notes"])
            self.assertNotIn("weather", live_context.keep_earlier({"date": "2026-12-10"}, path))

    def test_command_line_mistakes_exit_with_a_message_not_a_traceback(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            good = root / "good.json"
            good.write_text('{"user_agent": "x", "markets": false}')
            bad = root / "bad.json"
            bad.write_text('{"user_agent": "x", "weather": "Seattle"}')
            script = Path(live_context.__file__)
            for argv, code in (([bad, root / "o.json"], 2), ([good, root / "o.json", "--date", "2026-13-40"], 2),
                               ([good, root / "missing" / "o.json"], 1), ([good, root / "o.json"], 0)):
                run = subprocess.run([sys.executable, script, *map(str, argv)], capture_output=True, text=True)
                self.assertEqual(run.returncode, code, run.stderr)
                self.assertNotIn("Traceback", run.stderr)

    def test_config_rejects_typos_and_missing_contact(self):
        for raw in (b'{}', b'{"user_agent": "x", "wether": {}}', b'{"user_agent": "x", "weather": {"place": "A"}}',
                    b'{"user_agent": "x", "markets": {"signals": [["Oil", "CL=F", "barrels"]]}}'):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                load_config(raw)
        self.assertFalse(load_config(b'{"user_agent": "x", "markets": false}')["markets"])


if __name__ == "__main__":
    unittest.main()
