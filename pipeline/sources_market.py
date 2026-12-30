# -*- coding: utf-8 -*-
"""行情数据源：估值、ROE、分红、K线、板块、指数成分股（东方财富/新浪）。"""

import datetime
import re
import threading

from .net import FetchError, SourceGuard, fetch, fetch_json
from .kline import KlineBars, usable_bar, valid_bars

DC_URL = "https://datacenter.eastmoney.com/securities/api/data/v1/get"
DC_WEB_URL = "https://datacenter-web.eastmoney.com/api/data/v1/get"
CLIST_URL = "https://push2.eastmoney.com/api/qt/clist/get"
KLINE_URL = "https://push2his.eastmoney.com/api/qt/stock/kline/get"
SINA_INDEX_URL = ("http://vip.stock.finance.sina.com.cn/corp/go.php/"
                  "vII_NewestComponent/indexid/%s.phtml")
# 新浪历史K线接口：scale=86400（秒）= 年K线，返回上市以来每年末不复权收盘价。
# 经验证与东财不复权日K线年末收盘价逐项一致，可用于补齐早年（东财K线仅到2019/2021）。
SINA_KLINE_URL = ("https://money.finance.sina.com.cn/quotes_service/"
                  "api/json_v2.php/CN_MarketData.getKLineData")
SINA_QFQ_URL = "https://finance.sina.com.cn/realstock/company/%s/qfq.js"

# 腾讯对 GitHub runner 会整批返回 501；连续整只失败后熔断，改走新浪日K。
TENCENT_GUARD = SourceGuard("腾讯K线", max_fail=8)
SINA_GUARD = SourceGuard("新浪K线", max_fail=8, min_interval=0.2)


def fetch_sina_yearly_close(code):
    """新浪年K线 -> {年份(4位): 年末不复权收盘价}，覆盖上市以来全历史。

    数据源：新浪 CN_MarketData.getKLineData，scale=86400 表示年线。
    返回 dict（含当年至今的"年末"为最新交易日收盘），失败返回空 dict。
    """
    if code.startswith(("6", "9", "5")):
        mkt = "sh"
    else:
        mkt = "sz"
    sym = mkt + code
    try:
        j = fetch_json(
            SINA_KLINE_URL,
            params={"symbol": sym, "scale": "86400", "ma": "no",
                    "datalen": "1023"},
            referer="https://finance.sina.com.cn/",
            timeout=20, retries=3, delay=1.0)
    except Exception:  # noqa: BLE001
        return {}
    if not isinstance(j, list):
        return {}
    out = {}
    for r in j:
        day = (r.get("day") or "")[:4]
        try:
            close = float(r.get("close"))
        except (TypeError, ValueError):
            continue
        if len(day) == 4 and close > 0:
            out[day] = close
    return out


def latest_trade_date():
    """估值数据中心里最新的交易日。

    东财 datacenter 偶发 504 时会抛异常；本函数吞掉异常并依次试
    datacenter / datacenter-web，都失败则返回 None（由调用方兜底）。
    """
    params = {
        "reportName": "RPT_VALUEANALYSIS_DET",
        "columns": "TRADE_DATE",
        "pageSize": "1", "pageNumber": "1",
        "sortColumns": "TRADE_DATE", "sortTypes": "-1",
        "source": "WEB", "client": "WEB",
    }
    errors = []
    for url, label in ((DC_URL, "datacenter"), (DC_WEB_URL, "datacenter-web")):
        try:
            j = fetch_json(url, params=params,
                           referer="https://data.eastmoney.com/",
                           retries=3, delay=1.0)
            data = (j.get("result") or {}).get("data") or []
            if data:
                day = str(data[0].get("TRADE_DATE") or "")[:10]
                if day:
                    if errors:
                        print("   估值交易日改由 %s 取得：%s" % (label, day),
                              flush=True)
                    return day
            errors.append("%s: 空结果" % label)
        except Exception as exc:  # noqa: BLE001
            errors.append("%s: %s" % (label, str(exc)[:160]))
    if errors:
        print("   估值交易日接口失败：%s" % " | ".join(errors), flush=True)
    return None


def fetch_valuation(trade_date=None, page_size=500, progress=None):
    """全市场估值快照（含 PE_TTM、PB_MRQ、总市值、行业板块等）。

    分页请求优先 datacenter，首屏失败时改走 datacenter-web。
    """
    if not trade_date:
        trade_date = latest_trade_date()
    params_base = {
        "reportName": "RPT_VALUEANALYSIS_DET",
        "columns": "ALL",
        "filter": "(TRADE_DATE='%s')" % trade_date,
        "pageSize": str(page_size),
        "sortColumns": "SECURITY_CODE", "sortTypes": "1",
        "source": "WEB", "client": "WEB",
    }
    host = DC_URL
    rows, page = [], 1
    while True:
        params = dict(params_base, pageNumber=str(page))
        try:
            j = fetch_json(host, params=params,
                           referer="https://data.eastmoney.com/",
                           retries=3, delay=1.0)
        except Exception as exc:  # noqa: BLE001
            if host == DC_URL and page == 1:
                print("   估值快照改走 datacenter-web：%s" % str(exc)[:120],
                      flush=True)
                host = DC_WEB_URL
                continue
            raise
        res = j.get("result") or {}
        data = res.get("data") or []
        rows.extend(data)
        pages = res.get("pages") or 0
        if page >= pages or not data:
            break
        page += 1
        if progress:
            progress("估值第 %d/%d 页" % (page, pages))
    return trade_date, rows


