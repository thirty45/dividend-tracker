# -*- coding: utf-8 -*-
"""港股通标的每日数据生成：成分/行情/K线/财务指标/分红 -> data/hk/*。

数据源（均无需登录）：
  1) 东财行情 clist（港股通成分 b:DLMK0146,b:DLMK0144，约 620 只）
     字段：现价/涨跌幅/市值/PE_TTM/PB/ROE/行业/上市日期 等
  2) 港股日K：腾讯分段 → 东财 push2his(secid=116.*) → Yahoo（末位）
  3) 东财港股F10 主要指标 RPT_HKF10_FN_MAININDICATOR
     （ROE/EPS/BPS/PE/PB/股息率/每股派息/派息比率/营收/净利等，年报+季报）

输出：
  data/hk/snapshot.json           列表（口径同 A 股 snapshot）
  data/hk/company/<code>.json     个股财务指标 + 年度分红
  data/hk/kline/<code>.json       前复权日K
  data/hk/kline_raw/<code>.json   未复权日K
"""

import datetime
import json
import os
import re
import sys
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, as_completed

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

from pipeline.net import SourceGuard, fetch_json  # noqa: E402
from pipeline.kline import valid_bars, usable_bar, coverage_fields as _coverage_fields, merge_bars as _merge_bars, weekly_yin_fields

CLIST_URL = "https://push2delay.eastmoney.com/api/qt/clist/get"
CLIST_FALLBACK_URL = "https://push2.eastmoney.com/api/qt/clist/get"
KLINE_URL = "https://ifzq.gtimg.cn/appstock/app/fqkline/get"
EM_KLINE_URL = "https://push2his.eastmoney.com/api/qt/stock/kline/get"
YAHOO_URL = "https://query1.finance.yahoo.com/v8/finance/chart/%s.HK"
# 腾讯对 runner 整批 501 时熔断；东财港股日K 作主备用，Yahoo 末位。
TENCENT_GUARD = SourceGuard("腾讯港股K线", max_fail=8)
EM_GUARD = SourceGuard("东财港股K线", max_fail=16, min_interval=0.45, cooldown=30.0)
YAHOO_GUARD = SourceGuard("Yahoo港股K线", max_fail=20, min_interval=0.35, cooldown=30.0)
FIN_URL = "https://datacenter.eastmoney.com/securities/api/data/v1/get"
FS = "b:DLMK0146,b:DLMK0144"          # 港股通(沪)+港股通(深) 成分
UT = "bd1d9ddb04089700cf9c27f6f7426281"
CLIST_FIELDS = ("f2,f3,f5,f6,f8,f9,f12,f14,f15,f16,f17,f18,f20,f21,f23,"
                "f25,f26,f37,f100,f115")
KLINE_START = "19800101"              # 覆盖港股通标的可取得的上市以来历史

# 成分接口偶发 502 时，允许使用上一份快照继续完成其余数据更新。
COMPONENTS_SOURCE = "unknown"
COMPONENTS_ASOF = ""


def _norm_date(s):
    """'YYYYMMDD' -> 'YYYY-MM-DD'；已是横线格式则原样返回。"""
    s = str(s)
    if len(s) == 8 and s.isdigit():
        return "%s-%s-%s" % (s[:4], s[4:6], s[6:8])
    return s


def _error_summary(exc):
    """压缩网络异常信息，避免把完整请求 URL 写入 Actions 日志。"""
    text = str(exc).replace("\n", " ")
    if " -> " in text:
        text = text.rsplit(" -> ", 1)[-1]
    return text[:180] or type(exc).__name__


def _load_cached_components():
    """从上一份港股通快照重建成分行情行，供接口故障时兜底。"""
    path = os.path.join(BASE, "data", "hk", "snapshot.json")
    try:
        with open(path, encoding="utf-8") as f:
            snap = json.load(f)
    except Exception as exc:  # noqa: BLE001
        print("   港股通成分缓存读取失败：%s" % _error_summary(exc),
              file=sys.stderr, flush=True)
        return {}, ""

    rows = {}
    for item in snap.get("items") or []:
        code = str(item.get("code") or "").strip()
        if not code:
            continue
        code = code.zfill(5)
        mv = item.get("mv")
        try:
            mv_raw = float(mv) * 1e8 if mv is not None else None
        except (TypeError, ValueError):
            mv_raw = None
        rows[code] = {
            "f2": item.get("close"),
            "f3": item.get("pct"),
            "f14": item.get("name") or code,
            "f20": mv_raw,
            "f23": item.get("pb"),
            "f25": item.get("ytd"),
            "f26": item.get("list_date"),
            "f100": item.get("industry") or "",
            "f115": item.get("pe"),
        }
    # components_asof 是成分最后一次真实抓取的日期；旧快照没有该字段时才退回 date。
    return rows, str(snap.get("components_asof") or snap.get("date") or "")


