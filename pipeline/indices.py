# -*- coding: utf-8 -*-
"""指数日行情与估值缓存；仅使用公开指数序列，不使用当前成分回算历史。

Run ``python pipeline/indices.py`` or ``python -m pipeline.indices``.
Prices and valuations have independent dates. Missing metrics remain null.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import math
import os
from pathlib import Path
import sys
import tempfile
from typing import Any

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from pipeline.net import fetch, fetch_json
    from pipeline import index_public
else:
    from .net import fetch, fetch_json
    from . import index_public

BASE = Path(__file__).resolve().parents[1]
CST = dt.timezone(dt.timedelta(hours=8))
INDEX_SPECS = (
    {"code": "000016", "name": "上证 50", "market": "sh"},
    {"code": "000300", "name": "沪深 300", "market": "sh"},
    {"code": "399330", "name": "深证 100", "market": "sz"},
    {"code": "000001", "name": "上证综指", "market": "sh"},
    {"code": "399106", "name": "深证综指", "market": "sz"},
    {"code": "000680", "name": "科创综指", "market": "sh"},
    {"code": "000688", "name": "科创 50", "market": "sh"},
)
BY_CODE = {s["code"]: s for s in INDEX_SPECS}
METRICS = ("dy", "pe", "pb", "roe")
RQDATA_CODES = {"000001", "000016", "000300", "000688", "399106", "399330"}
EM_KLINE = "https://push2his.eastmoney.com/api/qt/stock/kline/get"
CSI_PERF = "https://www.csindex.com.cn/csindex-home/perf/index-perf"
CSI_XLS = "https://oss-ch.csindex.com.cn/static/html/csindex/public/uploads/file/autofile/indicator/{code}indicator.xls"
CN_DAILY = "https://www.cnindex.com.cn/market/market/getIndexDailyDataWithDataFormat"
CN_DAILY_RAW = "https://www.cnindex.com.cn/market/market/getIndexDailyData"
CSI_VALUATION = "https://www.csindex.com.cn/csindex-home/data-service/indexValuation"
CN_INDEX_LIST = "https://www.cnindex.com.cn/index/indexList"
CN_DAY = "https://www.cnindex.com.cn/index/queryDay"
SINA_DAILY = "https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/CN_MarketData.getKLineData"
CSI_FIRST = {"000001": "1990-12-19", "000016": "2004-01-02", "000300": "2004-12-31",
             "000680": "2019-12-31", "000688": "2019-12-31"}
PRICE_FIRST = {**CSI_FIRST, "399330": "2002-12-31", "399106": "1991-04-03"}
_CSI_CACHE: dict[tuple[str, str, str], list[dict]] = {}
_CSI_GAPS: dict[tuple[str, str, str], list[str]] = {}
_CSI_NOTES: dict[tuple[str, str, str], list[str]] = {}
_CSI_EXCLUDED: dict[tuple[str, str, str], list[str]] = {}
_CSI_BLOCKED_403 = ""
_CSI_SNAPSHOT: dict = {}
_CN_LAST: dict[str, tuple[str, float]] = {}
_CN_CURRENT: dict = {}


class DataError(ValueError):
    """A response cannot safely replace or extend the saved series."""


class SourceRows(list):
    """Validated provider rows plus explicit exclusions; ordinary validators stay strict."""
    def __init__(self, rows=(), *, notes=None, gaps=None, excluded=None):
        super().__init__(rows)
        self.notes = list(notes or [])
        self.gaps = list(gaps or [])
        self.excluded = list(excluded or [])


def number(value: Any) -> float | None:
    if value is None or isinstance(value, bool) or value in ("", "--", "-", "N/A"):
        return None
    try:
        result = float(str(value).replace(",", "").strip().rstrip("%"))
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def day(value: Any) -> str:
    text = str(value or "").strip()
    if len(text) == 8 and text.isdigit():
        text = "%s-%s-%s" % (text[:4], text[4:6], text[6:])
    elif len(text) >= 10:
        text = text[:10]
    try:
        parsed = dt.date.fromisoformat(text)
    except ValueError as exc:
        raise DataError("无效交易日期：%r" % value) from exc
    if parsed.year < 1900:
        raise DataError("交易日期超出范围：%s" % text)
    return parsed.isoformat()


def normalize_prices(rows: Any) -> list[dict]:
    if not isinstance(rows, list):
        raise DataError("行情必须为数组")
    result = {}
    for raw in rows:
        if not isinstance(raw, dict):
            raise DataError("行情行格式错误")
        record = {"date": day(raw.get("date"))}
        if dt.date.fromisoformat(record["date"]).weekday() >= 5:
            continue
        for key in ("open", "high", "low", "close", "volume"):
            record[key] = number(raw.get(key))
        if any(record[k] is None or record[k] <= 0 for k in ("open", "high", "low", "close")):
            raise DataError("%s OHLC 为空或非正数" % record["date"])
        if record["volume"] is not None and record["volume"] < 0:
            raise DataError("%s 成交量为负" % record["date"])
        if (record["high"] + 1e-6 < max(record["open"], record["close"], record["low"])
                or record["low"] - 1e-6 > min(record["open"], record["close"], record["high"])):
            raise DataError("%s OHLC 高低价关系错误" % record["date"])
        previous = result.get(record["date"])
        if previous is not None and previous != record:
            raise DataError("%s 存在冲突行情" % record["date"])
        result[record["date"]] = record
    return [result[d] for d in sorted(result)]


def normalize_valuations(rows: Any, roe_method: str = "pb_pe_proxy") -> list[dict]:
    if not isinstance(rows, list):
        raise DataError("估值必须为数组")
    result = {}
    for raw in rows:
        if not isinstance(raw, dict):
            raise DataError("估值行格式错误")
        record = {"date": day(raw.get("date"))}
        if dt.date.fromisoformat(record["date"]).weekday() >= 5:
            continue
        for key in METRICS:
            value = number(raw.get(key))
            if key in ("pe", "pb") and value is not None and value <= 0:
                value = None
            if key == "dy" and value is not None and value < 0:
                value = None
            record[key] = value
        if roe_method == "pb_pe_proxy":
            # Only combine the PE and PB recorded for this same date and source.
            record["roe"] = (round(record["pb"] / record["pe"] * 100, 8)
                             if record["pe"] is not None and record["pb"] is not None else None)
        if not any(record[k] is not None for k in METRICS):
            continue
        previous = result.get(record["date"])
        if previous is not None and previous != record:
            raise DataError("%s 存在冲突估值" % record["date"])
        result[record["date"]] = record
    return [result[d] for d in sorted(result)]


def merge_series(old: list[dict], incoming: list[dict], *, valuations: bool = False,
                 roe_method: str = "pb_pe_proxy") -> list[dict]:
    """Retain all history; an entirely stale/empty response never mutates it."""
    if not incoming:
        raise DataError("来源返回空序列，已保留旧缓存")
    if old and incoming[-1]["date"] < old[-1]["date"]:
        raise DataError("来源最新日期 %s 早于缓存 %s，已保留旧缓存" %
                        (incoming[-1]["date"], old[-1]["date"]))
    merged = {r["date"]: dict(r) for r in old}
    for row in incoming:
        saved = merged.get(row["date"], {})
        if valuations:
            # A newly missing field must not erase an already observed value.
            saved.update({k: v for k, v in row.items() if v is not None})
            for key in METRICS:
                saved.setdefault(key, None)
        else:
            saved = dict(row)
        merged[row["date"]] = saved
    ordered = [merged[d] for d in sorted(merged)]
    # Merging one valid field may change PE while retaining a same-source PB.
    # Recompute the proxy from the final same-day pair, never retain old ROE.
    return normalize_valuations(ordered, roe_method) if valuations else ordered


def atomic_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = None
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent,
                                         prefix=path.stem + "-", suffix=".tmp", delete=False) as handle:
            temp_path = Path(handle.name)
            json.dump(payload, handle, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, path)
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)


def load_json(path: Path) -> dict:
    if not path.exists():
        return {}
    value = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(value, dict):
        raise DataError("缓存根节点不是对象：%s" % path.name)
    return value


def _date_window(old: list[dict], force: bool, end: str) -> tuple[str, str]:
    begin = "1990-01-01"
    if old and not force:
        begin = (dt.date.fromisoformat(old[-1]["date"]) - dt.timedelta(days=35)).isoformat()
    return begin, end


def _covers_start(spec: dict, rows: list[dict], begin: str) -> bool:
    expected = max(begin, PRICE_FIRST[spec["code"]])
    tolerance = (dt.date.fromisoformat(expected) + dt.timedelta(days=14)).isoformat()
    return bool(rows and rows[0]["date"] <= tolerance)


def _em_prices(spec: dict, begin: str, end: str) -> dict:
    market = "1" if spec["market"] == "sh" else "0"
    response = fetch_json(EM_KLINE, params={
        "secid": market + "." + spec["code"], "klt": "101", "fqt": "0",
        "fields1": "f1,f2,f3,f4,f5,f6", "fields2": "f51,f52,f53,f54,f55,f56,f57",
        "beg": begin.replace("-", ""), "end": end.replace("-", ""), "lmt": "100000"},
        referer="https://quote.eastmoney.com/", timeout=25, retries=1)
    data = response.get("data") or {}
    if data.get("code") not in (None, spec["code"]):
        raise DataError("行情接口返回了其它代码")
    rows = []
    for line in data.get("klines") or []:
        parts = line.split(",")
        if len(parts) < 6:
            raise DataError("东方财富行情字段不足")
        rows.append(dict(zip(("date", "open", "close", "high", "low", "volume"), parts[:6])))
        rows[-1]["volume"] = number(rows[-1]["volume"])
        if rows[-1]["volume"] is not None:
            rows[-1]["volume"] *= 100  # 东方财富日 K 成交量：手 -> 股。
    rows = normalize_prices(rows)
    if not rows:
        raise DataError("东方财富未返回指数日行情")
    return {"rows": rows, "source": {"name": "东方财富指数日行情", "url":
            "https://quote.eastmoney.com/" + spec["market"] + spec["code"] + ".html"},
            "history_complete": _covers_start(spec, rows, begin),
            "history_gaps": [] if _covers_start(spec, rows, begin) else ["东方财富返回的历史起点晚于请求起点，早期历史不完整"],
            "notes": ["行情覆盖区间以实际返回日期为准。指数发布前数据可能为编制机构回溯序列。"]}


def _tencent_prices(spec: dict, begin: str, end: str) -> dict:
    # Explicit market is essential: 000001 here is the Shanghai index, not SZ stock 000001.
    if __package__ in (None, ""):
        from pipeline.sources_market import _fetch_tencent_segments
    else:
        from .sources_market import _fetch_tencent_segments
    begin = max(begin, PRICE_FIRST[spec["code"]])
    bars = _fetch_tencent_segments(spec["market"] + spec["code"], begin, end, False)
    rows = []
    gaps = []
    for raw in bars:
        try:
            rows.extend(normalize_prices([{"date": raw["d"], "open": raw["o"], "close": raw["c"],
                                          "high": raw["h"], "low": raw["l"], "volume": None}]))
        except (DataError, KeyError, TypeError) as exc:
            gaps.append("腾讯异常日行情 %s：%s，未纳入历史" % (raw.get("d", "未知日期"), str(exc)[:160]))
    rows = normalize_prices(rows)
    if not rows:
        raise DataError("腾讯未返回合法指数行情；" + "；".join(gaps[:3]))
    notes = ["行情覆盖区间以实际返回日期为准。", "腾讯指数成交量单位未核实，该来源成交量留空。"]
    if not getattr(bars, "history_complete", True):
        notes.append("腾讯部分早期区间未返回，现有行情不是完整上市以来历史。")
    complete = getattr(bars, "history_complete", True) and _covers_start(spec, rows, begin) and not gaps
    if not getattr(bars, "history_complete", True) or not _covers_start(spec, rows, begin):
        gaps.append("腾讯历史分段或早期起点不完整")
    if gaps:
        notes.append("；".join(gaps))
    return {"rows": rows, "source": {"name": "腾讯指数日行情", "url":
            "https://gu.qq.com/" + spec["market"] + spec["code"] + "/zs"}, "notes": notes,
            "history_complete": complete,
            "history_gaps": gaps, "warnings": gaps}


def parse_csi_perf(response: dict, code: str, begin: str, end: str) -> list[dict]:
    if not isinstance(response, dict) or response.get("success") is False:
        raise DataError("中证指数行情请求失败")
    data = response.get("data")
    if not isinstance(data, list):
        raise DataError("中证指数行情未返回数组")
    rows = []
    for raw in data:
        if str(raw.get("indexCode") or "") != code:
            raise DataError("中证行情返回了其它指数")
        date = day(raw.get("tradeDate"))
        if begin <= date <= end:
            rows.append({**raw, "date": date})
    rows.sort(key=lambda r: r["date"])
    # Verified provider artifact: a non-trading query start can be emitted as
    # a copy of the next session. Compare ALL market values, not close alone.
    fields = ("open", "high", "low", "close", "change", "changePct", "tradingVol", "tradingValue", "peg")
    if (len(rows) >= 2 and rows[0]["date"] == begin
            and all(rows[0].get(k) == rows[1].get(k) for k in fields)):
        rows.pop(0)
    valid = []
    empty_dates = []
    base_dates = []
    gaps = []
    rejected_dates = []
    for raw in rows:
        if dt.date.fromisoformat(raw["date"]).weekday() >= 5:
            continue
        ohlc = [number(raw.get(k)) for k in ("open", "high", "low", "close")]
        # Official responses occasionally include weekday exchange holidays
        # with all OHLC empty/zero (e.g. Dragon Boat Festival 2018-06-18).
        # They must be excluded from BOTH price and PE observation dates.
        if all(value is None or value == 0 for value in ohlc):
            empty_dates.append(raw["date"])
            continue
        if (raw["date"] == PRICE_FIRST.get(code) and ohlc[3] is not None and ohlc[3] > 0
                and all(value is None or value == 0 for value in ohlc[:3])
                and number(raw.get("tradingVol")) in (None, 0)):
            base_dates.append(raw["date"])
            continue
        try:
            checked = normalize_prices([{"date": raw["date"], "open": raw.get("open"), "high": raw.get("high"),
                                        "low": raw.get("low"), "close": raw.get("close"),
                                        "volume": raw.get("tradingVol")}])
            if checked:
                valid.append(raw)
        except DataError as exc:
            gaps.append("中证异常日行情 %s：%s，行情及当日 PE 均未纳入" % (raw["date"], str(exc)[:160]))
            rejected_dates.append(raw["date"])
    notes = []
    if empty_dates:
        notes.append("已排除中证官方 %d 条全空/全零 OHLC 非交易记录，不计入行情或 PE 样本（%s%s）。" %
                     (len(empty_dates), "、".join(empty_dates[:8]), "等" if len(empty_dates) > 8 else ""))
    if base_dates:
        notes.append("已排除官方仅给基点收盘值、无合法 OHLC 和成交量的初始基点：" + "、".join(base_dates) + "。")
    return SourceRows(valid, notes=notes, gaps=gaps, excluded=empty_dates + base_dates + rejected_dates)


def _csi_history(spec: dict, begin: str, end: str) -> list[dict]:
    global _CSI_BLOCKED_403
    if spec["code"] not in CSI_FIRST:
        raise DataError("中证指数接口未提供该深证指数")
    begin = max(begin, CSI_FIRST[spec["code"]])
    key = (spec["code"], begin, end)
    if key in _CSI_CACHE:
        return _CSI_CACHE[key]
    if _CSI_BLOCKED_403:
        raise DataError("中证来源本轮已返回 HTTP 403，停止后续请求：" + _CSI_BLOCKED_403)
    start = dt.date.fromisoformat(begin)
    finish = dt.date.fromisoformat(end)
    windows = []
    while start <= finish:
        # Long multi-year requests are truncated by this endpoint. A calendar
        # year is small enough to validate the complete JSON before using it.
        stop = min(dt.date(start.year, 12, 31), finish)
        left, right = start.isoformat(), stop.isoformat()
        windows.append((left, right))
        start = stop + dt.timedelta(days=1)
    rows = []
    gaps = []
    notes = []
    excluded = []
    failures = 0
    # The latest sessions are most useful. Preserve successful recent chunks
    # if older chunks fail; never call that partial series a complete history.
    for position, (left, right) in enumerate(reversed(windows)):
        try:
            response = fetch_json(CSI_PERF, params={"indexCode": spec["code"],
                      "startDate": left.replace("-", ""), "endDate": right.replace("-", "")},
                      referer="https://www.csindex.com.cn/", timeout=55, retries=1)
            block = parse_csi_perf(response, spec["code"], left, right)
            rows.extend(block)
            gaps.extend(getattr(block, "gaps", []))
            notes.extend(getattr(block, "notes", []))
            excluded.extend(getattr(block, "excluded", []))
            failures = 0
            print("[indices] %s CSI %s: %d rows" % (spec["code"], left[:4], len(block)), file=sys.stderr, flush=True)
        except Exception as exc:
            failures += 1
            gaps.append("%s～%s：%s" % (left, right, str(exc)[:180]))
            print("[indices] %s CSI %s: failed (%s)" % (spec["code"], left[:4], str(exc)[:180]), file=sys.stderr, flush=True)
            if getattr(exc, "code", None) == 403 or any(token in str(exc) for token in ("HTTP Error 403", "HTTPError 403", "HTTP 403")):
                _CSI_BLOCKED_403 = "%s %s～%s" % (spec["code"], left, right)
                gaps.append("来源返回 HTTP 403，本进程停止中证后续请求；%d 个更早年度未请求" % (len(windows) - position - 1))
                break
            if failures >= 3:
                remaining = len(windows) - position - 1
                if remaining:
                    gaps.append("连续 3 个分块失败，剩余 %d 个更早年度未请求" % remaining)
                break
    if not rows:
        raise DataError("中证指数未返回该区间的行情；" + "；".join(gaps[:3]))
    rows.sort(key=lambda r: r["date"])
    _CSI_CACHE[key] = rows
    _CSI_GAPS[key] = gaps
    _CSI_NOTES[key] = notes
    _CSI_EXCLUDED[key] = sorted(set(excluded))
    return rows


def _csi_gaps(spec: dict, begin: str, end: str) -> list[str]:
    return _CSI_GAPS.get((spec["code"], max(begin, CSI_FIRST.get(spec["code"], begin)), end), [])


def _csi_notes(spec: dict, begin: str, end: str) -> list[str]:
    return _CSI_NOTES.get((spec["code"], max(begin, CSI_FIRST.get(spec["code"], begin)), end), [])


def _csi_excluded(spec: dict, begin: str, end: str) -> list[str]:
    return _CSI_EXCLUDED.get((spec["code"], max(begin, CSI_FIRST.get(spec["code"], begin)), end), [])


def _csi_prices(spec: dict, begin: str, end: str) -> dict:
    raw = _csi_history(spec, begin, end)
    rows = normalize_prices([{"date": r["date"], "open": r.get("open"), "high": r.get("high"),
                             "low": r.get("low"), "close": r.get("close"),
                             "volume": r.get("tradingVol")} for r in raw])
    gaps = _csi_gaps(spec, begin, end)
    warnings = ["中证历史分块不完整：" + "；".join(gaps)] if gaps else []
    return {"rows": rows, "source": {"name": "中证指数官方日行情", "url":
            "https://www.csindex.com.cn/#/indices/family/detail?indexCode=" + spec["code"]},
            "notes": ["已过滤中证接口非交易查询起日复制下一交易日的边界记录。",
                      "指数发布前数据可能为编制机构回溯序列；历史范围以实际覆盖为准。"] + _csi_notes(spec, begin, end) + warnings,
            "warnings": warnings, "history_complete": not gaps and _covers_start(spec, rows, begin),
            "history_gaps": gaps, "excluded_valuation_dates": _csi_excluded(spec, begin, end)}


def cn_trade_day(value: Any) -> str:
    """国证同时使用毫秒时间戳和带时区的 ISO 时间，按北京时间取交易日。"""
    raw = str(value).strip()
    try:
        if raw.lstrip("-").isdigit() or isinstance(value, float):
            moment = dt.datetime.fromtimestamp(float(raw) / 1000, CST)
        elif len(raw) == 10:
            return dt.date.fromisoformat(raw).isoformat()
        else:
            moment = dt.datetime.fromisoformat(raw)
            if moment.tzinfo is None:
                raise ValueError("缺少时区")
        return moment.astimezone(CST).date().isoformat()
    except (ValueError, OSError, OverflowError) as error:
        raise DataError("国证交易日格式无效") from error


def parse_cn_prices(response: dict, code: str, *, timestamp_ms: bool = False) -> list[dict]:
    if not isinstance(response, dict) or response.get("code") != 200:
        raise DataError("国证指数行情请求失败")
    data = response.get("data") or {}
    if str(data.get("indexCode")) != code:
        raise DataError("国证接口返回了其它指数")
    fields = data.get("item") or []
    required = {"timestamp", "open", "high", "low", "close", "volume"}
    if not required.issubset(fields):
        raise DataError("国证指数行情字段缺失")
    candidates = []
    for raw in data.get("data") or []:
        if len(raw) != len(fields):
            raise DataError("国证指数行情行宽错误")
        mapped = dict(zip(fields, raw))
        if timestamp_ms:
            date = cn_trade_day(mapped["timestamp"])
        else:
            date = day(mapped["timestamp"])
        candidates.append({"date": date, **mapped})
    first = min((r["date"] for r in candidates), default=None)
    rows, gaps, notes = [], [], []
    for mapped in candidates:
        date = mapped["date"]
        ohlc = [number(mapped[k]) for k in ("open", "high", "low", "close")]
        empty = all(value is None or value == 0 for value in ohlc)
        base = (date == first and number(mapped.get("volume")) in (None, 0)
                and ((all(v is None or v == 0 for v in ohlc[:3]) and ohlc[3] is not None)
                     or (mapped.get("amount") is None and mapped.get("chg") is None
                         and mapped.get("percent") is None and len(set(ohlc)) == 1)))
        if empty or base:
            notes.append("已排除国证无有效 OHLC 的非交易记录或初始基点：%s。" % date)
            continue
        try:
            rows.extend(normalize_prices([{"date": date, **{k: mapped[k] for k in ("open", "high", "low", "close", "volume")}}]))
        except DataError as exc:
            gaps.append("国证异常日行情 %s：%s，未纳入历史" % (date, str(exc)[:160]))
    return SourceRows(normalize_prices(rows), notes=notes, gaps=gaps)


def _cn_prices(spec: dict, begin: str, end: str) -> dict:
    try:
        response = fetch_json(CN_DAILY_RAW, params={"indexCode": spec["code"]},
                              referer="https://www.cnindex.com.cn/", timeout=55, retries=1)
        parsed = parse_cn_prices(response, spec["code"], timestamp_ms=True)
        rows = [r for r in parsed
                if begin <= r["date"] <= end]
        if not rows:
            raise DataError("国证指数未返回指定区间日行情")
        _CN_LAST[spec["code"]] = (rows[-1]["date"], rows[-1]["close"])
        return {"rows": rows, "source": {"name": "国证指数官方日行情", "url":
                "https://www.cnindex.com.cn/module/index-detail.html?act_menu=1&indexCode=" + spec["code"],
                "volume_unit": "股"}, "notes": ["国证原始日行情时间戳按北京时间转换，排除无成交量、量额和涨跌的初始基点。",
                                                "早期部分交易日官方仅提供收盘值，OHLC 可能相同；未自行补造价格。"] + parsed.notes,
                "history_complete": _covers_start(spec, rows, begin) and not parsed.gaps,
                "history_gaps": parsed.gaps + ([] if _covers_start(spec, rows, begin) else ["国证返回的历史起点较晚"]),
                "warnings": parsed.gaps}
    except Exception:
        # The formatted range endpoint is an official fallback. Its volume
        # unit is recorded separately instead of pretending it matches raw.
        pass
    response = fetch_json(CN_DAILY, params={"indexCode": spec["code"], "startDate": begin,
                          "endDate": end, "frequency": "day"},
                          referer="https://www.cnindex.com.cn/", timeout=55, retries=1)
    rows = parse_cn_prices(response, spec["code"])
    for row in rows:
        if row["volume"] is not None:
            row["volume"] *= 1000000  # 万手 -> 股。
    if not rows:
        raise DataError("国证指数未返回该区间的日行情")
    _CN_LAST[spec["code"]] = (rows[-1]["date"], rows[-1]["close"])
    if response.get("total") not in (None, len((response.get("data") or {}).get("data") or [])):
        # Refuse a silently paginated/truncated full-history response.
        raise DataError("国证历史行情返回条数与 total 不符")
    return {"rows": rows, "source": {"name": "国证指数官方日行情", "url":
            "https://www.cnindex.com.cn/module/index-detail.html?act_menu=1&indexCode=" + spec["code"],
            "volume_unit": "股"}, "notes": ["行情覆盖区间以国证指数实际返回日期为准。"] + rows.notes,
            "history_complete": _covers_start(spec, rows, begin) and not rows.gaps,
            "history_gaps": rows.gaps + ([] if _covers_start(spec, rows, begin) else ["国证返回的历史起点较晚"]),
            "warnings": rows.gaps}


def _sina_prices(spec: dict, begin: str, end: str) -> dict:
    """Explicit index market; never infer SZ stock 000001 from the bare code."""
    response = fetch_json(SINA_DAILY, params={"symbol": spec["market"] + spec["code"],
                          "scale": "240", "ma": "no", "datalen": "10000"},
                          referer="https://finance.sina.com.cn/", timeout=35, retries=1)
    if not isinstance(response, list) or not response:
        raise DataError("新浪未返回指数日行情数组")
    rows, gaps = [], []
    for raw in response:
        try:
            date = day(raw.get("day"))
            if not begin <= date <= end:
                continue
            rows.extend(normalize_prices([{"date": date, "open": raw.get("open"), "high": raw.get("high"),
                                          "low": raw.get("low"), "close": raw.get("close"), "volume": None}]))
        except (DataError, AttributeError, TypeError) as exc:
            raw_date = raw.get("day", "未知日期") if isinstance(raw, dict) else "未知日期"
            gaps.append("新浪异常日行情 %s：%s，未纳入历史" % (raw_date, str(exc)[:160]))
    rows = normalize_prices(rows)
    if not rows:
        raise DataError("新浪指定区间无合法指数日行情；" + "；".join(gaps[:3]))
    coverage_gap = "新浪备用日行情实际覆盖 %s～%s；未确认覆盖指数全部历史" % (rows[0]["date"], rows[-1]["date"])
    return {"rows": rows, "source": {"name": "新浪财经指数日行情（备用）", "url":
            "https://finance.sina.com.cn/realstock/company/" + spec["market"] + spec["code"] + "/nc.shtml"},
            "notes": [coverage_gap + "。", "新浪指数成交量单位未核实，该来源成交量留空。"] + gaps,
            "history_complete": False, "history_gaps": gaps + [coverage_gap], "warnings": gaps}


def fetch_prices(spec: dict, begin: str, end: str) -> dict:
    errors = []
    adapters = (_em_prices, _csi_prices, _tencent_prices, _sina_prices) if spec["code"] in CSI_FIRST else (_cn_prices, _em_prices, _tencent_prices, _sina_prices)
    for adapter in adapters:
        try:
            return adapter(spec, begin, end)
        except Exception as exc:
            errors.append(str(exc)[:220])
    raise DataError("；".join(errors))


def fetch_valuations(spec: dict, begin: str, end: str) -> dict:
    """Long-run official PE; dividend-yield source is independent and limited."""
    if spec["market"] == "sz":
        return _cn_valuations(spec, begin, end)
    warnings = []
    try:
        raw = _csi_history(spec, begin, end)
    except Exception as exc:
        # The public long-range query can be blocked while the latest few
        # sessions and the downloadable dividend table are still available.
        warnings.append("中证历史 PE：" + str(exc)[:220])
        recent = max(begin, (dt.date.fromisoformat(end) - dt.timedelta(days=7)).isoformat())
        try:
            if _CSI_BLOCKED_403:
                raise DataError(_CSI_BLOCKED_403)
            query = fetch_json(CSI_PERF, params={"indexCode": spec["code"],
                               "startDate": recent.replace("-", ""), "endDate": end.replace("-", "")},
                               referer="https://www.csindex.com.cn/", timeout=22, retries=1)
            raw = parse_csi_perf(query, spec["code"], recent, end)
        except Exception as recent_error:
            raw = []
            warnings.append("中证近期 PE：" + str(recent_error)[:180])
    rows = [{"date": r["date"], "pe": r.get("peg"), "pb": None, "dy": None, "roe": None} for r in raw]
    source = {"id": "csi-perf-peg", "name": "中证指数官方估值", "url":
              "https://www.csindex.com.cn/#/indices/family/detail?indexCode=" + spec["code"]}
    metric_sources = {"pe": {"name": "中证指数 index-perf 的 peg 字段", "url": source["url"],
                             "basis": "保留官方接口原始 PE 口径，不与估值表 PE1/PE2 拼接"}}
    notes = ["PE 使用中证指数 index-perf 的 peg 字段，未与估值表不同口径 PE 混接。"] + _csi_notes(spec, begin, end)
    gaps = list(_csi_gaps(spec, begin, end))
    if warnings:
        gaps.extend(warnings)
    if gaps and not warnings:
        warnings.append("中证历史分块不完整：" + "；".join(gaps))
    notes.extend(warnings)
    try:
        dividends = _csi_dividends(spec)
        by_date = {r["date"]: r for r in rows}
        for item in dividends["rows"]:
            record = by_date.setdefault(item["date"], {"date": item["date"], "pe": None, "pb": None, "dy": None, "roe": None})
            record["dy"] = item["dy"]
        rows = [by_date[d] for d in sorted(by_date)]
        metric_sources["dy"] = dividends["source"]
        notes.extend(dividends.get("notes") or [])
    except Exception as exc:
        warnings.append("股息率：" + str(exc)[:300])
    if spec["code"] in {"000001", "000016", "000300"}:
        try:
            current = _csi_current_pb(spec, end)
            by_date = {r["date"]: r for r in rows}
            row = by_date.setdefault(current["date"], {"date": current["date"], "pe": None, "pb": None, "dy": None, "roe": None})
            if number(row.get("pe")) is not None and abs(number(row["pe"]) - current["pe"]) > 1e-6:
                raise DataError("PB 快照的同日 PE 与历史接口不一致，未合并 PB 或推算 ROE")
            row["pb"] = current["pb"]
            rows = [by_date[d] for d in sorted(by_date)]
            metric_sources["pb"] = current["source"]
            metric_sources["roe"] = {"name": "同日同口径 PB ÷ PE(TTM) × 100 推算", "url": CSI_VALUATION,
                                     "basis": "仅在 PB 快照 PE 与历史 PE 完全一致时推算"}
            notes.append("官方 PB 接口仅返回最新交易日，首次 PB/ROE 各 1 个样本，此后逐日累积；其 tradeDate 查询参数不回溯历史。")
        except Exception as exc:
            warnings.append("PB：" + str(exc)[:300])
    else:
        notes.append("该指数公开来源暂未提供可核验的 PB，ROE 推算值也留空。")
    normalized = normalize_valuations(rows)
    if not normalized:
        raise DataError("；".join(warnings) or "未取得有效官方估值")
    return {"rows": normalized, "source": source, "metric_sources": metric_sources,
            "roe_method": "pb_pe_proxy", "notes": notes, "warnings": warnings,
            "history_complete": {"pe": not gaps, "dy": False, "pb": False, "roe": False},
            "history_gaps": {"pe": gaps, "dy": ["官方股息率表仅最近约 20 个交易日"],
                             "pb": ["官方 PB 快照只有最新日"], "roe": ["ROE 仅在已知同日 PB 时推算"]},
            "excluded_valuation_dates": _csi_excluded(spec, begin, end)}


def _csi_current_pb(spec: dict, end: str) -> dict:
    if not _CSI_SNAPSHOT:
        response = fetch_json(CSI_VALUATION, params={"tradeDate": end.replace("-", ""), "indexCode": "000300"},
                              referer="https://www.csindex.com.cn/", timeout=30, retries=1)
        if not isinstance(response, dict) or response.get("success") is False:
            raise DataError("中证 PB 快照请求失败")
        data = response.get("data") or {}
        date = day(data.get("tradeDate"))
        _CSI_SNAPSHOT.update({"date": date, "rows": data.get("indexValuations") or []})
    date = _CSI_SNAPSHOT["date"]
    if date > end:
        raise DataError("中证估值快照晚于观察日，不回填到过去")
    names = {"000300": "CSI 300", "000016": "SSE 50", "000001": "SSE Index"}
    matched = [r for r in _CSI_SNAPSHOT["rows"] if r.get("indexNameEn") == names.get(spec["code"])]
    if len(matched) != 1:
        raise DataError("官方 PB 表未唯一匹配该指数")
    record = matched[0]
    if day(record.get("tradeDate")) != date:
        raise DataError("官方 PB 记录日期与表日期不一致")
    pe, pb = number(record.get("peg")), number(record.get("pb"))
    if pe is None or pe <= 0 or pb is None or pb <= 0:
        raise DataError("官方 PB/PE 快照无有效正值")
    return {"date": date, "pe": pe, "pb": pb, "source": {
            "name": "中证指数官方当日估值表 PB", "url": CSI_VALUATION,
            "basis": "PB；同日官方滚动市盈率 peg 与历史 peg 交叉核对"}}


def _cn_valuations(spec: dict, begin: str, end: str) -> dict:
    if not _CN_CURRENT:
        query = fetch_json(CN_DAY, referer="https://www.cnindex.com.cn/", timeout=25, retries=1)
        if query.get("code") != 200:
            raise DataError("国证最新交易日查询失败")
        date = cn_trade_day(query["data"])
        response = fetch_json(CN_INDEX_LIST, params={"channelCode": "-1", "rows": "2000", "pageNum": "1"},
                              referer="https://www.cnindex.com.cn/", timeout=25, retries=1)
        data = response.get("data")
        rows = data.get("rows") if isinstance(data, dict) else None
        if response.get("code") != 200 or not isinstance(rows, list):
            raise DataError("国证估值汇总请求失败")
        _CN_CURRENT.update({"date": date, "rows": rows})
    date = _CN_CURRENT["date"]
    if not begin <= date <= end:
        raise DataError("国证快照只提供 %s，不能回填到请求日期" % date)
    found = [r for r in _CN_CURRENT["rows"] if str(r.get("indexcode")) == spec["code"]]
    if len(found) != 1:
        raise DataError("国证官方当前估值表未提供该指数，PE/PB/ROE 保留为空")
    record = found[0]
    observed = _CN_LAST.get(spec["code"])
    if observed is None or observed[0] != date:
        prices = _cn_prices(spec, date, date)
        observed = (prices["rows"][-1]["date"], prices["rows"][-1]["close"])
    close = number(record.get("closeingPoint"))
    if observed[0] != date or close is None or abs(observed[1] - close) > 0.00011:
        raise DataError("国证估值收盘价未与交易日行情对应，拒绝猜测估值日期")
    pe, pb = number(record.get("peDynamic")), number(record.get("pb"))
    if pe is None or pe <= 0 or pb is None or pb <= 0:
        raise DataError("国证估值快照 PE/PB 无有效正值")
    source = {"id": "cnindex-running-dynamic", "name": "国证指数官方当前估值", "url":
              "https://www.cnindex.com.cn/module/index-detail.html?act_menu=1&indexCode=" + spec["code"]}
    return {"rows": [{"date": date, "pe": pe, "pb": pb, "dy": None}], "source": source,
            "roe_method": "pb_pe_proxy", "metric_sources": {
                "pe": {**source, "basis": "动态市盈率 peDynamic"},
                "pb": {**source, "basis": "市净率 pb"},
                "roe": {**source, "basis": "同日 PB ÷ 动态 PE × 100 推算"}},
            "notes": ["国证当前估值日期经 queryDay 和同日收盘价双重核对。",
                      "国证指数汇总接口提供最新动态 PE、PB，更新成功后按交易日累积。",
                      "国证动态 PE 与中证滚动 PE 口径不同；各指数保留各自固定来源，未跨源拼接。",
                      "国证最新汇总接口无股息率字段，可查看页面中其它已取得的估值口径。"],
            "history_complete": {k: False for k in METRICS},
            "history_gaps": {k: ["当前估值仅提供最新日，后续逐日累积"] for k in METRICS}}


def _csi_dividends(spec: dict) -> dict:
    try:
        import xlrd
    except ImportError as exc:
        raise DataError("未安装可选依赖 xlrd；运行 pip install -r requirements-indices.txt 可读取官方股息率估值表") from exc
    url = CSI_XLS.format(code=spec["code"])
    binary = fetch(url, timeout=35, retries=1, encoding="latin1").encode("latin1")
    book = xlrd.open_workbook(file_contents=binary)
    sheet = book.sheet_by_index(0)
    if sheet.ncols < 10 or "D/P1" not in str(sheet.cell_value(0, 8)):
        raise DataError("中证股息率表表头发生变化")
    rows = []
    for i in range(1, sheet.nrows):
        raw_date = sheet.cell_value(i, 0)
        if isinstance(raw_date, (int, float)):
            raw_date = str(int(raw_date))
        raw_code = str(sheet.cell_value(i, 1)).split(".")[0].zfill(6)
        if raw_code != spec["code"]:
            raise DataError("中证估值表指数代码不匹配")
        date = day(raw_date)
        value = number(sheet.cell_value(i, 8))
        if value is not None and value >= 0:
            rows.append({"date": date, "dy": value})
    if not rows:
        raise DataError("中证股息率表为空")
    return {"rows": sorted(rows, key=lambda r: r["date"]), "source": {
            "name": "中证指数估值表：股息率 1（总股本）", "url": url, "basis": "D/P1，总股本口径，单位 %"},
            "notes": ["股息率来自官方估值表 D/P1（总股本）；首次仅能取得最近约 20 个交易日，之后逐日累积。",
                      "PE 与股息率各自保留固定来源口径，未使用估值表的 PE1/PE2。"]}


def load_valuation_csv(path: Path) -> dict[str, dict]:
    """Import one consistent PE/PB/dividend-yield basis per index.

    CSV percentages use percent units (3 means 3%). The optional reported ROE
    column is not used: ROE is always recomputed from the imported same-day pair
    so a provider's separately reported ROE cannot silently change the basis.
    """
    grouped = {}
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        required = {"code", "date", "pe", "pb", "dy"}
        if not required.issubset(reader.fieldnames or []):
            raise DataError("估值 CSV 必须包含 code,date,pe,pb,dy；股息率使用百分数")
        for line_number, row in enumerate(reader, start=2):
            code = str(row.get("code") or "").strip()
            if code not in BY_CODE:
                raise DataError("CSV 第 %d 行指数代码无效：%s；保留 6 位代码前导零" % (line_number, code))
            for key in METRICS:
                raw = row.get(key)
                if raw not in (None, "", "--", "-") and number(raw) is None:
                    raise DataError("CSV 第 %d 行 %s 不是有效数字" % (line_number, key))
            grouped.setdefault(code, []).append(row)
    result = {}
    for code, rows in grouped.items():
        normalized = normalize_valuations(rows)
        if not normalized:
            raise DataError("CSV %s 没有有效交易日估值" % code)
        result[code] = {"rows": normalized, "roe_method": "pb_pe_proxy", "source": {
            "id": "csv:" + path.name, "name": "导入估值 CSV：" + path.name, "url": "",
            "basis": "用户提供的同口径 PE/PB/股息率序列；股息率使用百分数"},
            "notes": ["估值由本地 CSV 导入；数据来源和 PE/PB/股息率口径须与导出方核对。",
                      "CSV 的可选 ROE 列不参与推算；本模块 ROE 固定为同日 PB ÷ PE × 100。"]}
    if not result:
        raise DataError("估值 CSV 为空")
    return result


def coverage(rows: list[dict], key: str | None = None) -> dict:
    valid = [r for r in rows if key is None or r.get(key) is not None]
    return {"start": valid[0]["date"] if valid else None,
            "end": valid[-1]["date"] if valid else None, "count": len(valid)}


def manifest_item(payload: dict) -> dict:
    prices = payload.get("prices") or []
    valuations = payload.get("valuations") or []
    last = prices[-1] if prices else {}
    valuation = next((r for r in reversed(valuations) if r["date"] == last.get("date")), {})
    previous = prices[-2]["close"] if len(prices) > 1 else None
    latest = {"date": last.get("date"), "close": last.get("close"),
              "pct": round((last["close"] / previous - 1) * 100, 6) if previous else None,
              "valuation_date": valuation.get("date")}
    latest.update({key: valuation.get(key) for key in METRICS})
    result = {"code": payload["code"], "name": payload["name"], "market": payload["market"],
              "path": "data/indices/" + payload["code"] + ".json", "latest": latest,
              "price": coverage(prices), "metrics": {k: coverage(valuations, k) for k in METRICS},
              "roe_method": payload.get("roe_method", "pb_pe_proxy")}
    if payload.get("valuation_sets"):
        result["valuation_sets"] = {
            key: {"label": series["label"],
                  "metrics": {metric: coverage(series["valuations"], metric) for metric in METRICS}}
            for key, series in payload["valuation_sets"].items()
        }
    for key in ("refresh_error", "refresh_errors", "notes"):
        if payload.get(key):
            result[key] = payload[key]
    return result


def update_index(spec: dict, data_dir: Path, *, force: bool = False,
                 today: str | None = None, expected_date: str | None = None,
                 valuation_override: dict | None = None,
                 valuations_only: bool = False, refresh_public: bool = False,
                 rqdata=None) -> dict:
    path = data_dir / "indices" / (spec["code"] + ".json")
    saved = load_json(path)
    if saved and saved.get("code") != spec["code"]:
        raise DataError("缓存指数代码不匹配")
    old_prices = normalize_prices(saved.get("prices") or [])
    old_valuations = normalize_valuations(saved.get("valuations") or [], saved.get("roe_method", "pb_pe_proxy"))
    now = dt.datetime.now(CST).isoformat(timespec="seconds")
    today = day(today or now[:10])
    result = {"schema_version": 1, **spec, "updated_at": now,
              "prices": old_prices, "valuations": old_valuations,
              "price_source": saved.get("price_source") or {},
              "valuation_source": saved.get("valuation_source") or {},
              "roe_method": saved.get("roe_method", "pb_pe_proxy"),
              "metric_sources": saved.get("metric_sources") or {}, "notes": [], "volume_unit": "股",
              "valuation_sets": dict(saved.get("valuation_sets") or {}),
              "history_complete": dict(saved.get("history_complete") or {}),
              "history_gaps": dict(saved.get("history_gaps") or {})}
    for timestamp in ("prices_refreshed_at", "valuations_refreshed_at"):
        if saved.get(timestamp):
            result[timestamp] = saved[timestamp]
    errors = dict(saved.get("refresh_errors") or {}) if valuations_only else {}
    if valuations_only:
        errors.pop("valuations", None)
    excluded_valuation_dates = set()
    adapters = [("valuations", old_valuations, fetch_valuations, normalize_valuations)]
    if not valuations_only:
        adapters.insert(0, ("prices", old_prices, fetch_prices, normalize_prices))
    for key, old, adapter, normalizer in adapters:
        try:
            begin, end = _date_window(old, force, today)
            incoming = valuation_override if key == "valuations" and valuation_override is not None else adapter(spec, begin, end)
            excluded_valuation_dates.update(incoming.get("excluded_valuation_dates") or [])
            if key == "valuations":
                method = incoming.get("roe_method", "pb_pe_proxy")
                if old and method != result["roe_method"]:
                    raise DataError("估值 ROE 口径发生变化，拒绝直接合并")
                rows = normalizer(incoming.get("rows"), method)
                if valuation_override is None:
                    old_sources = saved.get("metric_sources") or {}
                    new_sources = incoming.get("metric_sources") or {}
                    for metric in METRICS:
                        if (old_sources.get(metric) and new_sources.get(metric)
                                and old_sources[metric] != new_sources[metric]
                                and any(r.get(metric) is not None for r in old)):
                            raise DataError("%s 指标来源或口径发生变化，拒绝混合历史；原缓存已保留" % metric.upper())
            else:
                rows = normalizer(incoming.get("rows"))
            if any(r["date"] > today for r in rows):
                raise DataError("来源返回未来交易日")
            merge_old = old
            old_source = saved.get("valuation_source") or {}
            new_source = incoming.get("source") or {}
            changed_source = key == "valuations" and old and old_source != new_source
            if changed_source:
                # An explicit imported history switches the full basis. Keep the
                # previous observations as an archive, never concatenate bases.
                if valuation_override is None:
                    raise DataError("估值来源口径发生变化，拒绝自动混合历史")
                if not rows:
                    raise DataError("新估值来源为空，已保留旧缓存")
                archive = data_dir / "indices" / "archives" / (spec["code"] + "-" +
                          dt.datetime.now(CST).strftime("%Y%m%dT%H%M%S%f") + ".json")
                atomic_json(archive, {"code": spec["code"], "valuation_source": old_source,
                                     "roe_method": saved.get("roe_method"), "valuations": old})
                merge_old = []
            result[key] = merge_series(merge_old, rows, valuations=key == "valuations",
                                       roe_method=method if key == "valuations" else "pb_pe_proxy")
            source_key = "price_source" if key == "prices" else "valuation_source"
            result[source_key] = incoming.get("source") or {}
            result[key + "_refreshed_at"] = now
            if key == "valuations":
                result["roe_method"] = method
                result["metric_sources"].update(incoming.get("metric_sources") or {})
                if valuation_override is not None:
                    result["metric_sources"] = {k: incoming.get("source") or {} for k in METRICS}
            result["notes"].extend(incoming.get("notes") or [])
            if incoming.get("warnings"):
                warnings = incoming["warnings"]
                errors[key] = "；".join(warnings[:2])
                if len(warnings) > 2:
                    errors[key] += "（共 %d 条，明细见历史缺口）" % len(warnings)
            statuses = incoming.get("history_complete", True)
            incoming_gaps = incoming.get("history_gaps") or {}
            if key == "prices":
                statuses = {"prices": bool(statuses)}
                incoming_gaps = {"prices": incoming_gaps if isinstance(incoming_gaps, list) else []}
            elif not isinstance(statuses, dict):
                statuses = {metric: bool(statuses) for metric in METRICS}
            for metric, complete in statuses.items():
                previous_gaps = result["history_gaps"].get(metric) or []
                sticky_gap = not force and result["history_complete"].get(metric) is False
                gaps = list(incoming_gaps.get(metric) or [])
                if sticky_gap:
                    gaps = list(dict.fromkeys(previous_gaps + gaps))
                result["history_complete"][metric] = bool(complete) and not sticky_gap
                result["history_gaps"][metric] = gaps
        except Exception as exc:
            errors[key] = str(exc)[:650]
            previous_refresh = saved.get(key + "_refreshed_at")
            if previous_refresh:
                result[key + "_refreshed_at"] = previous_refresh
            # Preserve the saved source notes when a source has failed.
            result["notes"].extend(saved.get("notes") or [])
    if excluded_valuation_dates and valuation_override is None:
        result["valuations"] = [r for r in result["valuations"] if r["date"] not in excluded_valuation_dates]
        result["notes"].append("已同步排除数据源确认的异常估值观测。")
    if refresh_public and result["prices"]:
        refresh_public_valuations(result, force=force)
    if rqdata is not None and result["prices"] and spec["code"] in RQDATA_CODES:
        try:
            previous = result["valuation_sets"].get("rqdata-market-cap", {}).get("valuations") or []
            begin, end = _date_window(previous, force, result["prices"][-1]["date"])
            begin = max(begin, result["prices"][0]["date"])
            merge_public_valuations(result, fetch_rqdata(rqdata, spec, begin, end))
        except Exception:
            result.setdefault("public_refresh_errors", {})["rqdata-market-cap"] = (
                "米筐估值本次未更新，请核对账号权限、日期范围与连通性。已有数据继续保留。"
            )
    if expected_date and result["prices"] and result["prices"][-1]["date"] < expected_date:
        errors.setdefault("prices", "行情仅到 %s，早于系统交易日 %s" %
                          (result["prices"][-1]["date"], expected_date))
    if result["prices"] and result["valuations"] and result["valuations"][-1]["date"] < result["prices"][-1]["date"]:
        errors.setdefault("valuations", "估值仅到 %s，行情到 %s" %
                          (result["valuations"][-1]["date"], result["prices"][-1]["date"]))
    missing = [k.upper() if k != "dy" else "股息率" for k in METRICS
               if not any(r.get(k) is not None for r in result["valuations"])]
    if missing:
        result["notes"].append("未取得可核验的%s历史，相关数值与分位显示为空。" % "、".join(missing))
    if result["roe_method"] == "pb_pe_proxy":
        result["notes"].append("ROE 为同一来源同日 PB ÷ PE × 100 的推算值，不是财报加权净资产收益率。")
    if spec["code"] == "000680":
        result["notes"].append("科创综指为计入分红的全收益指数；2025-01-20 发布，之前为官方回溯数据，基日为 2019-12-31。")
        result["index_info_source"] = {"name": "上交所关于发布科创综指的公告", "url":
            "https://www.sse.com.cn/aboutus/mediacenter/hotandd/c/c_20250108_10767835.shtml"}
    for metric, label in (("prices", "行情"), ("pe", "PE")):
        gaps = result["history_gaps"].get(metric) or []
        if result["history_complete"].get(metric) is False and gaps:
            result["notes"].append(label + "历史不完整：" + "；".join(gaps) + "。增量更新不会清除旧缺口，可用 --force 补抓。")
    result["notes"] = list(dict.fromkeys(result["notes"]))
    if errors:
        result["refresh_errors"] = errors
        result["refresh_error"] = "；".join(("行情：" if k == "prices" else "官方估值：") + v for k, v in errors.items())
    atomic_json(path, result)
    return result


def merge_public_valuations(payload: dict, incoming: dict) -> None:
    """Merge observations only into their own validated valuation series."""
    source = incoming["source"]
    key = source["id"]
    sets = payload.setdefault("valuation_sets", {})
    saved = sets.get(key) or {}
    method = incoming.get("roe_method", "reported")
    if saved and (saved.get("metric_sources") != incoming.get("metric_sources")
                  or saved.get("roe_method") != method):
        raise DataError("补充估值来源或计算口径变更，原序列已保留")
    days = {r["date"] for r in payload["prices"]}
    rows = normalize_valuations(incoming["rows"], method)
    rows = [r for r in rows if r["date"] in days]
    vals = merge_series(saved.get("valuations") or [], rows, valuations=True, roe_method=method)
    sets[key] = {"label": incoming["label"], "valuation_source": source,
                 "metric_sources": incoming.get("metric_sources"), "roe_method": method,
                 "notes": incoming.get("notes") or [], "valuations": vals}


def refresh_public_valuations(payload: dict, *, force: bool = False) -> None:
    code, prices = payload["code"], payload["prices"]
    errors = {}
    providers = []
    if code in index_public.ETF_MARKETS:
        providers.append(("etf-run-equal", lambda: index_public.fetch_etf_run(code, prices)))
    if code in index_public.STOCKCHECK_CODES:
        providers.append(("stockcheck-weekly", lambda: index_public.fetch_stockcheck(code)))
    for key, obtain in providers:
        try:
            saved = payload["valuation_sets"].get(key, {}).get("valuations") or []
            if force or not saved or saved[-1]["date"] < prices[-1]["date"]:
                merge_public_valuations(payload, obtain())
        except Exception as exc:
            errors[key] = key + " 更新：" + str(exc)[:240]
    if errors:
        payload["public_refresh_errors"] = errors


def fetch_rqdata(client, spec: dict, begin: str, end: str) -> dict:
    # RQData returns yield as a fraction. All UI and cache yield fields are percentages.
    code = spec["code"] + (".XSHE" if spec["market"] == "sz" else ".XSHG")
    fields = ["pe_ttm", "pb_lf", "dividend_yield_ttm"]
    frame = client.index_indicator([code], start_date=begin, end_date=end, fields=fields)
    rows = []
    if frame is None:
        raise DataError("米筐未返回数据")
    for r in frame.reset_index().to_dict("records"):
        if r.get("order_book_id") != code:
            raise DataError("米筐响应指数代码不匹配")
        date = day(r.get("trade_date"))
        if not begin <= date <= end:
            raise DataError("米筐响应超出请求日期")
        dy = number(r.get("dividend_yield_ttm"))
        rows.append({"date": date, "pe": r.get("pe_ttm"), "pb": r.get("pb_lf"),
                     "dy": dy * 100 if dy is not None else None})
    url = "https://www.ricequant.com/doc/rqdata/python/indices-mod"
    source = {"id": "rqdata-market-cap", "name": "米筐 RQData 日频估值", "url": url}
    return {"label": "米筐 RQData 市值加权", "source": source, "roe_method": "pb_pe_proxy",
            "metric_sources": {
                "pe": {**source, "basis": "PE-TTM"},
                "pb": {**source, "basis": "PB-LF"},
                "dy": {**source, "basis": "TTM 股息率，原始比例转换为百分数"},
                "roe": {**source, "basis": "同日 PB-LF ÷ PE-TTM × 100%"},
            }, "notes": ["使用本机账号已开通的指数估值数据。"], "rows": rows}


def build_manifest(data_dir: Path, updated_at: str | None = None) -> dict:
    items = []
    for spec in INDEX_SPECS:
        payload = load_json(data_dir / "indices" / (spec["code"] + ".json"))
        if not payload:
            payload = {**spec, "prices": [], "valuations": [], "refresh_error": "尚未初始化，请运行指数更新"}
        items.append(manifest_item(payload))
    manifest = {"schema_version": 1, "updated_at": updated_at or dt.datetime.now(CST).isoformat(timespec="seconds"),
                "items": items,
                "percentile_method": "截至观察日、在所选窗口内，不高于当前值的有效观测数 ÷ 有效观测总数 × 100；各指标独立去除空值。"}
    atomic_json(data_dir / "indices" / "manifest.json", manifest)
    return manifest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--codes", nargs="+", choices=tuple(BY_CODE), help="仅更新指定指数")
    parser.add_argument("--force", action="store_true", help="重取来源可返回的全部历史，仍保留已有日期")
    parser.add_argument("--valuations-only", action="store_true", help="使用已缓存的行情，只更新估值")
    parser.add_argument("--data-dir", type=Path, default=BASE / "data", help="数据根目录（内含 indices 子目录）")
    parser.add_argument("--valuation-csv", type=Path, help="导入同口径估值历史，表头 code,date,pe,pb,dy；dy 单位为百分数")
    parser.add_argument("--rqdata", action="store_true", help="用本机已授权的米筐账号补充日频估值")
    args = parser.parse_args(argv)
    rqdata = None
    if args.rqdata:
        try:
            import rqdatac
            rqdatac.init()
            rqdata = rqdatac
        except Exception:
            parser.error("米筐初始化失败。请先安装 rqdatac，并按米筐文档配置本机授权。")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    expected = load_json(args.data_dir / "snapshot.json").get("date")
    try:
        imports = load_valuation_csv(args.valuation_csv) if args.valuation_csv else {}
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    failed = 0
    for code in args.codes or BY_CODE:
        try:
            payload = update_index(BY_CODE[code], args.data_dir, force=args.force, expected_date=expected,
                                   valuation_override=imports.get(code),
                                   valuations_only=args.valuations_only, refresh_public=True, rqdata=rqdata)
            item = manifest_item(payload)
            if payload.get("refresh_error") or payload.get("public_refresh_errors"):
                failed += 1
            print("%s %s：行情 %s，估值 %s%s" % (code, payload["name"], item["price"]["count"],
                  len(payload["valuations"]), "；" + payload["refresh_error"] if payload.get("refresh_error") else ""), flush=True)
        except Exception as exc:
            failed += 1
            print("%s 更新失败，未覆盖缓存：%s" % (code, str(exc)[:500]), flush=True)
    manifest = build_manifest(args.data_dir)
    if args.rqdata and "000680" in (args.codes or BY_CODE):
        print("000680 不在米筐公开支持清单内，已执行可用的公开估值更新。")
    print("指数模块：%d 个指数，%d 个刷新存在缺口" % (len(manifest["items"]), failed), flush=True)
    # A missing first initialization is actionable; a partial refresh keeps usable series.
    return 1 if not any(item["price"]["count"] for item in manifest["items"]) else 0


if __name__ == "__main__":
    raise SystemExit(main())