def _roe_candidates(today=None):
    today = today or datetime.date.today()
    y = today.year
    return ["%d-06-30" % y, "%d-03-31" % y, "%d-12-31" % (y - 1),
            "%d-09-30" % (y - 1)]


def fetch_roe():
    """最新报告期加权ROE：优先最新报告期，缺失的用更早报告期回填。"""
    merged = {}
    used_date = None
    for rd in _roe_candidates():
        rows, page = [], 1
        while True:
            j = fetch_json(DC_WEB_URL, params={
                "reportName": "RPT_LICO_FN_CPD",
                "columns": "SECURITY_CODE,WEIGHTAVG_ROE",
                "filter": "(REPORTDATE='%s')" % rd,
                "pageSize": "500", "pageNumber": str(page),
                "sortColumns": "SECURITY_CODE", "sortTypes": "1",
                "source": "WEB", "client": "WEB"},
                referer="https://data.eastmoney.com/", retries=4, delay=1.0)
            res = j.get("result") or {}
            data = res.get("data") or []
            if not data:
                break
            rows.extend(data)
            pages = res.get("pages") or 0
            if page >= pages:
                break
            page += 1
        if rows and used_date is None:
            used_date = rd
        for r in rows:
            code = r.get("SECURITY_CODE")
            if code and code not in merged and r.get("WEIGHTAVG_ROE") is not None:
                merged[code] = r["WEIGHTAVG_ROE"]
        if used_date is not None and len(merged) > 5200:
            break
    return used_date, merged


def fetch_annual_profit(year, page_size=500):
    """某完整年度归母净利润 -> {code: PARENT_NETPROFIT}（亏损为负数）。

    数据源：东方财富业绩报表 RPT_LICO_FN_CPD，REPORTDATE 取当年 12-31。
    """
    out = {}
    page = 1
    while True:
        j = fetch_json(DC_WEB_URL, params={
            "reportName": "RPT_LICO_FN_CPD",
            "columns": "SECURITY_CODE,PARENT_NETPROFIT",
            "filter": "(REPORTDATE='%d-12-31')" % year,
            "pageSize": str(page_size), "pageNumber": str(page),
            "sortColumns": "SECURITY_CODE", "sortTypes": "1",
            "source": "WEB", "client": "WEB"},
            referer="https://data.eastmoney.com/", retries=4, delay=1.0)
        res = j.get("result") or {}
        data = res.get("data") or []
        for r in data:
            code = r.get("SECURITY_CODE")
            v = r.get("PARENT_NETPROFIT")
            if code and v is not None:
                out[code] = v
        pages = res.get("pages") or 0
        if page >= pages or not data:
            break
        page += 1
    return out


def fetch_sharebonus(start_date, end_date, page_size=500):
    """近一年已实施分红 -> {code: 每股税前现金分红}。"""
    per_share = {}
    page = 1
    while True:
        j = fetch_json(DC_WEB_URL, params={
            "reportName": "RPT_SHAREBONUS_DET",
            "columns": "SECURITY_CODE,EX_DIVIDEND_DATE,PRETAX_BONUS_RMB",
            "filter": "(EX_DIVIDEND_DATE>='%s')(EX_DIVIDEND_DATE<='%s')"
                      % (start_date, end_date),
            "pageSize": str(page_size), "pageNumber": str(page),
            "sortColumns": "EX_DIVIDEND_DATE", "sortTypes": "1",
            "source": "WEB", "client": "WEB"},
            referer="https://data.eastmoney.com/", retries=4, delay=1.0)
        res = j.get("result") or {}
        data = res.get("data") or []
        for r in data:
            v = r.get("PRETAX_BONUS_RMB")
            if v is None:
                continue
            per_share[r["SECURITY_CODE"]] = (
                per_share.get(r["SECURITY_CODE"], 0.0) + float(v) / 10.0
            )
        pages = res.get("pages") or 0
        if page >= pages or not data:
            break
        page += 1
    return per_share