def fetch_components():
    """港股通成分行情 -> {code: row}（约 620 只）。"""
    global COMPONENTS_SOURCE, COMPONENTS_ASOF
    COMPONENTS_SOURCE = "unavailable"
    COMPONENTS_ASOF = ""
    params = {
        "pz": 100, "po": 1, "np": 1, "fltt": 2, "invt": 2,
        "ut": UT, "fid": "f12", "fs": FS, "fields": CLIST_FIELDS,
    }
    errors = []
    for base_url in (CLIST_URL, CLIST_FALLBACK_URL):
        rows = {}
        pn = 1
        endpoint_failed = False
        while pn <= 20:
            query = dict(params)
            query["pn"] = pn
            url = base_url + "?" + urllib.parse.urlencode(query)
            try:
                j = fetch_json(url, referer="https://quote.eastmoney.com/",
                               timeout=20, retries=3, delay=1.0)
            except Exception as exc:  # noqa: BLE001
                endpoint_failed = True
                errors.append("%s：%s" % (base_url, _error_summary(exc)))
                print("   港股通成分接口请求失败（第%d页）：%s" %
                      (pn, _error_summary(exc)), file=sys.stderr, flush=True)
                break
            d = (j.get("data") or {}).get("diff") or []
            if not d:
                break
            for r in d:
                code = r.get("f12")
                if code:
                    rows[str(code).zfill(5)] = r
            if len(d) < 100:
                break
            pn += 1
        if rows and not endpoint_failed:
            COMPONENTS_SOURCE = base_url
            COMPONENTS_ASOF = datetime.date.today().isoformat()
            return rows

    rows, asof = _load_cached_components()
    if rows:
        COMPONENTS_SOURCE = "snapshot-cache"
        COMPONENTS_ASOF = asof
        print("   成分接口不可用，使用缓存快照 %s（%d 只）" %
              (asof or "日期未知", len(rows)), file=sys.stderr, flush=True)
        return rows
    if errors:
        print("   港股通成分接口和缓存均不可用：%s" % "；".join(errors),
              file=sys.stderr, flush=True)
    return {}


def _num(v, div=1):
    if v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f / div if div and div != 1 else f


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


def _fetch_tencent_segments(sym, beg, end, qfq):
    """腾讯日 K 分段抓取并去重；qfq=True 时优先读取 qfqday。"""
    end = end or datetime.date.today().strftime("%Y%m%d")
    adj = "qfq" if qfq else ""
    key = "qfqday" if qfq else "day"
    bars = []
    failures = []
    cache_dir = os.path.join(BASE, "data", "hk", "kline_segments")
    os.makedirs(cache_dir, exist_ok=True)
    for beg_d, end_d in _iter_date_windows(beg, end):
        try:
            cache_path = os.path.join(cache_dir, "%s-%s-%s-%s.json" %
                                      (sym, adj or "raw", beg_d, end_d))
            cached = None
            if not qfq and end_d < datetime.date.today().isoformat() and os.path.exists(cache_path):
                try:
                    with open(cache_path, encoding="utf-8") as f:
                        cached = json.load(f)
                except (OSError, ValueError):
                    pass
            if cached is not None:
                bars.extend(cached)
                continue
            time.sleep(0.25)
            j = fetch_json(KLINE_URL, params={
                "param": "%s,day,%s,%s,1000,%s" %
                         (sym, beg_d, end_d, adj)},
                referer="https://gu.qq.com/", timeout=15, retries=2, delay=1.0)
            if j.get("code") not in (None, 0):
                raise RuntimeError("腾讯接口返回错误: %s" % j.get("code"))
            data = (j.get("data") or {}).get(sym) or {}
            rows = data.get(key) or (data.get("day") if qfq else []) or []
            segment_bars = []
            for row in rows:
                if len(row) < 6:
                    continue
                try:
                    segment_bars.append({"d": row[0], "o": float(row[1]),
                                 "c": float(row[2]), "h": float(row[3]),
                                 "l": float(row[4]), "v": float(row[5])})
                except (TypeError, ValueError):
                    continue
            bars.extend(segment_bars)
            # Only raw historical prices are immutable across future corporate actions.
            if segment_bars and not qfq and end_d < datetime.date.today().isoformat():
                with open(cache_path, "w", encoding="utf-8") as f:
                    json.dump(segment_bars, f)
        except Exception as exc:  # noqa: BLE001
            failures.append("%s~%s: %s" % (beg_d, end_d, str(exc)[:160]))
            break  # Fail early instead of continuing a doomed full-history request.
    if failures:
        raise RuntimeError("港股腾讯日K分段失败（%s）" % "；".join(failures[:5]))
    # 区间接口偶发滞后，补抓最近一段；与分段数据合并后仍按日期去重。
    try:
        start = datetime.date.fromisoformat(_norm_date(beg))
        gap_days = (datetime.date.today() - start).days
        gap_count = max(40, min(700, int(gap_days * 1.6) + 30))
    except (TypeError, ValueError):
        gap_count = 700
    try:
        j2 = fetch_json(KLINE_URL, params={
            "param": "%s,day,,,%d,%s" % (sym, gap_count, adj)},
            referer="https://gu.qq.com/", timeout=15, retries=2, delay=1.0)
        data2 = (j2.get("data") or {}).get(sym) or {}
        rows2 = data2.get(key) or (data2.get("day") if qfq else []) or []
        for row in rows2:
            if len(row) < 6:
                continue
            try:
                bars.append({"d": row[0], "o": float(row[1]),
                             "c": float(row[2]), "h": float(row[3]),
                             "l": float(row[4]), "v": float(row[5])})
            except (TypeError, ValueError):
                continue
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError("港股腾讯日K最近段失败: %s" % str(exc)[:240]) from exc
    by_date = {b["d"]: b for b in bars}
    return [by_date[d] for d in sorted(by_date)]


