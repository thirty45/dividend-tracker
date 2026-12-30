"""为既有 1000 日偏离区间补充股息与盈利信息，不改变选股结果。"""

import argparse
import calendar
import datetime as dt
import json
import math
import os
from pathlib import Path

from pipeline.price_deviation import BANDS, in_deviation_band


OUTPUT_NAME = "price_deviation_fundamentals.json"
DIVIDENDS_NAME = "price_deviation_dividends.json"
PROFITS_NAME = "price_deviation_profits.json"


def _date(value):
    try:
        parsed = dt.date.fromisoformat(value)
        return parsed if parsed.isoformat() == value else None
    except (TypeError, ValueError):
        return None


def _number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) else None


def _previous_year(date):
    return date.replace(year=date.year - 1,
                        day=min(date.day, calendar.monthrange(date.year - 1, date.month)[1]))


def _month_keys(date, count=60):
    end = date.year * 12 + date.month - 1
    return ["%04d-%02d" % (month // 12, month % 12 + 1)
            for month in range(end - count + 1, end + 1)]


def monthly_observations(raw_bars, trade_date):
    """连续 60 个月各取最后一根不复权收盘；当月必须截至快照日。"""
    as_of = _date(trade_date)
    if not as_of or not isinstance(raw_bars, list) or not raw_bars:
        return None
    if not isinstance(raw_bars[-1], dict) or raw_bars[-1].get("d") != trade_date:
        return None
    months = _month_keys(as_of)
    selected = {}
    previous = ""
    for bar in raw_bars:
        if not isinstance(bar, dict):
            return None
        day = bar.get("d")
        if not _date(day) or day <= previous or day > trade_date:
            return None
        previous = day
        month = day[:7]
        if month < months[0]:
            continue
        close = _number(bar.get("c"))
        if close is None or close <= 0:
            return None
        selected[month] = (day, close)
    if any(month not in selected for month in months):
        return None
    return [selected[month] for month in months]


def average_monthly_ttm_dividend_yield(code, raw_bars, dividend_cache, trade_date):
    """60 个观察日的税前现金 TTM 股息率均值，单位为百分数。"""
    observations = monthly_observations(raw_bars, trade_date)
    if not observations or not isinstance(dividend_cache, dict):
        return None
    start, end = _date(dividend_cache.get("start_date")), _date(dividend_cache.get("end_date"))
    first = _date(observations[0][0])
    as_of = _date(trade_date)
    records = dividend_cache.get("items")
    if (not start or not end or start > _previous_year(first) or end < as_of
            or not isinstance(records, dict)):
        return None
    # 缓存中显式 [] 表示完整区间内无派现；代码缺席仍为未知。
    entries = records.get(str(code))
    if not isinstance(entries, list):
        return None
    events = {}
    for entry in entries:
        if not isinstance(entry, dict):
            return None
        ex_date = _date(entry.get("ex_date"))
        if ex_date is None:
            return None
        # 未来除息和观察窗口之前的记录不参与计算。
        if not (_previous_year(first) < ex_date <= as_of):
            continue
        bonus = _number(entry.get("bonus_per10"))
        transfer = _number(entry.get("transfer_per10"))
        bonus = bonus if bonus is not None and bonus >= 0 else 0.0
        transfer = transfer if transfer is not None and transfer >= 0 else 0.0
        cash = _number(entry.get("cash_per10"))
        if cash is None and entry.get("cash_per10") is None and bonus + transfer > 0:
            cash = 0.0  # 纯送转仍要计入历史每股现金的股本换算。
        if cash is None or cash < 0:
            return None
        event = events.setdefault(ex_date, {"cash": 0.0, "shares_per10": 0.0})
        event["cash"] += cash / 10.0
        event["shares_per10"] += bonus + transfer
    dividends = [(date, event["cash"], 1.0 + event["shares_per10"] / 10.0)
                 for date, event in sorted(events.items(), reverse=True)]
    yields = []
    for date, close in observations:
        current = _date(date)
        lower = _previous_year(current)
        adjusted_cash = []
        factor = 1.0
        for ex_date, cash, share_factor in dividends:
            if not (lower < ex_date <= current):
                continue
            # 当日派现按旧股计算；先纳入当日送转，再对齐观察日的每股股本。
            factor *= share_factor
            adjusted_cash.append(cash / factor)
        ttm_cash = math.fsum(adjusted_cash)
        yields.append(ttm_cash / close * 100.0)
    return math.fsum(yields) / len(yields)


def _profits(company, trade_date):
    as_of = _date(trade_date)
    finance = company.get("finance") if isinstance(company, dict) else None
    periods = finance.get("periods") if isinstance(finance, dict) else None
    profits = {}
    if not as_of or not isinstance(finance, dict):
        return profits
    # 旧年报利润映射可早于 periods 的 2016 年截断；详细报告期优先覆盖重复值。
    annual = finance.get("annual_netprofit")
    if isinstance(annual, dict):
        for year, raw in annual.items():
            date = str(year) + "-12-31"
            parsed = _date(date)
            value = _number(raw)
            if parsed and parsed <= as_of and value is not None:
                profits[date] = value
    for period in periods if isinstance(periods, list) else []:
        if not isinstance(period, dict):
            continue
        date = period.get("date")
        parsed = _date(date)
        if not parsed or parsed > as_of or date[5:] not in ("03-31", "06-30", "09-30", "12-31"):
            continue
        vals = period.get("vals")
        value = _number(vals.get("PARENTNETPROFIT")) if isinstance(vals, dict) else None
        if value is not None:
            profits[date] = value
    return profits


def consecutive_profitable_years(company, trade_date):
    """从按年报披露截止日应有的年度往前数；遇缺口保留已知下限。"""
    as_of = _date(trade_date)
    if not as_of:
        return None, False
    year = as_of.year - (1 if as_of >= dt.date(as_of.year, 4, 30) else 2)
    profits = _profits(company, trade_date)
    published_annuals = [int(date[:4]) for date in profits if date.endswith("-12-31")]
    if published_annuals:
        year = max(year, max(published_annuals))
    count = 0
    while year >= 1:
        value = profits.get("%04d-12-31" % year)
        if value is None:
            return (count, True) if count else (None, False)
        if value <= 0:
            return count, False
        count += 1
        year -= 1
    return count, True


def _quarter_index(date):
    return date.year * 4 + (date.month - 1) // 3


def _quarter_end(index):
    year, quarter = divmod(index, 4)
    month = (quarter + 1) * 3
    return dt.date(year, month, calendar.monthrange(year, month)[1]).isoformat()


def quarterly_loss_in_five_years(company, trade_date):
    """最近 20 个季度单季归母净利；数据不全且未发现亏损时返回未知。"""
    as_of = _date(trade_date)
    if not as_of:
        return None, None
    profits = _profits(company, trade_date)
    if as_of >= dt.date(as_of.year, 10, 31):
        expected = dt.date(as_of.year, 9, 30)
    elif as_of >= dt.date(as_of.year, 8, 31):
        expected = dt.date(as_of.year, 6, 30)
    elif as_of >= dt.date(as_of.year, 4, 30):
        expected = dt.date(as_of.year, 3, 31)
    else:
        expected = dt.date(as_of.year - 1, 9, 30)
    # 允许采用缓存中已披露的更近报告期，但不把陈旧缓存缩成更早的五年窗口。
    anchor = max(_quarter_index(expected),
                 max((_quarter_index(_date(date)) for date in profits), default=-1))
    complete = True
    for quarter in range(anchor, anchor - 20, -1):
        date = _quarter_end(quarter)
        cumulative = profits.get(date)
        if cumulative is None:
            complete = False
            continue
        if quarter % 4 == 0:
            single = cumulative
        else:
            previous = profits.get(_quarter_end(quarter - 1))
            if previous is None:
                complete = False
                continue
            single = cumulative - previous
        if single < 0:
            return True, date
    return (False, None) if complete else (None, None)


def _selected_rows(deviation):
    if not isinstance(deviation, dict) or not isinstance(deviation.get("items"), list):
        return []
    return [row for row in deviation["items"] if isinstance(row, dict)
            and _number(row.get("zscore")) is not None
            and any(in_deviation_band(row["zscore"], lower, upper) for lower, upper in BANDS)
            and isinstance(row.get("code"), str) and len(row["code"]) == 6 and row["code"].isdigit()]


def build_price_deviation_fundamentals_payload(deviation, raw_klines, companies, dividends, trade_date=None):
    """仅为两个已确定区间的原股票代码补列，不重新选股或改写 Z。"""
    trade_date = trade_date or deviation.get("date")
    if not _date(trade_date):
        raise ValueError("偏离筛选缺少有效日期")
    items = {}
    for row in _selected_rows(deviation):
        code = row["code"]
        company = (companies or {}).get(code)
        years, at_least = consecutive_profitable_years(company, trade_date)
        loss, quarter = quarterly_loss_in_five_years(company, trade_date)
        items[code] = {
            "dividend_yield_ttm_5y": average_monthly_ttm_dividend_yield(
                code, (raw_klines or {}).get(code), dividends, trade_date),
            "profitable_years": years,
            "profitable_years_at_least": at_least,
            "quarterly_loss_5y": loss,
            "loss_quarter": quarter,
        }
    return {"date": trade_date, "items": items}


def _read(path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, TypeError):
        return default


def _atomic_write(path, payload):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False, allow_nan=False), encoding="utf-8")
    os.replace(temporary, path)