def fetch_dividends_by_year(start_date, end_date, page_size=500):
    """区间内已实施分红 -> {code: {年份: 每股税前现金分红合计}}。"""
    out = {}
    page = 1
    while True:
        j = fetch_json(DC_WEB_URL, params={
            "reportName": "RPT_SHAREBONUS_DET",
            "columns": "SECURITY_CODE,EX_DIVIDEND_DATE,PRETAX_BONUS_RMB",
            "filter": "(EX_DIVIDEND_DATE>='%s')(EX_DIVIDEND_DATE<='%s')"
                      % (start_date, end_date),
            "pageSize": str(page_size), "pageNumber": str(page),
            "sortColumns": "EX_DIVIDEND_DATE", "sortTypes": "1",
            "source": "WEB", "client": "WEB"},
            referer="https://data.eastmoney.com/", retries=4, delay=1.0)
        res = j.get("result") or {}
        data = res.get("data") or []
        for r in data:
            code = r.get("SECURITY_CODE")
            v = r.get("PRETAX_BONUS_RMB")
            dt = (r.get("EX_DIVIDEND_DATE") or "")[:10]
            if not code or v is None or not dt:
                continue
            year = int(dt[:4])
            per = out.setdefault(code, {})
            per[year] = per.get(year, 0.0) + float(v) / 10.0
        pages = res.get("pages") or 0
        if page >= pages or not data:
            break
        page += 1
    return out


def _tencent_market(code):
    # 92xxxx belongs to Beijing; check it before the broader Shanghai 9 prefix.
    if code.startswith(("8", "4", "92")):
        return "bj"
    return "sh" if code.startswith(("6", "9", "5")) else "sz"


def probe_latest_bar_date(code):
    """腾讯快速探针：返回某只股票最近一根日K线的日期（YYYY-MM-DD）。

    用于判断“K线是否已更新到新的交易日”。东财估值数据可能晚于K线发布，
    因此以K线探针为准决定是否刷新K线文件。
    """
    mkt = _tencent_market(code)
    sym = mkt + code
    try:
        j = fetch_json(
            "https://ifzq.gtimg.cn/appstock/app/fqkline/get",
            params={"param": "%s,day,,,6,qfq" % sym},
            referer="https://gu.qq.com/", timeout=15, retries=2, delay=1.0)
        d = (j.get("data") or {}).get(sym) or {}
        rows = d.get("qfqday") or d.get("day") or []
        if rows:
            return str(rows[-1][0])[:10]
    except Exception:  # noqa: BLE001
        pass
    return None


def fetch_dividend_details(start_date, end_date, page_size=500, require_complete=False):
    """区间内已实施分红明细 -> {code: [{ex_date, record_date, report_date,
    profile, cash_per10}]}。用于K线图上标注除权除息日（S标志）。"""
    out = {}
    page = 1
    expected = None
    records_seen = 0
    while True:
        j = fetch_json(DC_WEB_URL, params={
            "reportName": "RPT_SHAREBONUS_DET",
            "columns": ("SECURITY_CODE,EX_DIVIDEND_DATE,EQUITY_RECORD_DATE,"
                        "REPORT_DATE,IMPL_PLAN_PROFILE,PRETAX_BONUS_RMB" +
                        (",BONUS_RATIO,IT_RATIO" if require_complete else "")),
            "filter": "(EX_DIVIDEND_DATE>='%s')(EX_DIVIDEND_DATE<='%s')"
                      % (start_date, end_date),
            "pageSize": str(page_size), "pageNumber": str(page),
            "sortColumns": "EX_DIVIDEND_DATE,SECURITY_CODE,REPORT_DATE" if require_complete else "EX_DIVIDEND_DATE",
            "sortTypes": "1,1,1" if require_complete else "1",
            "source": "WEB", "client": "WEB"},
            referer="https://data.eastmoney.com/", retries=4, delay=1.0)
        res = j.get("result") or {}
        data = res.get("data") or []
        if require_complete:
            count = res.get("count")
            pages = res.get("pages")
            if (j.get("success") is not True or not isinstance(count, int) or
                    not isinstance(pages, int) or count < 0 or pages != (count + page_size - 1) // page_size or
                    len(data) != min(page_size, max(count - (page - 1) * page_size, 0)) or
                    (expected is not None and count != expected)):
                raise ValueError("除息记录分页不完整，页码 %d" % page)
            expected = count
            records_seen += len(data)
        for r in data:
            code = r.get("SECURITY_CODE")
            ex = (r.get("EX_DIVIDEND_DATE") or "")[:10]
            if not code or not ex:
                continue
            record = {
                "ex_date": ex,
                "record_date": (r.get("EQUITY_RECORD_DATE") or "")[:10],
                "report_date": (r.get("REPORT_DATE") or "")[:10],
                "profile": r.get("IMPL_PLAN_PROFILE") or "",
                "cash_per10": r.get("PRETAX_BONUS_RMB"),
            }
            if require_complete:
                record["bonus_per10"] = r.get("BONUS_RATIO")
                record["transfer_per10"] = r.get("IT_RATIO")
            out.setdefault(code, []).append(record)
        pages = res.get("pages") or 0
        if page >= pages or not data:
            break
        page += 1
    if require_complete and records_seen != expected:
        raise ValueError("除息记录总数与接口不一致")
    return out