EM_KLINE_HOSTS = (
    "https://push2his.eastmoney.com/api/qt/stock/kline/get",
    "https://89.push2his.eastmoney.com/api/qt/stock/kline/get",
    "https://74.push2his.eastmoney.com/api/qt/stock/kline/get",
)



def _hard_source_error(exc):
    """网络/限流等硬错误才计入熔断；空数据/个股无效是软失败，不拖垮整源。"""
    from pipeline.net import FetchError
    if isinstance(exc, FetchError):
        return True
    msg = str(exc)
    keys = ("HTTPError", "501", "502", "503", "504", "429", "514",
            "请求失败", "RemoteDisconnected", "timed out", "Timeout",
            "Connection", "URLError")
    return any(k in msg for k in keys)


def fetch_hk_kline_em(code, beg=KLINE_START, qfq=True):
    """东财港股日K备用源。secid=116.<5位>；fqt=1 前复权，fqt=0 不复权。

    push2his 偶发断连，主备两个 CDN 主机各试一次再抛错。
    """
    beg_s = str(beg or KLINE_START).replace("-", "")
    if len(beg_s) != 8 or not beg_s.isdigit():
        beg_s = KLINE_START
    end_s = datetime.date.today().strftime("%Y%m%d")
    params = {
        "secid": "116.%s" % str(code).zfill(5),
        "fields1": "f1,f2,f3,f4,f5,f6",
        "fields2": "f51,f52,f53,f54,f55,f56,f57,f58",
        "klt": "101", "fqt": "1" if qfq else "0",
        "beg": beg_s, "end": end_s, "lmt": "1000000",
    }
    EM_GUARD.wait()
    last_err = None
    j = None
    for url in EM_KLINE_HOSTS:
        try:
            j = fetch_json(url, params=params, referer="https://quote.eastmoney.com/",
                           timeout=20, retries=2, delay=1.2)
            break
        except Exception as exc:  # noqa: BLE001
            last_err = exc
            continue
    if j is None:
        raise RuntimeError("东财港股日K请求失败: %s" % str(last_err)[:160]) from last_err
    klines = ((j.get("data") or {}).get("klines")) or []
    bars = []
    for line in klines:
        p = line.split(",")
        if len(p) < 6:
            continue
        try:
            bars.append({"d": p[0], "o": float(p[1]), "c": float(p[2]),
                         "h": float(p[3]), "l": float(p[4]), "v": float(p[5])})
        except (TypeError, ValueError):
            continue
    by_date = {b["d"]: b for b in bars if usable_bar(b)}
    bars = [by_date[d] for d in sorted(by_date)]
    if not valid_bars(bars):
        raise RuntimeError("东财港股日K为空或无效")
    return bars


