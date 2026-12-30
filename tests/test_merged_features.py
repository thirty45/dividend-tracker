"""Offline regression tests for the five local features."""
import datetime as dt
import json
import math
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from pipeline import etf_shares, indices
from pipeline.build_watchlist import below_ttm_yield_floor
from pipeline.kline import weekly_yin_fields
from pipeline.price_deviation import screen_close_deviation, in_deviation_band
from pipeline.price_deviation_fundamentals import (
    supplement_profits, quarterly_loss_in_five_years, consecutive_profitable_years,
)
from pipeline.weekly_yin import rebuild_market


def bar(day, o=10, c=9):
    return {"d": day, "o": o, "c": c, "h": max(o, c), "l": min(o, c), "v": 10}


class WeeklyTests(unittest.TestCase):
    def setUp(self):
        self.weeks = [bar((dt.date(2025, 12, 8) + dt.timedelta(weeks=i)).isoformat())
                      for i in range(5)]

    def test_new_year_and_incomplete_week(self):
        result = weekly_yin_fields(self.weeks, "2026-01-07")
        self.assertTrue(result["yin5w"])
        self.assertEqual(result["yin_weeks"], 5)
        self.assertEqual(result["pct_5w"], -10)

    def test_week_uses_first_open_and_last_close(self):
        result = weekly_yin_fields(self.weeks + [bar("2026-01-06", 11, 10)])
        self.assertTrue(result["yin5w_ready"])
        self.assertFalse(result["yin5w"])
        self.assertEqual(result["yin_weeks"], 0)

    def test_reject_stale_future_short_and_invalid_series(self):
        for bars, day in [(self.weeks, "2026-01-12"), (self.weeks, "2026-01-04"),
                          (self.weeks[:4], None), ([{}], None), ([], None)]:
            with self.subTest(day=day):
                self.assertFalse(weekly_yin_fields(bars, day)["yin5w_ready"])

    def test_rebuild_does_not_use_future_bars_or_modify_base_fields(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            (p / "kline").mkdir()
            (p / "snapshot.json").write_text(json.dumps({
                "date": "2026-01-05", "items": [{"code": "000001", "dy": 3.5}]}))
            (p / "kline/000001.json").write_text(json.dumps({
                "bars": self.weeks + [bar("2026-01-06", 10, 15)]}))
            self.assertEqual(rebuild_market(p), (1, 1))
            row = json.loads((p / "snapshot.json").read_bytes())["items"][0]
            self.assertEqual(row["dy"], 3.5)
            self.assertEqual(row["yin5w_asof"], "2026-01-05")


class RankingTests(unittest.TestCase):
    def test_ttm_unrounded_threshold(self):
        self.assertTrue(below_ttm_yield_floor(0.99996, 1))
        self.assertTrue(below_ttm_yield_floor(0, 1))
        for value in (None, 1, 1.01, 1 - 1e-15):
            self.assertFalse(below_ttm_yield_floor(value, 1))

    def test_deviation_population_and_closed_bands(self):
        bars = [{"d": (dt.date(2022, 1, 1) + dt.timedelta(days=i)).isoformat(),
                 "c": 1000-i} for i in range(1000)]
        day = bars[-1]["d"]
        record = screen_close_deviation(bars, day)
        self.assertEqual(record["samples"], 1000)
        self.assertAlmostEqual(record["zscore"], (1-500.5) / math.sqrt((1000**2 - 1)/12))
        for left, right in [(-2.5, -1.7), (-1, -0.7)]:
            self.assertTrue(in_deviation_band(left, left, right))
            self.assertTrue(in_deviation_band(right, left, right))
            self.assertFalse(in_deviation_band(right + 1e-8, left, right))
        self.assertEqual(screen_close_deviation(bars[:-1], day)["status"], "insufficient")
        self.assertEqual(screen_close_deviation(bars, "2026-12-30")["status"], "stale")
        self.assertEqual(screen_close_deviation([dict(b, c=1) for b in bars], day)["status"], "zero_std")
        bars[-1]["c"] = float("nan")
        self.assertEqual(screen_close_deviation(bars, day)["status"], "invalid")

    def test_fallback_filters_unpublished_and_derives_quarterly_profit(self):
        def row(end, notice, value):
            return {"SECURITY_CODE": "000001", "REPORTDATE": end, "NOTICE_DATE": notice,
                    "PARENT_NETPROFIT": value * 1e8}
        records = [row("2025-12-31", "2026-04-01", 5), row("2026-03-31", "2026-04-29", 3),
                   row("2026-06-30", "2026-08-22", 2), row("2026-09-30", "2026-10-31", -2)]
        response = {"success": True, "result": {"count": len(records), "data": records}}
        with tempfile.TemporaryDirectory() as tmp, patch(
                "pipeline.sources_market.fetch_json", return_value=response) as endpoint:
            companies = {"000001": {}}
            supplement_profits(tmp, companies, "2026-10-01", refresh=True)
            company = companies["000001"]
            self.assertEqual(len(company["finance"]["periods"]), 3)
            self.assertEqual(consecutive_profitable_years(company, "2026-10-01"), (1, True))
            self.assertEqual(quarterly_loss_in_five_years(company, "2026-10-01"), (True, "2026-06-30"))
            supplement_profits(tmp, {"000001": {}}, "2026-10-01", refresh=True)
            endpoint.assert_called_once()


class IndexAndETFTests(unittest.TestCase):
    def test_cn_timestamp_variants(self):
        instant = "2026-12-28T16:00:00.000+00:00"
        stamp = int(dt.datetime.fromisoformat(instant).timestamp() * 1000)
        for value in (instant, stamp, str(stamp), "2026-12-29"):
            self.assertEqual(indices.cn_trade_day(value), "2026-12-29")
        with self.assertRaises(indices.DataError):
            indices.cn_trade_day("2026-12-29T00:00:00")

    def test_valuation_keeps_history_and_missing_metrics(self):
        old = [{"date": "2026-12-29", "pe": 10, "pb": 2, "dy": None}]
        latest = [{"date": "2026-12-29", "pe": 20, "pb": None, "dy": None}]
        row = indices.merge_series(old, latest, valuations=True)[0]
        self.assertEqual((row["pb"], row["roe"], row["dy"]), (2, 10, None))
        with self.assertRaises(indices.DataError):
            indices.merge_series(old, [dict(latest[0], date="2026-12-28")], valuations=True)

    def test_long_empty_szse_range_retries_short_windows(self):
        snapshot = etf_shares.new_snapshot(2026)
        calls = []
        def query(code, start, end, page):
            calls.append((start, end))
            rows = [] if start == "2026-01-01" and end == "2026-02-10" else [
                {"fund_code": code, "size_date": end, "current_size": "10000"}]
            return [{"metadata": {"cols": {"current_size": "万份"}, "recordcount": len(rows),
                                   "pagecount": 1}, "data": rows}]
        errors = []
        with patch.dict(etf_shares.SZ_CODES, {"159915": "创业板ETF"}, clear=True), \
             patch("pipeline.etf_shares.time.sleep"):
            count = etf_shares.update_szse(snapshot, 2026, dt.date(2026, 2, 10), errors, query)
        self.assertEqual(errors, [])
        self.assertEqual(count, 2)
        self.assertEqual(calls[1:], [("2026-01-01", "2026-01-28"), ("2026-01-29", "2026-02-10")])
