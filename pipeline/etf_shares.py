# -*- coding: utf-8 -*-
"""更新沪深 ETF 期权标的 ETF 总份额（单位：亿份）。

来源：上交所 ETF 总份额日表、深交所基金规模历史查询。
只回补当年缺失日期，并在常规运行中重查近两周；任何来源失败都保留旧点并
把快照标为 stale。此处的“基金规模”字段经深交所 metadata 明确标注为万份，
不是资产规模（AUM）。
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import math
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))
from pipeline.net import fetch_json  # noqa: E402


SSE_URL = "https://query.sse.com.cn/commonQuery.do"
SSE_REFERER = "https://www.sse.com.cn/market/funddata/volumn/etfvolumn/"
SZSE_URL = "https://www.szse.cn/api/report/ShowReport/data"
SZSE_REFERER = "https://www.szse.cn/market/fund/volume/etf/index.html"
SOURCE_UNIT = "万份"
DISPLAY_UNIT = "亿份"
SH_CODES = {
    "510050": "上证50ETF", "510300": "沪深300ETF", "510500": "中证500ETF",
    "588000": "科创50ETF", "588080": "科创板50ETF",
}
SZ_CODES = {
    "159919": "嘉实沪深300ETF", "159915": "创业板ETF", "159922": "中证500ETF",
    "159901": "深证100ETF",
}
ETF_META = {
    **{c: {"code": c, "name": n, "exchange": "SSE"} for c, n in SH_CODES.items()},
    **{c: {"code": c, "name": n, "exchange": "SZSE"} for c, n in SZ_CODES.items()},
}


def to_billion_shares(value: object, source_unit: str = SOURCE_UNIT) -> float:
    """交易所单位为万份，换算到亿份。"""
    if source_unit != "万份":
        raise ValueError("未验证的份额单位：" + str(source_unit))
    return round(_numeric_shares(value) / 10000, 8)


def new_snapshot(year: int) -> dict:
    return {
        "schema_version": 1,
        "year": year,
        "display_unit": DISPLAY_UNIT,
        "source_unit": SOURCE_UNIT,
        "calendar_source": "上交所全市场ETF总份额日表；深交所已核验行和股票市场快照仅补充有效交易日，不取目标ETF交集",
        "as_of": None,
        "calendar": [],
        "coverage": {"SSE_checked_dates": [], "SSE_missing_codes": {},
                      "SZSE_ranges": {}, "missing_dates": {}},
        "items": [dict(ETF_META[c], records=[]) for c in ETF_META],
        "updated_at": None,
        "last_success_at": None,
        "stale": False,
        "errors": [],
    }


def load_snapshot(path: Path, year: int) -> dict:
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if data.get("schema_version") == 1 and data.get("year") == year:
                # Keep previous historical records/coverage if this pipeline is updated.
                return data
        except (OSError, ValueError, TypeError):
            pass
    return new_snapshot(year)


def _as_date(raw: object) -> str:
    return str(raw or "").strip()[:10]


def _numeric_shares(value: object) -> float:
    try:
        parsed = float(str(value).replace(",", ""))
    except (TypeError, ValueError) as exc:
        raise ValueError("份额不是有效数字") from exc
    if not math.isfinite(parsed) or parsed < 0:
        raise ValueError("份额必须是有限的非负数字")
    return parsed


def parse_sse_date(payload: dict, target_day: str) -> tuple[list[dict], bool]:
    """Returns selected ETF rows and whether this was a valid, non-empty trade day."""
    rows = payload.get("result")
    if rows is None:
        # Some deployments of the endpoint expose the rows inside pageHelp.data.
        rows = (payload.get("pageHelp") or {}).get("data")
    if not isinstance(rows, list):
        raise ValueError("上交所响应缺少 result 列表")
    page = payload.get("pageHelp") or {}
    total = page.get("total", payload.get("total"))
    if total is None and not rows:
        raise ValueError("上交所空响应缺少总行数，无法确认是否完整")
    if total is not None and len(rows) != int(total):
        raise ValueError(f"上交所分页未完整：收到 {len(rows)} / {total} 行")
    selected = []
    selected_codes = set()
    for row in rows:
        day = _as_date(row.get("STAT_DATE") or row.get("stat_date"))
        if day != target_day:
            raise ValueError(f"上交所日期不匹配：请求 {target_day}，响应 {day}")
        code = str(row.get("SEC_CODE") or row.get("sec_code") or "").strip().zfill(6)
        if code not in SH_CODES:
            continue
        if code in selected_codes:
            raise ValueError(f"上交所日表重复出现ETF {code}")
        selected_codes.add(code)
        raw = row.get("TOT_VOL") if "TOT_VOL" in row else row.get("tot_vol")
        if raw in (None, ""):
            raise ValueError(f"{code} 缺少总份额字段")
        numeric = _numeric_shares(raw)
        selected.append({"code": code, "date": day, "raw_shares": numeric,
                         "source_unit": SOURCE_UNIT,
                         "shares_billion": to_billion_shares(numeric)})
    return selected, bool(rows)


def sse_date_query(target_day: str) -> dict:
    return fetch_json(
        SSE_URL,
        params={"sqlId": "COMMON_SSE_ZQPZ_ETFZL_XXPL_ETFGM_SEARCH_L",
                "STAT_DATE": target_day, "isPagination": "true",
                "pageHelp.pageSize": "10000", "pageHelp.pageNo": "1",
                "pageHelp.beginPage": "1", "pageHelp.cacheSize": "1"},
        referer=SSE_REFERER, timeout=30, retries=2, delay=0.5)


def _replace_record(item: dict, record: dict) -> None:
    by_day = {r.get("date"): r for r in item.get("records", []) if r.get("date")}
    by_day[record["date"]] = record
    item["records"] = [by_day[d] for d in sorted(by_day)]


def update_sse(snapshot: dict, year: int, cutoff: date, errors: list[str],
               query=sse_date_query, today: date | None = None,
               checkpoint=None) -> int:
    checked = set(snapshot["coverage"].get("SSE_checked_dates", []))
    missing_codes = snapshot["coverage"].setdefault("SSE_missing_codes", {})
    recent_floor = (today or cutoff) - timedelta(days=14)
    known_calendar = set(snapshot.get("calendar", []))
    dates = []
    day = date(year, 1, 1)
    while day <= cutoff:
        iso = day.isoformat()
        if day.weekday() < 5 and (iso not in checked or day >= recent_floor or iso in missing_codes):
            dates.append(iso)
        day += timedelta(days=1)
    # A cutoff may trigger the first backfill; first publish usable recent points,
    # then work backwards through the year so an interruption is resumable.
    recent_floor_iso = recent_floor.isoformat()
    dates.sort(key=lambda iso: (iso < recent_floor_iso, iso))
    # The endpoint is per-date. A small bounded pool avoids a very long first-year
    # bootstrap while keeping request concurrency modest.
    updated = 0
    completed = 0
    with_count = 0
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = {pool.submit(query, iso): iso for iso in dates}
        for future in as_completed(futures):
            iso = futures[future]
            try:
                payload = future.result()
                rows, is_trade = parse_sse_date(payload, iso)
                # Empty is a genuine closed day only when there was no earlier
                # full-market observation for this date; known trade days must remain.
                if not is_trade and iso in known_calendar:
                    raise ValueError("已知交易日的全市场日表返回空，保留原日历并重试")
                checked.add(iso)
                if is_trade:
                    known_calendar.add(iso)
                    found = {r["code"] for r in rows}
                    absent = sorted(set(SH_CODES) - found)
                    if absent:
                        missing_codes[iso] = absent
                        errors.append(f"SSE {iso}: 全市场日表完整，但目标ETF缺少 {','.join(absent)}；稍后重试")
                    else:
                        missing_codes.pop(iso, None)
                for rec in rows:
                    item = next(x for x in snapshot["items"] if x["code"] == rec["code"])
                    _replace_record(item, rec)
                    updated += 1
                with_count += bool(is_trade)
            except Exception as exc:  # keep old points and retry on a future run
                errors.append(f"SSE {iso}: {exc}")
            completed += 1
            snapshot["coverage"]["SSE_checked_dates"] = sorted(checked)
            snapshot["coverage"]["SSE_missing_codes"] = missing_codes
            snapshot["calendar"] = sorted(known_calendar)
            if checkpoint and (completed % 20 == 0 or completed == len(dates)):
                checkpoint()
            if completed % 20 == 0 or completed == len(dates):
                print(f"[etf-shares] SSE 完成 {completed}/{len(dates)} 日请求，已更新 {updated} 条记录，交易日 {with_count} 天，错误 {len(errors)} 条", flush=True)
    snapshot["coverage"]["SSE_checked_dates"] = sorted(checked)
    snapshot["calendar"] = sorted(known_calendar)
    return updated


def szse_query(code: str, start: str, end: str, page: int) -> list:
    response = fetch_json(
        SZSE_URL,
        params={"SHOWTYPE": "JSON", "CATALOGID": "scsj_fund_jjgm", "jjlb": "ETF",
                "txtStart": start, "txtEnd": end, "txtDm": code, "PAGENO": str(page)},
        referer=SZSE_REFERER, timeout=30, retries=2, delay=0.5)
    if not isinstance(response, list) or not response:
        # An empty response for a requested range is not assumed to be verified coverage.
        raise ValueError("深交所响应为空；保留旧数据并稍后重试")
    return response


def parse_sz_page(response: list, code: str) -> tuple[list[dict], int, int]:
    body = response[0]
    meta = body.get("metadata") or {}
    cols = meta.get("cols") or {}
    if "万份" not in str(cols.get("current_size", "")):
        raise ValueError("深交所 metadata 未确认 current_size 单位为万份")
    rows = body.get("data")
    if not isinstance(rows, list):
        raise ValueError("深交所响应缺少 data 列表")
    page_count = int(meta.get("pagecount") or 1)
    record_count = int(meta.get("recordcount") or 0)
    parsed = []
    for row in rows:
        returned_code = str(row.get("fund_code") or "").strip().zfill(6)
        if returned_code != code:
            raise ValueError(f"深交所代码过滤未生效：请求 {code}，收到 {returned_code}")
        day = _as_date(row.get("size_date"))
        raw = row.get("current_size")
        if len(day) != 10 or raw in (None, ""):
            raise ValueError(f"{code} 响应记录缺日期或份额")
        date.fromisoformat(day)
        numeric = _numeric_shares(raw)
        parsed.append({"code": code, "date": day,
                       "raw_shares": numeric,
                       "source_unit": SOURCE_UNIT,
                       "shares_billion": to_billion_shares(numeric)})
    return parsed, page_count, record_count


def _sz_windows(year: int, cutoff: date) -> list[tuple[str, str]]:
    start = date(year, 1, 1)
    mid = date(year, 7, 1)
    windows = []
    for left, right in ((start, min(date(year, 6, 30), cutoff)),
                        (mid, cutoff)):
        if left <= right:
            windows.append((left.isoformat(), right.isoformat()))
    return windows


def _uncovered_ranges(start: str, end: str, ranges: list[dict]) -> list[tuple[str, str]]:
    """Return calendar gaps in a requested interval, coalescing stored coverage."""
    left, right = date.fromisoformat(start), date.fromisoformat(end)
    spans = sorted((max(left, date.fromisoformat(r["start"])),
                    min(right, date.fromisoformat(r["end"])))
                   for r in ranges if r.get("start") and r.get("end")
                   and r["end"] >= start and r["start"] <= end)
    merged: list[list[date]] = []
    for a, b in spans:
        if a > b:
            continue
        if merged and a <= merged[-1][1] + timedelta(days=1):
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    missing = []
    cursor = left
    for a, b in merged:
        if cursor < a:
            missing.append((cursor.isoformat(), (a - timedelta(days=1)).isoformat()))
        cursor = max(cursor, b + timedelta(days=1))
    if cursor <= right:
        missing.append((cursor.isoformat(), right.isoformat()))
    return missing


def _merge_ranges(ranges: list[dict]) -> list[dict]:
    ordered = sorted((date.fromisoformat(r["start"]), date.fromisoformat(r["end"]))
                     for r in ranges)
    merged: list[list[date]] = []
    for left, right in ordered:
        if merged and left <= merged[-1][1] + timedelta(days=1):
            merged[-1][1] = max(merged[-1][1], right)
        else:
            merged.append([left, right])
    return [{"start": left.isoformat(), "end": right.isoformat()} for left, right in merged]


def update_szse(snapshot: dict, year: int, cutoff: date, errors: list[str],
                query=szse_query, today: date | None = None,
                checkpoint=None) -> int:
    """Backfill YTD in <=6-month windows, then refresh a rolling 14-day window."""
    updated = 0
    windows = _sz_windows(year, cutoff)
    retry_floor = max(date(year, 1, 1), (today or cutoff) - timedelta(days=14))
    for code in SZ_CODES:
        covered = snapshot["coverage"].setdefault("SZSE_ranges", {}).setdefault(code, [])
        item = next(x for x in snapshot["items"] if x["code"] == code)
        planned_ranges = []
        for left, right in windows:
            window_ranges = _uncovered_ranges(left, right, covered)
            # Re-read recent dates on each run because SZSE confirms T-day figures
            # on T+1. Keep each rolling slice within its official <=6-month window.
            recent_left = max(date.fromisoformat(left), retry_floor)
            recent_right = min(date.fromisoformat(right), cutoff)
            if recent_left <= recent_right:
                window_ranges.append((recent_left.isoformat(), recent_right.isoformat()))
            base_ranges = list(window_ranges)
            # For gaps inside already covered history, retry one bounded interval
            # per <=6-month window, not one request per date.
            missing = [d for d in snapshot["coverage"].get("missing_dates", {}).get(code, [])
                       if left <= d <= right and d <= cutoff.isoformat()
                       and not any(start <= d <= end for start, end in base_ranges)]
            if missing:
                window_ranges.append((min(missing), max(missing)))
            planned_ranges.extend((r["start"], r["end"]) for r in _merge_ranges(
                [{"start": start, "end": end} for start, end in window_ranges]))
        # Run the window containing recent dates first so new snapshots expose
        # current shares before the older historical catch-up completes.
        planned_ranges.sort(key=lambda pair: pair[1] < retry_floor.isoformat())
        while planned_ranges:
            start, end = planned_ranges.pop(0)
            if start > end:
                continue
            try:
                response = query(code, start, end, 1)
                parsed, pages, records = parse_sz_page(response, code)
                # 深交所有时对跨度过长的有效请求返回 200 和空表。
                # 拆成至多 28 天的查询，避免把缺数区间记作已完成。
                if not records and not parsed:
                    left, right = date.fromisoformat(start), date.fromisoformat(end)
                    if (right - left).days >= 28:
                        while left <= right:
                            last = min(left + timedelta(days=27), right)
                            planned_ranges.append((left.isoformat(), last.isoformat()))
                            left = last + timedelta(days=1)
                        continue
                    if any(start <= d <= end for d in snapshot.get("calendar", [])):
                        raise ValueError("已确认有交易日，但深交所未返回份额记录")
                # A half-year range for one ETF should be about 120 rows. This guard
                # prevents an ignored txtDm filter from triggering a full-market crawl.
                if records > 160 or pages > 12:
                    raise ValueError(f"深交所代码过滤疑似失效：单只ETF区间返回 {records} 行 / {pages} 页")
                gathered = list(parsed)
                for pageno in range(2, pages + 1):
                    page_response = query(code, start, end, pageno)
                    page_rows, pages_seen, count_seen = parse_sz_page(page_response, code)
                    if pages_seen != pages or count_seen != records:
                        raise ValueError("深交所分页元数据变化，拒绝标记覆盖完整")
                    gathered.extend(page_rows)
                    time.sleep(0.25)
                if len(gathered) != records:
                    raise ValueError(f"深交所分页不完整：收到 {len(gathered)} / {records} 行")
                gathered_dates = [r["date"] for r in gathered]
                if len(set(gathered_dates)) != len(gathered_dates):
                    raise ValueError("深交所分页重复出现同一ETF交易日记录")
                if any(not start <= d <= end for d in gathered_dates):
                    raise ValueError("深交所响应日期超出请求区间，拒绝标记覆盖完整")
                for rec in gathered:
                    _replace_record(item, rec)
                    updated += 1
                covered.append({"start": start, "end": end})
                snapshot["coverage"]["SZSE_ranges"][code] = _merge_ranges(covered)
                if checkpoint:
                    checkpoint()
                time.sleep(0.25)
            except Exception as exc:
                errors.append(f"SZSE {code} {start}..{end}: {exc}")
    return updated


def atomic_write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def update(root: Path, cutoff: date, now: datetime | None = None,
           sse_query=sse_date_query, sz_query=szse_query) -> tuple[Path, dict]:
    year = cutoff.year
    path = root / "meta" / f"etf_shares_{year}.json"
    data = load_snapshot(path, year)
    stamp = (now or datetime.now(timezone.utc)).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    # Persist a valid stale marker before network calls. If CI kills the step on its
    # timeout, the previous data remains visible and is explicitly marked stale.
    data["as_of"] = cutoff.isoformat()
    data["updated_at"] = stamp
    data["stale"] = True
    data["errors"] = ["本次ETF份额更新尚未完成；页面保留最近一次已保存数据"]
    atomic_write(path, data)
    errors: list[str] = []
    update_sse(data, year, cutoff, errors, query=sse_query, today=cutoff,
               checkpoint=lambda: atomic_write(path, data))
    update_szse(data, year, cutoff, errors, query=sz_query, today=cutoff,
                checkpoint=lambda: atomic_write(path, data))
    calendar = set(data.get("calendar", []))
    # Source-specific returned rows are also valid trading-date observations. They
    # help keep the shared calendar intact if one exchange endpoint is briefly late.
    calendar.update(r["date"] for item in data.get("items", [])
                    for r in item.get("records", []) if r.get("date"))
    # The main market snapshot independently confirms the most recent trading date
    # when an exchange's share endpoint temporarily fails on that date.
    try:
        market = json.loads((root / "snapshot.json").read_text(encoding="utf-8"))
        market_day = date.fromisoformat(str(market.get("date", ""))[:10])
        if date(year, 1, 1) <= market_day <= cutoff and market_day.weekday() < 5:
            calendar.add(market_day.isoformat())
    except (OSError, ValueError, TypeError):
        pass
    data["calendar"] = sorted(d for d in calendar if f"{year}-" == d[:5])
    # A successful endpoint response is not complete if an ETF lacks a row for a
    # verified market trading date. Keep exact gaps and retry those dates on future
    # daily runs; the UI will leave the cells blank and show stale status.
    missing_dates = {}
    for item in data.get("items", []):
        recorded = {r.get("date") for r in item.get("records", [])}
        gaps = [d for d in data["calendar"] if d not in recorded]
        if gaps:
            missing_dates[item["code"]] = gaps
            errors.append(f"{item['code']} 缺少份额记录：{len(gaps)} / {len(data['calendar'])} 个交易日")
            if item["code"] in SH_CODES:
                missing_codes = data["coverage"].setdefault("SSE_missing_codes", {})
                for d in gaps:
                    missing_codes[d] = sorted(set(missing_codes.get(d, [])) | {item["code"]})
    data["coverage"]["missing_dates"] = missing_dates
    after = sum(len(x.get("records", [])) for x in data.get("items", []))
    if not data["calendar"] and cutoff >= date(year, 1, 15):
        errors.append("未取得已验证的本年交易日历；请检查交易所数据源")
    stamp = (now or datetime.now(timezone.utc)).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    data["as_of"] = cutoff.isoformat()
    data["updated_at"] = stamp
    data["stale"] = bool(errors)
    data["errors"] = errors
    if not errors:
        data["last_success_at"] = stamp
    atomic_write(path, data)
    return path, data


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-root", type=Path, default=Path(__file__).resolve().parents[1] / "data")
    parser.add_argument("--as-of", help="仅用于回放/测试；格式 YYYY-MM-DD。日常自动使用北京时间昨天。")
    args = parser.parse_args(argv)
    cutoff = date.fromisoformat(args.as_of) if args.as_of else (
        datetime.now(ZoneInfo("Asia/Shanghai")).date() - timedelta(days=1))
    path, result = update(args.data_root, cutoff)
    print(json.dumps({"path": str(path), "year": result["year"], "as_of": result["as_of"],
                      "calendar_latest": result["calendar"][-1] if result["calendar"] else None,
                      "items_with_data": sum(bool(x["records"]) for x in result["items"]),
                      "stale": result["stale"], "errors": result["errors"]}, ensure_ascii=False))
    return 1 if result["stale"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
