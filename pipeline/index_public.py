"""Public index valuation adapters. Keep each provider's definition in its own series."""

import datetime as dt
import json
import re

from .net import fetch

CST = dt.timezone(dt.timedelta(hours=8))
ETF_MARKETS = {
    "000016": "SSE", "000300": "SSE", "000688": "SSE", "399330": "SZSE",
}


def trade_day(value):
    return dt.datetime.fromtimestamp(value / 1000, CST).date().isoformat()


def public_flight_data(html):
    """Decode the data for the charts publicly rendered by the Next.js page."""
    chunks = []
    for script in re.findall(r"<script[^>]*>(.*?)</script>", html, flags=re.S):
        match = re.fullmatch(r"\s*self\.__next_f\.push\((.+)\);?\s*", script, flags=re.S)
        if match:
            message = json.loads(match[1])
            if len(message) > 1 and isinstance(message[1], str):
                chunks.append(message[1])
    return "".join(chunks)


def public_field(stream, name, optional=False):
    marker = f'"{name}":'
    occurrences = stream.count(marker)
    if not occurrences and optional:
        return None
    if occurrences != 1:
        raise ValueError(f"公开图表字段 {name} 缺失或重复")
    offset = stream.index(marker) + len(marker)
    return json.JSONDecoder().raw_decode(stream, offset)[0]


def parse_etf_run(html, code, prices):
    title = re.search(r"<title>([^<]+)</title>", html, flags=re.I)
    if not title or f"({code})" not in title[1]:
        raise ValueError("ETF.run 页面指数代码不匹配")
    stream = public_flight_data(html)
    series = public_field(stream, "compressedIndexDaily")
    published = series["asOfTradeAt"]
    date_index, timestamp_index, close_index, pe_index, pb_index = (
        series["fieldNames"].index(key) for key in
        ("date", "tradeAt", "close", "equalWeightedPeTtm", "equalWeightedPbTtm")
    )
    source_rows = series["values"]
    if not source_rows or source_rows[-1][timestamp_index] != published:
        raise ValueError("ETF.run 图表更新时间与末条记录不一致")
    dates = [row[date_index] for row in source_rows]
    if dates != sorted(set(dates)):
        raise ValueError("ETF.run 图表日期重复或乱序")
    close_by_date = {row["date"]: row["close"] for row in prices}
    dividend = public_field(stream, "latestDividendYield", optional=True)
    rows = []
    for item in source_rows:
        date = item[date_index]
        timestamp = item[timestamp_index]
        close = item[close_index]
        if date != trade_day(timestamp):
            raise ValueError("ETF.run 日期与时间戳不一致")
        if date not in close_by_date:
            continue
        if close is None or abs(float(close) - close_by_date[date]) > 0.02:
            # Historical prices can be corrected. Drop mismatches; never assign a
            # latest observation to a date unsupported by the local daily series.
            if timestamp == published:
                raise ValueError("ETF.run 最新收盘点位与指数行情不一致")
            continue
        dy = dividend["dividendYieldTtm"] if dividend and dividend["tradeAt"] == timestamp else None
        rows.append({"date": date, "pe": item[pe_index], "pb": item[pb_index], "dy": dy})
    if not rows:
        raise ValueError("ETF.run 公开图表没有可与本地行情对齐的日期")
    return rows


def fetch_etf_run(code, prices):
    url = f"https://www.etf.run/index/{ETF_MARKETS[code]}/{code}"
    html = fetch(url, timeout=35, retries=1, headers={"Accept-Encoding": "gzip"})
    rows = parse_etf_run(html, code, prices)
    source = {"id": "etf-run-equal", "name": "ETF.run 公开估值", "url": url}
    return {
        "label": "ETF.run 等权估值",
        "source": source,
        "metric_sources": {
            "pe": {**source, "basis": "等权 PE（TTM）"},
            "pb": {**source, "basis": "等权 PB"},
            "dy": {**source, "basis": "公开 TTM 股息率快照，每次更新仅积累来源当天的值"},
            "roe": {**source, "basis": "同日等权 PB ÷ 等权 PE × 100%"},
        },
        "roe_method": "pb_pe_proxy",
        "notes": ["PE、PB 使用等权口径。股息率使用该站公开的滚动股息率快照，历史从取得之日起积累。"],
        "rows": rows,
    }


STOCKCHECK_CODES = {code: code + ".SH" for code in ("000001", "000016", "000300", "000680", "000688")}


def parse_stockcheck(html, code):
    title = re.search(r"<title>([^<]+)</title>", html, flags=re.I)
    if not title or f"（{code}）" not in title[1]:
        raise ValueError("股查查页面指数代码不匹配")
    marker = re.search(r"window\.__SSG_CHART__\s*=\s*", html)
    if not marker:
        raise ValueError("股查查缺少公开估值图表")
    windows, _ = json.JSONDecoder().raw_decode(html, marker.end())
    chart = windows["20Y"]
    dates, pe, pb = (chart[key] for key in ("dates", "pe", "pb"))
    if not (len(dates) == len(pe) == len(pb)) or dates != sorted(set(dates)):
        raise ValueError("股查查图表日期或指标数组异常")
    return [{"date": date, "pe": earnings, "pb": book}
            for date, earnings, book in zip(dates, pe, pb) if earnings is not None or book is not None]


def fetch_stockcheck(code):
    url = f"https://www.getstockcheck.com/zh/index/{STOCKCHECK_CODES[code]}/"
    rows = parse_stockcheck(fetch(url, timeout=28, retries=1), code)
    source = {"id": "stockcheck-weekly", "name": "股查查公开周频图表", "url": url}
    return {
        "label": "股查查周频估值",
        "source": source,
        "metric_sources": {
            "pe": {**source, "basis": "公开图表 PE，计算口径以来源为准"},
            "pb": {**source, "basis": "公开图表 PB，计算口径以来源为准"},
            "roe": {**source, "basis": "同日图表 PB ÷ PE × 100%"},
        },
        "roe_method": "pb_pe_proxy",
        "notes": ["周频图上的观测日保留原样。该站未披露估值的详细加权口径。"],
        "rows": rows,
    }
