"""ETF total-share ingestion tests; all writes are restricted to temp dirs."""
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))

from pipeline import etf_shares as etf


def sse_payload(day, rows):
    return {"result": [dict({"STAT_DATE": day}, **row) for row in rows],
            "pageHelp": {"total": len(rows)}}


def sz_page(code, rows, pages=1, total=None, page=1, unit="基金规模<br>(万份)"):
    return [{"metadata": {"cols": {"current_size": unit}, "pagecount": pages,
                          "recordcount": total if total is not None else len(rows),
                          "pageno": page}, "data": rows}]


class UnitAndParsingTests(unittest.TestCase):
    def test_hundred_million_unit_conversion(self):
        self.assertEqual(etf.to_billion_shares("731,586.68"), 73.158668)
        with self.assertRaises(ValueError):
            etf.to_billion_shares("100", "亿元")

    def test_sse_uses_full_market_dates_not_etf_intersection(self):
        snap = etf.new_snapshot(2026)
        calls = []

        def query(day):
            calls.append(day)
            if day == "2026-01-05":
                # A valid market trading date even though the requested ETF is absent.
                return sse_payload(day, [{"SEC_CODE": "510010", "TOT_VOL": "50"}])
            if day == "2026-01-07":
                return sse_payload(day, [{"SEC_CODE": "510050", "TOT_VOL": "10000"}])
            # Valid response, but no full-market ETF rows (holiday/non-trading day).
            return sse_payload(day, [])

        etf.update_sse(snap, 2026, date(2026, 1, 7), [], query=query, today=date(2026, 1, 7))
        self.assertIn("2026-01-05", snap["calendar"])
        self.assertIn("2026-01-07", snap["calendar"])
        self.assertNotIn("2026-01-06", snap["calendar"])
        sh50 = next(x for x in snap["items"] if x["code"] == "510050")
        self.assertEqual([r["date"] for r in sh50["records"]], ["2026-01-07"])
        self.assertEqual(sh50["records"][0]["shares_billion"], 1.0)
        self.assertTrue(calls)

    def test_sse_rejects_incomplete_page_before_marking_checked(self):
        with self.assertRaisesRegex(ValueError, "分页未完整"):
            etf.parse_sse_date({"result": [{"STAT_DATE": "2026-01-05"}],
                                "pageHelp": {"total": 2}}, "2026-01-05")
        with self.assertRaisesRegex(ValueError, "分页未完整"):
            etf.parse_sse_date({"result": [], "pageHelp": {"total": 1}}, "2026-01-05")

    def test_nonfinite_and_negative_share_values_are_rejected(self):
        for bad in ("NaN", "Infinity", "-1"):
            with self.subTest(value=bad), self.assertRaisesRegex(ValueError, "有限的非负"):
                etf.to_billion_shares(bad)

    def test_sz_requires_official_unit_and_exact_code_filter(self):
        with self.assertRaisesRegex(ValueError, "单位"):
            etf.parse_sz_page(sz_page("159915", [{"fund_code": "159915",
                "size_date": "2026-10-14", "current_size": "100"}], unit="基金规模"), "159915")
        with self.assertRaisesRegex(ValueError, "过滤未生效"):
            etf.parse_sz_page(sz_page("159915", [{"fund_code": "159919",
                "size_date": "2026-10-14", "current_size": "100"}]), "159915")
        rows, _, _ = etf.parse_sz_page(sz_page("159915", [{"fund_code": "159915 ",
            "size_date": "2026-10-14", "current_size": "100"}]), "159915")
        self.assertEqual(rows[0]["code"], "159915")

    def test_sz_pagination_updates_only_real_rows(self):
        snap = etf.new_snapshot(2026)
        calls = []

        def query(code, start, end, page):
            calls.append((code, start, end, page))
            dates = ["2026-01-05", "2026-01-06"]
            return sz_page(code, [{"fund_code": code, "size_date": dates[page - 1],
                                  "current_size": "10000"}], pages=2, total=2, page=page)

        errors = []
        etf.update_szse(snap, 2026, date(2026, 1, 6), errors, query=query,
                        today=date(2026, 1, 6))
        self.assertEqual(errors, [])
        self.assertEqual(len(calls), 8)  # 4 ETFs × two pages; rolling range coalesces with YTD range.
        item = next(x for x in snap["items"] if x["code"] == "159915")
        self.assertEqual([r["date"] for r in item["records"]], ["2026-01-05", "2026-01-06"])
        self.assertEqual(item["records"][0]["shares_billion"], 1.0)

    def test_sz_rejects_duplicate_dates_and_out_of_range_rows(self):
        for rows in (
            [{"fund_code": "159915", "size_date": "2026-01-05", "current_size": "100"},
             {"fund_code": "159915", "size_date": "2026-01-05", "current_size": "100"}],
            [{"fund_code": "159915", "size_date": "2026-02-01", "current_size": "100"}],
        ):
            snap = etf.new_snapshot(2026)
            errors = []
            def query(code, start, end, page):
                return sz_page(code, rows, pages=1, total=len(rows))
            etf.update_szse(snap, 2026, date(2026, 1, 6), errors,
                            query=query, today=date(2026, 1, 6))
            self.assertTrue(any("重复" in e or "超出请求区间" in e for e in errors))
            self.assertEqual(snap["coverage"]["SZSE_ranges"].get("159915", []), [])

    def test_sz_missing_dates_inside_backfill_are_not_retried_per_day(self):
        snap = etf.new_snapshot(2026)
        # Simulate a prior partial response that recorded many calendar gaps, then
        # a source outage during this run. The YTD request already covers all gaps.
        snap["coverage"]["missing_dates"]["159915"] = [
            date(2026, 1, 5).toordinal() + i for i in range(50)
        ]
        snap["coverage"]["missing_dates"]["159915"] = [
            date.fromordinal(d).isoformat()
            for d in snap["coverage"]["missing_dates"]["159915"]
        ]
        calls = []

        def fail(code, start, end, page):
            calls.append((code, start, end, page))
            raise RuntimeError("temporary test outage")

        errors = []
        etf.update_szse(snap, 2026, date(2026, 3, 31), errors,
                        query=fail, today=date(2026, 3, 31))
        self.assertEqual(len(calls), len(etf.SZ_CODES))
        self.assertEqual({call[0] for call in calls}, set(etf.SZ_CODES))
        self.assertEqual(len(errors), len(etf.SZ_CODES))

    def test_sz_many_covered_history_gaps_collapse_to_one_retry_range(self):
        snap = etf.new_snapshot(2026)
        snap["coverage"]["SZSE_ranges"]["159915"] = [
            {"start": "2026-01-01", "end": "2026-03-31"}
        ]
        snap["coverage"]["missing_dates"]["159915"] = [
            date.fromordinal(date(2026, 1, 5).toordinal() + i).isoformat()
            for i in range(50)
        ]
        calls = []

        def fail(code, start, end, page):
            calls.append((code, start, end, page))
            raise RuntimeError("temporary test outage")

        errors = []
        etf.update_szse(snap, 2026, date(2026, 3, 31), errors,
                        query=fail, today=date(2026, 3, 31))
        self.assertEqual(sum(call[0] == "159915" for call in calls), 2)
        self.assertLessEqual(len(calls), len(etf.SZ_CODES) + 1)

    def test_sz_backfill_requests_stay_within_six_month_api_windows(self):
        snap = etf.new_snapshot(2026)
        calls = []

        def empty(code, start, end, page):
            calls.append((code, start, end))
            return sz_page(code, [], pages=1, total=0)

        errors = []
        cutoff = date(2026, 10, 14)
        etf.update_szse(snap, 2026, cutoff, errors, query=empty, today=cutoff)
        windows = etf._sz_windows(2026, cutoff)
        self.assertTrue(calls)
        self.assertTrue(all(any(left <= start <= end <= right
                                for left, right in windows)
                            for _, start, end in calls))

    def test_missing_shanghai_symbol_is_recorded_and_retried(self):
        snap = etf.new_snapshot(2026)
        complete = [{"SEC_CODE": c, "TOT_VOL": "100"} for c in etf.SH_CODES]
        def query_first(day):
            if day == "2026-01-07":
                return sse_payload(day, [{"SEC_CODE": c, "TOT_VOL": "100"}
                    for c in list(etf.SH_CODES)[:-1]])
            return sse_payload(day, [])
        errs = []
        etf.update_sse(snap, 2026, date(2026, 1, 7), errs,
                       query=query_first, today=date(2026, 1, 7))
        self.assertIn("2026-01-07", snap["coverage"]["SSE_missing_codes"])
        self.assertTrue(any("目标ETF缺少" in e for e in errs))
        def query_retry(day):
            return sse_payload(day, [{"STAT_DATE": day, **r} for r in complete])
        retry_errors = []
        etf.update_sse(snap, 2026, date(2026, 1, 7), retry_errors,
                       query=query_retry, today=date(2026, 1, 7))
        self.assertNotIn("2026-01-07", snap["coverage"]["SSE_missing_codes"])
        self.assertFalse(any("目标ETF缺少" in e for e in retry_errors))

    def test_provider_failure_keeps_cached_point_and_marks_stale(self):
        root = Path(tempfile.mkdtemp(prefix="etf-shares-test-"))
        with __import__("contextlib").nullcontext():
            path = root / "meta" / "etf_shares_2026.json"
            snap = etf.new_snapshot(2026)
            item = next(x for x in snap["items"] if x["code"] == "510050")
            etf._replace_record(item, {"date": "2026-01-05", "raw_shares": 1,
                                      "source_unit": "万份", "shares_billion": 0.0001})
            etf.atomic_write(path, snap)

            def fail_sse(day):
                raise RuntimeError("test network failure")

            def fail_sz(code, start, end, page):
                raise RuntimeError("test network failure")

            saved, result = etf.update(root, date(2026, 1, 6),
                now=__import__("datetime").datetime(2026, 1, 6),
                sse_query=fail_sse, sz_query=fail_sz)
            stored = etf.load_snapshot(saved, 2026)
            retained = next(x for x in stored["items"] if x["code"] == "510050")
            self.assertEqual(retained["records"][0]["shares_billion"], 0.0001)
            self.assertTrue(result["stale"])
            self.assertTrue(result["errors"])

    def test_completed_snapshot_checks_every_symbol_against_shared_calendar(self):
        for missing_code in (None, "159915"):
            root = Path(tempfile.mkdtemp(prefix="etf-shares-complete-test-"))
            root.mkdir(parents=True, exist_ok=True)
            (root / "snapshot.json").write_text('{"date":"2026-01-07"}', encoding="utf-8")

            def sse(day):
                rows = [{"SEC_CODE": code, "TOT_VOL": "100"} for code in etf.SH_CODES]
                return sse_payload(day, rows if day == "2026-01-07" else [])

            def sz(code, start, end, page):
                rows = [] if code == missing_code else [{"fund_code": code,
                    "size_date": "2026-01-07", "current_size": "100"}]
                return sz_page(code, rows, pages=1, total=len(rows))

            _, data = etf.update(root, date(2026, 1, 7),
                now=__import__("datetime").datetime(2026, 1, 7),
                sse_query=sse, sz_query=sz)
            if missing_code:
                self.assertTrue(data["stale"])
                self.assertEqual(data["coverage"]["missing_dates"][missing_code], ["2026-01-07"])
            else:
                self.assertFalse(data["stale"])
                self.assertEqual(len(data["items"]), 9)

    def test_no_calendar_does_not_advance_last_success_timestamp(self):
        root = Path(tempfile.mkdtemp(prefix="etf-shares-no-calendar-test-"))

        def empty_sse(day):
            return sse_payload(day, [])

        def empty_sz(code, start, end, page):
            return sz_page(code, [], total=0)

        _, data = etf.update(root, date(2026, 1, 15),
            now=__import__("datetime").datetime(2026, 1, 15),
            sse_query=empty_sse, sz_query=empty_sz)
        self.assertTrue(data["stale"])
        self.assertIsNone(data["last_success_at"])
        self.assertTrue(any("交易日历" in error for error in data["errors"]))


if __name__ == "__main__":
    unittest.main()