def refresh_dividend_cache(data_root, codes, raw_klines, trade_date):
    """完整拉取成功才替换覆盖标记；异常由调用方处理并保留原缓存。"""
    from pipeline import sources_market

    as_of = _date(trade_date)
    if not as_of:
        raise ValueError("分红缓存缺少有效截止日")
    observations = [monthly_observations(bars, trade_date) for bars in (raw_klines or {}).values()]
    first_dates = [_date(rows[0][0]) for rows in observations if rows]
    first = min(first_dates) if first_dates else _date(_month_keys(as_of)[0] + "-01")
    start = _previous_year(first).isoformat()
    codes = sorted(set(codes))
    path = Path(data_root) / "meta" / DIVIDENDS_NAME
    cached = _read(path)
    if (isinstance(cached, dict) and cached.get("end_date") == trade_date
            and _date(cached.get("start_date")) and cached["start_date"] <= start
            and isinstance(cached.get("items"), dict)
            and all(isinstance(cached["items"].get(code), list)
                    and all(isinstance(record, dict)
                            and all(key in record for key in
                                    ("ex_date", "cash_per10", "bonus_per10", "transfer_per10"))
                            and _date(record["ex_date"])
                            for record in cached["items"][code]) for code in codes)):
        return cached
    fetched = sources_market.fetch_dividend_details(start, trade_date, require_complete=True)
    if not isinstance(fetched, dict):
        raise ValueError("分红明细返回格式无效")
    retained = {}
    for code in codes:
        records = fetched.get(code, [])
        if not isinstance(records, list):
            raise ValueError("分红明细列表无效：" + code)
        retained[code] = []
        for record in records:
            if not isinstance(record, dict) or not _date(record.get("ex_date")):
                raise ValueError("分红明细日期无效：" + code)
            retained[code].append({
                "ex_date": record["ex_date"], "cash_per10": record.get("cash_per10"),
                "bonus_per10": record.get("bonus_per10", 0),
                "transfer_per10": record.get("transfer_per10", 0),
            })
    cache = {"start_date": start, "end_date": trade_date, "items": retained}
    _atomic_write(path, cache)
    return cache