def fetch_insider_changes(start_date, direction=1, page_size=500):
    """近一年高管增减持（二级市场买卖类）-> [{code,name,date,holder,position,
    shares,ratio,reason}]，按日期降序。

    数据源：东财数据中心「高管持股变动」RPT_EXECUTIVE_HOLD_CHANGE。
    direction=1 增持（CHANGE_NUM>0），direction=-1 减持（CHANGE_NUM<0）。
    采用“黑名单”排除非市场交易（回购注销/首发上市/股权激励/分红送转/增发上市），
    其余如 竞价交易/集中竞价/二级市场买卖/个人原因减持/大宗交易 等均计入。
    """
    exclude_reasons = ("回购注销", "首发上市", "股权激励实施", "分红送转", "增发上市")
    out = []
    page = 1
    while True:
        sign = ">0" if direction >= 0 else "<0"
        j = fetch_json(DC_WEB_URL, params={
            "reportName": "RPT_EXECUTIVE_HOLD_CHANGE",
            "columns": ("SECURITY_CODE,SECURITY_NAME_ABBR,CHANGE_DATE,"
                        "HOLDER_NAME,EXECUTIVE_NAME,POSITION,CHANGE_NUM,"
                        "CHANGE_RATIO,CHANGE_REASON"),
            "filter": "(CHANGE_DATE>='%s')(CHANGE_NUM%s)" % (start_date, sign),
            "pageSize": str(page_size), "pageNumber": str(page),
            "sortColumns": "CHANGE_DATE", "sortTypes": "-1",
            "source": "WEB", "client": "WEB"},
            referer="https://data.eastmoney.com/", retries=4, delay=1.0)
        res = j.get("result") or {}
        data = res.get("data") or []
        for r in data:
            reason = r.get("CHANGE_REASON") or ""
            if reason in exclude_reasons:
                continue
            out.append({
                "code": r.get("SECURITY_CODE"),
                "name": r.get("SECURITY_NAME_ABBR") or "",
                "date": (r.get("CHANGE_DATE") or "")[:10],
                "holder": r.get("EXECUTIVE_NAME") or r.get("HOLDER_NAME") or "",
                "position": r.get("POSITION") or "",
                "shares": r.get("CHANGE_NUM"),
                "ratio": r.get("CHANGE_RATIO"),
                "reason": reason,
            })
        pages = res.get("pages") or 0
        if page >= pages or not data:
            break
        page += 1
    return out


def fetch_fund_nav(code):
    """天天基金历史净值接口 -> {date, nav, chg}（最新一条，payload 很小）。

    用于每日轻量刷新基金“当天涨跌幅”，无需重新下载 pingzhongdata 大文件。
    """
    try:
        j = fetch_json(
            "https://api.fund.eastmoney.com/f10/lsjz",
            params={"fundCode": code, "pageIndex": "1", "pageSize": "2",
                    "startDate": "", "endDate": ""},
            referer="https://fundf10.eastmoney.com/",
            timeout=15, retries=3, delay=0.5)
        lst = ((j.get("Data") or {}).get("LSJZList")) or []
        for row in lst:
            chg = row.get("JZZZL")
            return {
                "date": row.get("FSRQ") or "",
                "nav": row.get("DWJZ"),
                "chg": float(chg) if chg not in (None, "") else None,
            }
    except Exception:  # noqa: BLE001
        pass
    return None


def _norm_date(s):
    s = str(s)
    if len(s) == 8:
        return "%s-%s-%s" % (s[:4], s[4:6], s[6:])
    return s


KLINE_SEGMENT_DAYS = 900  # 约 640 个交易日，低于腾讯单次约 1000 根上限


def _iter_date_windows(beg, end, chunk_days=KLINE_SEGMENT_DAYS):
    """按自然日切片，避免腾讯区间接口静默截断较早 K 线。"""
    try:
        start = datetime.date.fromisoformat(_norm_date(beg))
        finish = datetime.date.fromisoformat(_norm_date(end))
    except (TypeError, ValueError):
        return
    finish = min(finish, datetime.date.today())
    while start <= finish:
        stop = min(start + datetime.timedelta(days=chunk_days - 1), finish)
        yield start.strftime("%Y-%m-%d"), stop.strftime("%Y-%m-%d")
        start = stop + datetime.timedelta(days=1)


def _is_unavailable(exc):
    """400/404/501 (and Tencent 'Not Implemented') mean this window has no data.

    These are not retried: pipeline.net already stops on the first hard status.
    """
    code = getattr(exc, "code", None)
    if code in (400, 404, 501):
        return True
    text = str(exc)
    if "Not Implemented" in text:
        return True
    return any(marker in text for marker in ("HTTPError 400", "HTTPError 404", "HTTPError 501"))