def fetch_hk_kline_yahoo(code, beg=KLINE_START, qfq=True):
    """Yahoo 港股日K备用源。qfq=True 时按 adjclose/close 比例换算前复权 OHLC。"""
    try:
        start = datetime.datetime.strptime(_norm_date(beg), "%Y-%m-%d")
    except ValueError:
        start = datetime.datetime(1980, 1, 1)
    p1 = int((start - datetime.datetime(1970, 1, 1)).total_seconds())
    p2 = int(time.time()) + 86400
    YAHOO_GUARD.wait()
    sym = code[1:] if len(code) == 5 and code.startswith("0") else code  # 00700 -> 0700.HK
    j = fetch_json(YAHOO_URL % sym,
                   params={"period1": p1, "period2": p2, "interval": "1d", "events": "div,split"},
                   referer="https://finance.yahoo.com/", timeout=20, retries=2, delay=2.0)
    res = ((j.get("chart") or {}).get("result") or [None])[0] or {}
    offset = (res.get("meta") or {}).get("gmtoffset") or 28800
    quote = ((res.get("indicators") or {}).get("quote") or [{}])[0]
    adj = (((res.get("indicators") or {}).get("adjclose") or [{}])[0]).get("adjclose") or []
    bars = []
    for i, ts in enumerate(res.get("timestamp") or []):
        try:
            o, c, h, l = (float(quote[k][i]) for k in ("open", "close", "high", "low"))
            v = float(quote["volume"][i] or 0)
            f = float(adj[i]) / c if qfq and i < len(adj) and adj[i] and c else 1.0
        except (KeyError, IndexError, TypeError, ValueError, ZeroDivisionError):
            continue  # 当天未收盘或停牌的空值
        d = datetime.datetime.fromtimestamp(ts + offset, datetime.timezone.utc).strftime("%Y-%m-%d")
        bars.append({"d": d, "o": round(o * f, 3), "c": round(c * f, 3),
                     "h": round(h * f, 3), "l": round(l * f, 3), "v": v})
    by_date = {b["d"]: b for b in bars if usable_bar(b)}  # 个别脏 bar（h<o 等）逐根剔除
    bars = [by_date[d] for d in sorted(by_date)]
    if not valid_bars(bars):
        raise RuntimeError("Yahoo港股日K为空或无效")
    return bars


def fetch_hk_kline(code, beg=KLINE_START, end=None, qfq=True):
    """港股日K -> bars [{d,o,c,h,l,v}]：腾讯 → 东财 → Yahoo。

    备用源熔断时排队等试探，避免 600+ 只瞬间全跳过；空数据等软失败不计入熔断。
    """
    errors = []
    if TENCENT_GUARD.blocked():
        errors.append("腾讯港股K线已熔断")
    else:
        try:
            bars = _fetch_tencent_segments("hk" + code, beg, end, qfq)
            TENCENT_GUARD.ok()
            return bars
        except Exception as exc:  # noqa: BLE001
            TENCENT_GUARD.fail(exc)
            errors.append("腾讯：%s" % str(exc)[:160])
    # 东财：熔断则立刻改 Yahoo，不等待（runner 上港股东财常整批不可用）。
    if EM_GUARD.blocked():
        errors.append("东财港股K线已熔断")
    else:
        try:
            bars = fetch_hk_kline_em(code, beg, qfq)
            EM_GUARD.ok()
            return bars
        except Exception as exc:  # noqa: BLE001
            if _hard_source_error(exc):
                EM_GUARD.fail(exc)
            errors.append("东财：%s" % str(exc)[:160])
    if not YAHOO_GUARD.await_turn():
        errors.append("Yahoo港股K线已熔断")
        raise RuntimeError("；".join(errors))
    try:
        bars = fetch_hk_kline_yahoo(code, beg, qfq)
    except Exception as exc:  # noqa: BLE001
        if _hard_source_error(exc):
            YAHOO_GUARD.fail(exc)
        errors.append("Yahoo：%s" % str(exc)[:160])
        raise RuntimeError("；".join(errors)) from exc
    YAHOO_GUARD.ok()
    return bars