def supplement_profits(root, companies, trade_date, refresh=False):
    """公司快照缺财务报表时，从已公告的业绩报表补充累计归母净利（亿元）。"""
    from pipeline.sources_market import DC_WEB_URL, fetch_json

    path = Path(root) / "meta" / PROFITS_NAME
    cache = _read(path, {}) or {}
    entries = cache.get("items") or {}
    missing = sorted(code for code, company in companies.items()
                     if not _profits(company, trade_date))
    pending = [code for code in missing if entries.get(code, {}).get("as_of") != trade_date]
    if refresh and pending:
        # 十只股票自 2016 年起的报告少于一页，年限增长后自动缩小批次。
        size = min(10, max(1, 500 // (4 * max(1, int(trade_date[:4]) - 2016 + 1))))
        for i in range(0, len(pending), size):
            batch = pending[i:i + size]
            quoted = ",".join('"%s"' % code for code in batch)
            try:
                response = fetch_json(DC_WEB_URL, params={
                    "reportName": "RPT_LICO_FN_CPD",
                    "columns": "SECURITY_CODE,REPORTDATE,PARENT_NETPROFIT,NOTICE_DATE",
                    "filter": f"(SECURITY_CODE in ({quoted}))(REPORTDATE>='2016-01-01')",
                    "sortColumns": "REPORTDATE", "sortTypes": "-1", "pageSize": "500",
                    "pageNumber": "1", "source": "WEB", "client": "WEB"},
                    referer="https://data.eastmoney.com/", timeout=18, retries=2)
                result = response.get("result") or {}
                reports = result.get("data") or []
                if not response.get("success") or not reports or result.get("count") != len(reports):
                    raise ValueError("业绩报表为空或不完整")
                values = {code: {} for code in batch}
                for report in reports:
                    code = report["SECURITY_CODE"]
                    period = (report.get("REPORTDATE") or "")[:10]
                    notice = (report.get("NOTICE_DATE") or "")[:10]
                    profit = _number(report.get("PARENT_NETPROFIT"))
                    if (_date(period) and _date(notice) and period <= notice <= trade_date
                            and profit is not None and code in values):
                        values[code][period] = profit / 1e8
                for code, series in values.items():
                    if series:
                        entries[code] = {"as_of": trade_date, "values": series}
            except (OSError, RuntimeError, ValueError, KeyError, TypeError) as error:
                print("补充业绩报表失败，保留缓存：%s" % error, flush=True)
        _atomic_write(path, {"source": "东方财富 RPT_LICO_FN_CPD", "unit": "亿元", "items": entries})
    for code in missing:
        entry = entries.get(code, {})
        if entry.get("as_of") == trade_date:
            companies[code] = {"finance": {"periods": [
                {"date": date, "vals": {"PARENTNETPROFIT": value}}
                for date, value in entry["values"].items()]}}


def rebuild_price_deviation_fundamentals(data_root, refresh_dividends=False, refresh_profits=False):
    """默认从本地重建，仅在显式指定刷新选项时请求对应的数据源。"""
    data_root = Path(data_root)
    deviation = _read(data_root / "meta" / "price_deviation_1000.json")
    if not isinstance(deviation, dict) or not _date(deviation.get("date")):
        raise ValueError("1000 日偏离筛选数据缺失或日期无效")
    trade_date = deviation["date"]
    snapshot = _read(data_root / "snapshot.json", {})
    if isinstance(snapshot, dict) and snapshot.get("date") != trade_date:
        raise ValueError("股票快照与偏离筛选日期不一致")
    rows = _selected_rows(deviation)
    raw_klines, companies = {}, {}
    for row in rows:
        code = row["code"]
        raw = _read(data_root / "kline_raw" / (code + ".json"), {})
        raw_klines[code] = raw.get("bars") if isinstance(raw, dict) else None
        companies[code] = _read(data_root / "company" / (code + ".json"), {})
    supplement_profits(data_root, companies, trade_date, refresh_profits)
    cache = _read(data_root / "meta" / DIVIDENDS_NAME)
    if refresh_dividends:
        pool = snapshot.get("items", []) if isinstance(snapshot, dict) else []
        codes = [str(row.get("code")) for row in pool if isinstance(row, dict)
                 and len(str(row.get("code", ""))) == 6 and str(row.get("code", "")).isdigit()]
        if not codes:
            codes = [row["code"] for row in deviation.get("items", []) if isinstance(row, dict)
                     and isinstance(row.get("code"), str) and len(row["code"]) == 6 and row["code"].isdigit()]
        try:
            cache = refresh_dividend_cache(data_root, codes, raw_klines, trade_date)
        except Exception as exc:  # 网络、源数据或写盘失败均不覆盖原缓存。
            print("分红明细刷新失败，保留原缓存并继续：%s" % exc, flush=True)
    payload = build_price_deviation_fundamentals_payload(deviation, raw_klines, companies, cache, trade_date)
    _atomic_write(data_root / "meta" / OUTPUT_NAME, payload)
    return payload


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-root", type=Path, default=Path(__file__).resolve().parents[1] / "data")
    parser.add_argument("--refresh-dividends", action="store_true")
    parser.add_argument("--refresh-profits", action="store_true")
    args = parser.parse_args(argv)
    payload = rebuild_price_deviation_fundamentals(args.data_root, args.refresh_dividends, args.refresh_profits)
    print("偏离区间基本面：%s · %d 只" % (payload["date"], len(payload["items"])))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