def _rows_to_bars(rows):
    bars = []
    for row in rows or []:
        if len(row) < 6:
            continue
        try:
            bar = {
                "d": row[0], "o": float(row[1]), "c": float(row[2]),
                "h": float(row[3]), "l": float(row[4]), "v": float(row[5])}
        except (TypeError, ValueError):
            continue
        # Skip a single broken print. An empty or corrupt series still fails later.
        if usable_bar(bar):
            bars.append(bar)
    return bars


def _fetch_tencent_window(sym, beg_d, end_d, qfq):
    adj = "qfq" if qfq else ""
    key = "qfqday" if qfq else "day"
    j = fetch_json(
        "https://ifzq.gtimg.cn/appstock/app/fqkline/get",
        params={"param": "%s,day,%s,%s,1000,%s" % (sym, beg_d, end_d, adj)},
        referer="https://gu.qq.com/", timeout=15, retries=2, delay=1.0)
    if j.get("code") not in (None, 0):
        raise RuntimeError("腾讯历史K线错误: %s" % j.get("msg"))
    data = (j.get("data") or {}).get(sym) or {}
    rows = data.get(key) or (data.get("day") if qfq else []) or []
    return _rows_to_bars(rows)


def _fetch_tencent_count(sym, qfq, count):
    adj = "qfq" if qfq else ""
    key = "qfqday" if qfq else "day"
    j = fetch_json(
        "https://ifzq.gtimg.cn/appstock/app/fqkline/get",
        params={"param": "%s,day,,,%d,%s" % (sym, count, adj)},
        referer="https://gu.qq.com/", timeout=15, retries=2, delay=1.0)
    if j.get("code") not in (None, 0):
        raise RuntimeError("腾讯近期K线错误: %s" % j.get("msg"))
    data = (j.get("data") or {}).get(sym) or {}
    rows = (data.get(key) or data.get("day") or []) if qfq else (data.get("day") or [])
    return _rows_to_bars(rows)


def _segment_failure(hard_gaps, other_gaps):
    err = RuntimeError("腾讯日K分段失败（%s）" % "；".join((hard_gaps + other_gaps)[:5]))
    # A walk that only hit hard 400/404/501 should not be repeated immediately.
    err.unavailable = bool(hard_gaps) and not other_gaps
    return err


def _fetch_tencent_segments(sym, beg, end, qfq):
    """腾讯日K分段抓取并去重；qfq=True时优先读取qfqday。

    早期窗口的 400/404/501 只跳过该窗口，后续窗口和近期请求仍保留可用K线，
    并用 history_complete=False 表示早期历史待补。
    """
    end = end or datetime.date.today().strftime("%Y%m%d")
    bars = []
    hard_gaps = []
    other_gaps = []
    for beg_d, end_d in _iter_date_windows(beg, end):
        try:
            bars.extend(_fetch_tencent_window(sym, beg_d, end_d, qfq))
        except Exception as exc:  # noqa: BLE001
            label = "%s~%s: %s" % (beg_d, end_d, str(exc)[:160])
            if _is_unavailable(exc):
                hard_gaps.append(label)
                continue
            other_gaps.append(label)
            break
    # 补抓最新窗口；已有分段数据时，不因这条冗余请求失败丢弃历史。
    try:
        bars.extend(_fetch_tencent_count(sym, qfq, 700))
    except Exception as exc:  # noqa: BLE001
        if not bars:
            label = "recent: %s" % str(exc)[:160]
            if _is_unavailable(exc):
                hard_gaps.append(label)
            else:
                other_gaps.append(label)
            raise _segment_failure(hard_gaps, other_gaps) from exc
    if not bars:
        raise _segment_failure(hard_gaps, other_gaps)
    by_date = {b["d"]: b for b in bars}
    ordered = [by_date[d] for d in sorted(by_date)]
    return KlineBars(ordered, history_complete=not hard_gaps and not other_gaps,
                     gaps=hard_gaps + other_gaps)


_sina_factor_cache = {}


def _sina_qfq_factors(sym):
    """新浪前复权因子 [(起始日, 因子)]，升序；qfq 价 = 不复权价 / 因子。"""
    if sym in _sina_factor_cache:
        return _sina_factor_cache[sym]
    SINA_GUARD.wait()
    text = fetch(SINA_QFQ_URL % sym, referer="https://finance.sina.com.cn/",
                 timeout=15, retries=2, delay=1.0)
    factors = sorted((d, float(f)) for d, f in re.findall(
        r'"d"\s*:\s*"(\d{4}-\d{2}-\d{2})"\s*,\s*"f"\s*:\s*"([0-9.]+)"', text))
    if not factors and '"total":0' not in text.replace(" ", ""):
        raise RuntimeError("新浪复权因子为空")
    _sina_factor_cache[sym] = factors
    return factors