def fetch_financial(codes, page_size=500):
    """按 in-filter 批量拉 RPT_HKF10_FN_MAININDICATOR。
    返回 {code: [row, ...]}（行按报告期倒序）。"""
    out = {c: [] for c in codes}
    codes = sorted(codes)
    batch = 50
    for i in range(0, len(codes), batch):
        chunk = codes[i:i + batch]
        flt = '(SECUCODE in (%s))' % ",".join('"%s.HK"' % c for c in chunk)
        pn = 1
        while pn <= 8:
            url = FIN_URL + "?" + urllib.parse.urlencode({
                "reportName": "RPT_HKF10_FN_MAININDICATOR",
                "columns": "ALL", "quoteColumns": "",
                "pageNumber": pn, "pageSize": page_size,
                "sortTypes": "-1", "sortColumns": "STD_REPORT_DATE",
                "source": "F10", "client": "PC", "filter": flt,
            })
            try:
                j = fetch_json(url, referer="https://emweb.securities.eastmoney.com/",
                               timeout=25, retries=3, delay=1.0)
            except Exception:  # noqa: BLE001
                break
            rows = ((j.get("result") or {}).get("data")) or []
            if not rows:
                break
            for r in rows:
                c = (r.get("SECURITY_CODE") or "").strip()
                if c in out:
                    out[c].append(r)
            if len(rows) < page_size:
                break
            pn += 1
        if (i // batch + 1) % 5 == 0:
            print("   财务进度 %d/%d..." % (min(i + batch, len(codes)), len(codes)),
                  flush=True)
    return out


def _parse_dps(plan):
    """从分红方案文本解析每股派息（港元）。优先港币口径，人民币兜底。"""
    if not plan:
        return None
    pats = [
        r"相当于每股派([\d.]+)港元",
        r"相当于每股派港币([\d.]+)元",
        r"相当于港币([\d.]+)元",
        r"相当于港元([\d.]+)",
        r"每股派港币([\d.]+)元",
        r"每股派([\d.]+)港元",
        r"每股派港币([\d.]+)",
        r"每股派([\d.]+)港仙",
        r"每10股派港币([\d.]+)元",
    ]
    for p in pats:
        m = re.search(p, plan)
        if m:
            try:
                v = float(m.group(1))
                return v / 100.0 if "港仙" in p else v
            except ValueError:
                return None
    m = re.search(r"每股派人民币([\d.]+)元", plan)
    if m:
        try:
            return float(m.group(1))
        except ValueError:
            return None
    return None


def fetch_dividends(codes):
    """批量拉 RPT_HKF10_MAIN_DIVBASIC 港股分红明细。
    返回 {code: [row, ...]}（按除净日倒序）。"""
    out = {c: [] for c in codes}
    codes = sorted(codes)
    batch = 50
    for i in range(0, len(codes), batch):
        chunk = codes[i:i + batch]
        flt = '(SECURITY_CODE in (%s))(IS_BFP="0")' % ",".join(
            '"%s"' % c for c in chunk)
        pn = 1
        while pn <= 8:
            url = FIN_URL + "?" + urllib.parse.urlencode({
                "reportName": "RPT_HKF10_MAIN_DIVBASIC",
                "columns": "ALL", "quoteColumns": "",
                "pageNumber": pn, "pageSize": 500,
                "sortTypes": "-1,-1", "sortColumns": "NOTICE_DATE,EX_DIVIDEND_DATE",
                "source": "F10", "client": "PC", "filter": flt,
            })
            try:
                j = fetch_json(url, referer="https://emweb.securities.eastmoney.com/",
                               timeout=25, retries=3, delay=1.0)
            except Exception:  # noqa: BLE001
                break
            rows = ((j.get("result") or {}).get("data")) or []
            if not rows:
                break
            for r in rows:
                c = (r.get("SECURITY_CODE") or "").strip()
                if c in out:
                    out[c].append(r)
            if len(rows) < 500:
                break
            pn += 1
    return out


def _pct_from_bars(bars, n):
    if not bars or len(bars) <= n:
        return None
    last, prev = bars[-1].get("c"), bars[-1 - n].get("c")
    if not last or not prev:
        return None
    return round((last - prev) / prev * 100.0, 2)


def _refresh_cached_quote(q, bars):
    """缓存成分兜底时，用腾讯日 K 的最新收盘价修正报价字段。"""
    if COMPONENTS_SOURCE != "snapshot-cache" or not bars:
        return
    last = bars[-1]
    close = last.get("c")
    if close is None:
        return
    q["f2"] = close
    if len(bars) >= 2:
        previous = bars[-2].get("c")
        if previous:
            q["f3"] = round((close - previous) / previous * 100.0, 2)


def _streak(bars, n, mode):
    """mode: down(收跌)/yin(收阴)/yang(收阳)。数据不足返回 False。"""
    if not bars or len(bars) < n + (0 if mode != "down" else 1):
        return False
    if mode == "down":
        seg = bars[-(n + 1):]
        return all(seg[i]["c"] < seg[i - 1]["c"] for i in range(1, len(seg)))
    seg = bars[-n:]
    if mode == "yin":
        return all(b["c"] < b["o"] for b in seg)
    return all(b["c"] > b["o"] for b in seg)


def _boll_lower(bars, n=20, k=2.0):
    closes = [b.get("c") for b in bars]
    out = [None] * len(bars)
    for i in range(len(bars)):
        if i + 1 < n:
            continue
        win = closes[i - n + 1:i + 1]
        if any(c is None for c in win):
            continue
        m = sum(win) / n
        var = sum((x - m) ** 2 for x in win) / n
        out[i] = m - k * (var ** 0.5)
    return out


def _streak_below_boll(bars, n=5, period=20, k=2.0):
    if not bars or len(bars) < period + n - 1:
        return False
    lowers = _boll_lower(bars, period, k)
    return all(lowers[i] is not None and bars[i]["c"] < lowers[i]
               for i in range(len(bars) - n, len(bars)))


def _shift_days(d, days):
    """日期(YYYY-MM-DD 或 YYYYMMDD)平移 N 天 -> YYYYMMDD；异常返回 None。"""
    s = str(d or "").replace("-", "")
    if len(s) != 8 or not s.isdigit():
        return None
    try:
        dt = datetime.date(int(s[:4]), int(s[4:6]), int(s[6:8]))
    except ValueError:
        return None
    return (dt + datetime.timedelta(days=days)).strftime("%Y%m%d")


def _pair_bars_valid(qbars, rbars, target_date):
    """Validate independent HK histories while retaining the existing 7-day window."""
    cutoff = (datetime.date.fromisoformat(target_date) - datetime.timedelta(days=7)).isoformat()
    return valid_bars(qbars, cutoff) and valid_bars(rbars, cutoff)

def _fin_vals(row):
    """把一条主要指标行转成常用字段 dict。"""
    return {
        "date": (row.get("STD_REPORT_DATE") or row.get("REPORT_DATE") or "")[:10],
        "rtype": row.get("REPORT_TYPE") or "",
        "roe": _num(row.get("ROE_AVG")),
        "eps": _num(row.get("BASIC_EPS")),
        "eps_ttm": _num(row.get("EPS_TTM")),
        "bps": _num(row.get("BPS")),
        "pe": _num(row.get("PE_TTM")),
        "pb": _num(row.get("PB_TTM")),
        "revenue": _num(row.get("OPERATE_INCOME"), 1e8),
        "profit": _num(row.get("HOLDER_PROFIT"), 1e8),
        "gross_margin": _num(row.get("GROSS_PROFIT_RATIO")),
        "net_margin": _num(row.get("NET_PROFIT_RATIO")),
        "debt_ratio": _num(row.get("DEBT_ASSET_RATIO")),
        "roa": _num(row.get("ROA")),
        "roic": _num(row.get("ROIC_YEARLY")),
        "dps": _num(row.get("DPS_HKD")),
        "div_rate": _num(row.get("DIVIDEND_RATE")),
        "div_ratio": _num(row.get("DIVI_RATIO")),
    }


def build():
    if sys.stdout and hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    today = datetime.date.today().isoformat()
    now = datetime.datetime.now().isoformat(timespec="seconds")
    data_root = os.path.join(BASE, "data", "hk")
    kdir = os.path.join(data_root, "kline")
    rdir = os.path.join(data_root, "kline_raw")
    cdir = os.path.join(data_root, "company")
    for d in (kdir, rdir, cdir):
        os.makedirs(d, exist_ok=True)

    print("1/4 抓取港股通成分行情 ...", flush=True)
    comps = fetch_components()
    print("   港股通 %d 只（来源：%s）" %
          (len(comps), COMPONENTS_SOURCE), flush=True)
    if not comps:
        print("成分抓取失败，退出")
        return 1
    if COMPONENTS_SOURCE == "snapshot-cache":
        print("   注意：成分缓存日期 %s；将用最新 K 线修正收盘价和涨跌幅" %
              (COMPONENTS_ASOF or "未知"), flush=True)

    print("2/4 抓取K线(并发) ...", flush=True)
    codes = sorted(comps.keys())
    klines = {}
    raws = {}
    full_dates = {}
    failed_codes = set()
    old_by_code = {}
    done = [0]
    latest_cutoff = (datetime.date.today() - datetime.timedelta(days=7)).isoformat()
    todo = []          # (code, 已有qfq bars, 已有raw bars, 是否全量, full_date)
    full_interval = 7
    for c in codes:
        ab = rb = None
        af = rf = ""
        ac = rc = False
        pa = os.path.join(kdir, c + ".json")
        pr = os.path.join(rdir, c + ".json")
        if os.path.exists(pa):
            try:
                with open(pa, encoding="utf-8") as f:
                    old = json.load(f)
                ab = old.get("bars") or []
                af = old.get("full_date") or ""
                ac = bool(old.get("coverage_complete")
                          and old.get("coverage_start")
                          and old.get("coverage_end"))
            except Exception:  # noqa: BLE001
                ab = None
        if os.path.exists(pr):
            try:
                with open(pr, encoding="utf-8") as f:
                    old = json.load(f)
                rb = old.get("bars") or []
                rf = old.get("full_date") or ""
                rc = bool(old.get("coverage_complete")
                          and old.get("coverage_start")
                          and old.get("coverage_end"))
            except Exception:  # noqa: BLE001
                rb = None
        cur = (ac and rc and ab and rb and ab[-1].get("d", "") >= today
               and rb[-1].get("d", "") >= today)
        if cur:
            klines[c], raws[c] = ab, rb
            full_dates[c] = af or rf or today
            continue
        # Legacy caches still provide useful history; missing metadata is not
        # a reason to download decades again. Scheduled updates are incremental.
        need_full = not ab or not rb
        todo.append((c, ab or [], rb or [], need_full, af or rf or today))
        old_by_code[c] = (ab or [], rb or [], af or rf or today)

    def _pair(item):
        c, ab, rb, need_full, full_date = item
        listed = _shift_days(comps[c].get("f26"), 0)
        beg = max(KLINE_START, listed) if listed else KLINE_START
        if not need_full and ab:
            beg = _shift_days(ab[-1]["d"], -15) or beg
        bars = fetch_hk_kline(c, beg=beg, qfq=True)
        rbeg = beg
        if not need_full and rb:
            rbeg = _shift_days(rb[-1]["d"], -15) or rbeg
        rbars = fetch_hk_kline(c, beg=rbeg, qfq=False)
        if not _pair_bars_valid(bars, rbars, today):
            raise RuntimeError("前复权/不复权K线为空、不连续或首尾日期不一致")
        if not need_full and ab:
            prior = {b["d"]: b for b in ab}
            ratios = [b["c"] / prior[b["d"]]["c"] for b in bars
                      if b["d"] in prior and prior[b["d"]].get("c")]
            if ratios:
                ratios.sort()
                factor = ratios[len(ratios) // 2]
                if abs(factor - 1) > 0.0001:
                    # A single factor must explain the overlap, otherwise retain
                    # the original files rather than combine incompatible prices.
                    if any(abs(r / factor - 1) > 0.01 for r in ratios):
                        raise RuntimeError("复权比例不一致，保留缓存等待复核")
                    ab = [dict(b, **{k: b[k] * factor for k in ("o", "h", "l", "c")})
                          for b in ab]
        merged = _merge_bars([] if need_full else ab, bars)
        merged_raw = _merge_bars([] if need_full else rb, rbars)
        full = today if need_full else full_date
        return c, merged, merged_raw, full

    with ThreadPoolExecutor(max_workers=4) as ex:
        futs = {ex.submit(_pair, item): item[0] for item in todo}
        for fut in as_completed(futs):
            c = futs[fut]
            try:
                c2, bars, rbars, full_date = fut.result()
            except Exception as exc:  # noqa: BLE001
                c2 = c
                bars, rbars, full_date = old_by_code.get(c, ([], [], today))
                failed_codes.add(c)
                print("   K线失败 %s（保留原文件）：%s" %
                      (c, str(exc)[:240]), flush=True)
            klines[c2], raws[c2] = bars, rbars
            full_dates[c2] = full_date
            done[0] += 1
            if done[0] % 100 == 0:
                print("   K线进度 %d/%d" % (done[0], len(codes)), flush=True)
    # 边抓边写
    with ThreadPoolExecutor(max_workers=16) as ex:
        def _write(c):
            if c in failed_codes:
                return
            with open(os.path.join(kdir, c + ".json"), "w", encoding="utf-8") as f:
                bars = klines.get(c, [])
                payload = {"code": c, "name": comps[c].get("f14", ""),
                           "date": today, "updated": now,
                           "full_date": full_dates.get(c, today), "bars": bars}
                payload.update(_coverage_fields(bars, latest_cutoff))
                json.dump(payload, f, ensure_ascii=False)
            with open(os.path.join(rdir, c + ".json"), "w", encoding="utf-8") as f:
                bars = raws.get(c, [])
                payload = {"code": c, "name": comps[c].get("f14", ""),
                           "date": today, "updated": now,
                           "full_date": full_dates.get(c, today), "bars": bars}
                payload.update(_coverage_fields(bars, latest_cutoff))
                json.dump(payload, f, ensure_ascii=False)
        list(ex.map(_write, codes))
    fresh = [c for c in codes if c not in failed_codes and klines.get(c)]
    print("   K线完成：需更新 %d 只，成功 %d，失败 %d，原已最新 %d"
          "（腾讯 成功%d/失败%d，东财 成功%d/失败%d，Yahoo 成功%d/失败%d）"
          % (len(todo), len(todo) - len(failed_codes), len(failed_codes), len(codes) - len(todo),
             TENCENT_GUARD.ok_count, TENCENT_GUARD.fail_count,
             EM_GUARD.ok_count, EM_GUARD.fail_count,
             YAHOO_GUARD.ok_count, YAHOO_GUARD.fail_count), flush=True)
    kline_date = max((klines[c][-1]["d"] for c in fresh), default="")
    if todo and len(failed_codes) == len(todo) and COMPONENTS_SOURCE == "snapshot-cache":
        # 成分和K线都没有新数据：不改写快照，避免把旧行情标成今天。
        print("::error title=港股通无新数据::成分接口不可用且 %d 只K线全部失败，保留原快照"
              % len(todo), flush=True)
        return 1
    if failed_codes and os.environ.get("GITHUB_ACTIONS"):
        print("::warning title=港股K线部分失败::%d/%d 只失败，保留原文件"
              % (len(failed_codes), len(todo)), flush=True)

    print("3/4 抓取港股F10主要指标(批量) ...", flush=True)
    fin = fetch_financial(codes)
    have_fin = sum(1 for c in codes if fin.get(c))
    print("   有财务数据 %d/%d" % (have_fin, len(codes)), flush=True)

    print("3.5/4 抓取港股分红明细(批量) ...", flush=True)
    divs = fetch_dividends(codes)
    have_div = sum(1 for c in codes if divs.get(c))
    print("   有分红记录 %d/%d" % (have_div, len(codes)), flush=True)

    print("4/4 组装列表与公司数据 ...", flush=True)
    today_d = datetime.date.today()
    ttm_start = today_d - datetime.timedelta(days=365)
    items = []
    for c in codes:
        q = comps[c]
        bars = klines.get(c) or []
        _refresh_cached_quote(q, bars)
        rows = fin.get(c) or []
        annual = [r for r in rows
                  if (r.get("DATE_TYPE_CODE") or "") == "001"]
        periods = [_fin_vals(r) for r in rows]
        latest_period = None
        if periods:
            latest_period = max(periods, key=lambda x: x["date"] or "")
        # 分红明细：近12个月已实施（除净日口径）合计每股派息 -> 股息率TTM
        records = []
        ttm_dps = 0.0
        for r in (divs.get(c) or []):
            exd = (r.get("EX_DIVIDEND_DATE") or "")[:10].replace("/", "-")
            if len(exd) != 10:
                continue
            try:
                exd_d = datetime.date.fromisoformat(exd)
            except ValueError:
                continue
            dps_v = _parse_dps(r.get("PLAN_EXPLAIN"))
            rec = {
                "year": r.get("YEAR"),
                "type": r.get("REPORT_TYPE") or "",
                "ex_date": exd,
                "pay_date": (r.get("DIVIDEND_DATE") or "")[:10].replace("/", "-"),
                "plan": r.get("PLAN_EXPLAIN") or "",
                "dps": round(dps_v, 4) if dps_v is not None else None,
            }
            records.append(rec)
            if dps_v is not None and exd_d >= ttm_start:
                ttm_dps += dps_v
        records.sort(key=lambda x: x["ex_date"] or "", reverse=True)
        close = _num(q.get("f2"))
        dy = round(ttm_dps / close * 100.0, 2) if (ttm_dps and close) else None
        dps = round(ttm_dps, 4) if ttm_dps else None
        eps_ttm = (latest_period or {}).get("eps_ttm")
        div_ratio = round(ttm_dps / eps_ttm * 100.0, 2) if (ttm_dps and eps_ttm) else None
        item = {
            "code": c,
            "name": q.get("f14") or c,
            "close": _num(q.get("f2")),
            "pct": _num(q.get("f3")),
            "pct_1m": _pct_from_bars(bars, 21),
            "pct_3m": _pct_from_bars(bars, 63),
            "pct_7d": _pct_from_bars(bars, 7),
            "down7": _streak(bars, 7, "down"),
            "yin7": _streak(bars, 7, "yin"),
            "yang7": _streak(bars, 7, "yang"),
            **weekly_yin_fields(bars, kline_date or today),
            "boll5": _streak_below_boll(bars, 5),
            "dy": dy,
            "pe": _num(q.get("f115")),
            "pb": _num(q.get("f23")),
            "mv": round((_num(q.get("f20")) or 0) / 1e8, 2) if _num(q.get("f20")) else None,
            "roe": round((latest_period or {}).get("roe") or 0, 2)
            if (latest_period or {}).get("roe") is not None else None,
            "roe_date": (latest_period or {}).get("date") or "",
            "industry": q.get("f100") or "",
            "list_date": (q.get("f26") or ""),
            "ytd": _num(q.get("f25")),
            "dps": round(dps, 4) if dps is not None else None,
            "div_ratio": round(div_ratio, 2) if div_ratio is not None else None,
            "tags": [],
        }
        items.append(item)
        comp_file = {
            "code": c, "name": item["name"], "updated": now,
            "quote": {
                "close": item["close"], "pct": item["pct"], "mv": item["mv"],
                "pe": item["pe"], "pb": item["pb"], "industry": item["industry"],
                "list_date": item["list_date"], "ytd": item["ytd"],
            },
            "financial": {"periods": periods},
            "dividend": {
                "ttm_dps": dps, "ttm_div_ratio": div_ratio, "dy": dy,
                "records": records,
            },
        }
        with open(os.path.join(cdir, c + ".json"), "w", encoding="utf-8") as f:
            json.dump(comp_file, f, ensure_ascii=False)

    items.sort(key=lambda x: (x.get("dy") is None, -(x.get("dy") or 0)))
    # date = 行情真实日期：成分实时抓到时为今天；用缓存成分时取K线最新日期。
    data_date = today if COMPONENTS_SOURCE != "snapshot-cache" else (kline_date or COMPONENTS_ASOF)
    snap = {"date": data_date, "updated_at": now, "total": len(items),
            "market": "港股通", "components_source": COMPONENTS_SOURCE,
            "components_asof": COMPONENTS_ASOF, "kline_date": kline_date,
            "kline_failed": len(failed_codes), "items": items}
    with open(os.path.join(data_root, "snapshot.json"), "w", encoding="utf-8") as f:
        json.dump(snap, f, ensure_ascii=False)
    print("已写 data/hk/snapshot.json | 港股通 %d 只" % len(items), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(build())