def _apply_qfq(bars, factors):
    if not factors:
        return bars
    out, i = [], 0
    for b in bars:
        while i + 1 < len(factors) and factors[i + 1][0] <= b["d"]:
            i += 1
        f = factors[i][1] if factors[i][1] > 0 else 1.0
        out.append(dict(b, **{k: round(b[k] / f, 3) for k in ("o", "c", "h", "l")}))
    return out


def fetch_kline_sina(code, beg="19900101", qfq=True):
    """新浪日K备用源：不复权 OHLC（成交量股→手），qfq=True 时用新浪复权因子换算前复权。"""
    sym = _tencent_market(code) + code
    begin = _norm_date(beg)
    try:
        days = (datetime.date.today() - datetime.date.fromisoformat(begin)).days
    except ValueError:
        days = 20000
    datalen = max(30, min(10000, int(days * 0.7) + 30))
    SINA_GUARD.wait()
    rows = fetch_json(SINA_KLINE_URL, params={
        "symbol": sym, "scale": "240", "ma": "no", "datalen": str(datalen)},
        referer="https://finance.sina.com.cn/", timeout=20, retries=2, delay=1.0)
    if not isinstance(rows, list) or not rows:
        raise RuntimeError("新浪日K为空")
    bars = []
    for r in rows:
        try:
            bar = {"d": str(r["day"])[:10], "o": float(r["open"]), "c": float(r["close"]),
                   "h": float(r["high"]), "l": float(r["low"]), "v": float(r["volume"]) / 100.0}
        except (KeyError, TypeError, ValueError):
            continue
        if bar["d"] >= begin and usable_bar(bar):
            bars.append(bar)
    if qfq:
        bars = _apply_qfq(bars, _sina_qfq_factors(sym))
    if not bars:
        raise RuntimeError("新浪日K无有效数据")
    complete = len(rows) < datalen or str(rows[0].get("day", ""))[:10] <= begin
    result = KlineBars(bars, history_complete=complete,
                       gaps=[] if complete else ["新浪日K仅取到 %s 起" % bars[0]["d"]])
    result.source = "sina"
    return result


def _tencent_then_sina(code, tencent_call, sina_beg, qfq, min_date=None):
    """腾讯优先（未熔断时），整只失败或未覆盖 min_date 时切到新浪。"""
    first_err, tbars = None, None
    if TENCENT_GUARD.blocked():
        first_err = RuntimeError("腾讯K线已熔断")
    else:
        try:
            tbars = tencent_call()
            TENCENT_GUARD.ok()
            if min_date is None or (tbars and tbars[-1]["d"] >= min_date):
                return tbars
        except Exception as exc:  # noqa: BLE001
            TENCENT_GUARD.fail(exc)
            first_err = exc
    if SINA_GUARD.blocked():
        sina_err = RuntimeError("新浪K线已熔断")
    else:
        try:
            sbars = fetch_kline_sina(code, sina_beg, qfq)
            SINA_GUARD.ok()
            if tbars and sbars[-1]["d"] <= tbars[-1]["d"]:
                return tbars
            return sbars
        except Exception as exc:  # noqa: BLE001
            SINA_GUARD.fail(exc)
            sina_err = exc
    if tbars:
        return tbars
    err = RuntimeError("腾讯/新浪日K均失败：%s；新浪：%s" % (str(first_err)[:300], str(sina_err)[:160]))
    err.unavailable = bool(getattr(first_err, "unavailable", False))
    raise err from first_err


def fetch_kline_recent(code, qfq=True):
    """仅取近期约700根日K；调用方必须标记早期历史待补，不冒充完整历史。

    根数接口若返回 400/404/501，只再试一个日期窗口，不反复重试同一个 501；
    腾讯整只失败时改用新浪近 1000 天日K。
    """
    beg = (datetime.date.today() - datetime.timedelta(days=1000)).strftime("%Y%m%d")
    bars = _tencent_then_sina(code, lambda: _fetch_kline_recent_tencent(code, qfq), beg, qfq)
    return KlineBars(bars, history_complete=False, gaps=getattr(bars, "gaps", None))


def _fetch_kline_recent_tencent(code, qfq=True):
    sym = _tencent_market(code) + code
    try:
        bars = _fetch_tencent_count(sym, qfq, 700)
    except Exception as exc:  # noqa: BLE001
        if not _is_unavailable(exc):
            raise
        end = datetime.date.today()
        beg = end - datetime.timedelta(days=1000)
        try:
            bars = _fetch_tencent_window(sym, beg.isoformat(), end.isoformat(), qfq)
        except Exception as window_exc:  # noqa: BLE001
            raise window_exc from exc
        if not bars:
            raise FetchError("腾讯近期日期窗口为空", code=getattr(exc, "code", None)) from exc
        return KlineBars(bars, history_complete=False, gaps=[str(exc)[:160]])
    return KlineBars(bars, history_complete=False)


def _fetch_kline_tencent(code, beg, end):
    """腾讯前复权日K线：安全日期分段 + 最近段补抓 + 日期去重。"""
    mkt = _tencent_market(code)
    return _fetch_tencent_segments(mkt + code, beg, end, True)


def _shift_date(s, days):
    """日期字符串(YYYY-MM-DD)平移 N 天（简单按日加减，仅用于抓取窗口，容错即可）。"""
    from datetime import datetime, timedelta
    try:
        dt = datetime.strptime(str(s), "%Y-%m-%d")
    except ValueError:
        return s
    return (dt + timedelta(days=days)).strftime("%Y-%m-%d")


def fetch_raw_ex_open(code, ex_date):
    """取某只股票指定「除权日」的不复权开盘价 —— 配送股折算现金分红用。

    注意：前复权K线会把除权日当天的价格也按「后续分红」调整（如 派能科技
    2024-06-21 真实开盘 40.80，前复权显示 40.24），因此这里必须用不复权数据。
    优先东财 push2his fqt=0 小窗口（带熔断），失败回退腾讯不复权 fqkline。"""
    beg = _shift_date(ex_date, -2)
    end = _shift_date(ex_date, 2)
    # 1) 东财不复权（熔断：连续失败后直接跳过，避免拖慢整体）
    if not _em_blocked():
        markets = [1, 0] if _tencent_market(code) == "sh" else [0, 1]
        for market in markets:
            try:
                j = fetch_json(KLINE_URL, params={
                    "secid": "%d.%s" % (market, code),
                    "fields1": "f1,f2,f3",
                    "fields2": "f51,f52,f53,f54,f55,f56,f57,f58",
                    "klt": "101", "fqt": "0",
                    "beg": _norm_date(beg), "end": _norm_date(end)},
                    referer="https://quote.eastmoney.com/",
                    retries=2, delay=1.0, timeout=15)
                for k in ((j.get("data") or {}).get("klines") or []):
                    p = k.split(",")
                    if len(p) >= 2 and p[0] == ex_date:  # f51日期,f52开
                        try:
                            _em_note(True)
                            return float(p[1])
                        except ValueError:
                            _em_note(True)
                            return None
            except Exception:  # noqa: BLE001
                continue
        _em_note(False)
    # 2) 腾讯不复权 fqkline（fq 参数留空 = 不复权，返回 day 数组）
    mkt = _tencent_market(code)
    try:
        j = fetch_json(
            "https://ifzq.gtimg.cn/appstock/app/fqkline/get",
            params={"param": "%s,day,%s,%s,20,"
                    % (mkt + code, _norm_date(beg), _norm_date(end))},
            referer="https://gu.qq.com/", timeout=15,
            retries=2, delay=1.0)
        d = (j.get("data") or {}).get(mkt + code) or {}
        for row in (d.get("day") or []):
            if len(row) >= 2 and row[0] == ex_date:
                try:
                    return float(row[1])
                except ValueError:
                    return None
    except Exception:  # noqa: BLE001
        pass
    return None


_em_lock = threading.Lock()
_em_fail_streak = 0


def _em_blocked():
    with _em_lock:
        return _em_fail_streak >= 2


def _em_note(ok):
    global _em_fail_streak
    with _em_lock:
        _em_fail_streak = _em_fail_streak + 1 if not ok else 0


def fetch_kline(code, beg="19900101", end="20500101", min_date=None):
    """前复权日K线 -> (name, [dict(d,o,h,l,c,v), ...])。
    优先东方财富，连续失败自动切换腾讯，腾讯熔断/失败再切新浪（新浪复权因子换算）。
    min_date: 期望覆盖到的最新日期；若返回数据未覆盖则视为陈旧，切换到备用源。"""
    if not _em_blocked():
        name, bars = _fetch_kline_em(code, beg, end)
        if valid_bars(bars, min_date):
            _em_note(True)
            return name, bars
        _em_note(False)
    tbars = _tencent_then_sina(code, lambda: _fetch_kline_tencent(code, beg, end), beg, True, min_date)
    if min_date is not None and tbars and tbars[-1]["d"] < min_date:
        print("   警告: %s K线最新仅到 %s（期望 %s）"
              % (code, tbars[-1]["d"], min_date), flush=True)
    return "", tbars


def _fetch_kline_tencent_raw(code, beg, end):
    """腾讯不复权日K线：安全日期分段 + 最近段补抓 + 日期去重。"""
    mkt = _tencent_market(code)
    return _fetch_tencent_segments(mkt + code, beg, end, False)


def fetch_kline_raw(code, beg="19900101", end="20500101", min_date=None):
    """不复权日K线 -> bars。优先东方财富 fqt=0，连续失败回退腾讯 day，再回退新浪日K。"""
    if not _em_blocked():
        markets = [1, 0] if _tencent_market(code) == "sh" else [0, 1]
        for market in markets:
            try:
                j = fetch_json(KLINE_URL, params={
                    "secid": "%d.%s" % (market, code),
                    "fields1": "f1,f2,f3,f4,f5,f6",
                    "fields2": "f51,f52,f53,f54,f55,f56,f57,f58",
                    "klt": "101", "fqt": "0", "beg": beg, "end": end},
                    referer="https://quote.eastmoney.com/",
                    retries=3, delay=1.0, timeout=15)
                klines = (j.get("data") or {}).get("klines") or []
                if klines:
                    bars = []
                    for line in klines:
                        p = line.split(",")
                        if len(p) < 7:
                            continue
                        bars.append({"d": p[0], "o": float(p[1]),
                                     "c": float(p[2]), "h": float(p[3]),
                                     "l": float(p[4]), "v": float(p[5])})
                    if valid_bars(bars, min_date):
                        _em_note(True)
                        return bars
                    _em_note(False)
            except Exception:  # noqa: BLE001
                continue
        _em_note(False)
    tbars = _tencent_then_sina(code, lambda: _fetch_kline_tencent_raw(code, beg, end), beg, False, min_date)
    if min_date is not None and tbars and tbars[-1]["d"] < min_date:
        print("   警告: %s 不复权K线最新仅到 %s（期望 %s）"
              % (code, tbars[-1]["d"], min_date), flush=True)
    return tbars


def _fetch_kline_em(code, beg, end):
    markets = [1, 0] if _tencent_market(code) == "sh" else [0, 1]
    for market in markets:
        try:
            j = fetch_json(KLINE_URL, params={
                "secid": "%d.%s" % (market, code),
                "fields1": "f1,f2,f3,f4,f5,f6",
                "fields2": "f51,f52,f53,f54,f55,f56,f57,f58",
                "klt": "101", "fqt": "1", "beg": beg, "end": end},
                referer="https://quote.eastmoney.com/",
                retries=3, delay=1.0, timeout=15)
            d = j.get("data") or {}
            klines = d.get("klines") or []
            if klines:
                bars = []
                for line in klines:
                    p = line.split(",")
                    if len(p) < 7:
                        continue
                    bars.append({"d": p[0], "o": float(p[1]), "c": float(p[2]),
                                 "h": float(p[3]), "l": float(p[4]),
                                 "v": float(p[5])})
                return d.get("name") or "", bars
        except Exception:  # noqa: BLE001
            continue
    return "", []


def fetch_industry_boards():
    """行业板块列表（含总市值、涨跌幅），按总市值降序。"""
    rows = []
    for pn in range(1, 10):
        j = fetch_json(CLIST_URL, params={
            "pn": str(pn), "pz": "100", "po": "1", "np": "1",
            "fltt": "2", "invt": "2", "fid": "f20", "fs": "m:90+t:2",
            "fields": "f2,f3,f12,f14,f20"},
            referer="https://quote.eastmoney.com/",
            retries=5, delay=2.0, timeout=25)
        diff = (j.get("data") or {}).get("diff") or []
        rows.extend(diff)
        if len(diff) < 100:
            break
    return rows


def fetch_board_constituents(bk_code, max_pages=5):
    """概念/行业板块成分股 -> [(code, name), ...]（失败返回空列表）。"""
    rows = []
    for pn in range(1, max_pages + 1):
        try:
            j = fetch_json(CLIST_URL, params={
                "pn": str(pn), "pz": "100", "po": "1", "np": "1",
                "fltt": "2", "invt": "2", "fid": "f3", "fs": "b:" + bk_code,
                "fields": "f12,f14"},
                referer="https://quote.eastmoney.com/",
                retries=4, delay=2.0, timeout=25)
        except Exception:  # noqa: BLE001
            break
        diff = (j.get("data") or {}).get("diff") or []
        for d in diff:
            if d.get("f12"):
                rows.append((str(d["f12"]), d.get("f14") or ""))
        if len(diff) < 100:
            break
    return rows


def fetch_sina_index(indexid):
    """新浪指数最新成分股 -> [(code, name), ...]。"""
    rows = []
    seen = set()
    page = 1
    while page <= 10:
        params = {"page": str(page)} if page > 1 else None
        text = fetch(SINA_INDEX_URL % indexid, params=params,
                     referer="http://finance.sina.com.cn/",
                     timeout=25, retries=4, delay=1.0)
        found = re.findall(
            r'<div align="center">(\d{6})</div></td>\s*'
            r'<td><div align="center"><a href="[^"]*"[^>]*>([^<]+)</a></div></td>',
            text)
        new = [(c, n) for c, n in found if c not in seen]
        if not new:
            break
        for c, n in new:
            seen.add(c)
            rows.append((c, n))
        page += 1
    return rows
