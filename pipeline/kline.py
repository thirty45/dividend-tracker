"""Shared validation and cache metadata for independently adjusted K-lines."""
import datetime
import json
import math
from pathlib import Path


def usable_bar(bar, tolerance=0.010001):
    """One bar has a real date and OHLC within a single price tick."""
    try:
        date = bar["d"]
        if not isinstance(date, str) or len(date) != 10:
            return False
        if datetime.date.fromisoformat(date).isoformat() != date:
            return False
        if any(isinstance(bar[k], bool) or not isinstance(bar[k], (int, float))
               for k in ("o", "c", "h", "l", "v")):
            return False
        o, c, h, l, v = (bar[k] for k in ("o", "c", "h", "l", "v"))
        if not all(math.isfinite(x) for x in (o, c, h, l, v)):
            return False
        # Independently rounded adjusted OHLC can differ by one price tick.
        if h < max(o, c, l) - tolerance or l > min(o, c, h) + tolerance or v < 0:
            return False
        return True
    except (KeyError, TypeError, ValueError, OverflowError):
        return False


def valid_bars(bars, min_date=None, tolerance=0.010001):
    if not isinstance(bars, list) or not bars:
        return False
    previous = ""
    try:
        for bar in bars:
            date = bar["d"]
            if not isinstance(date, str) or date <= previous or not usable_bar(bar, tolerance):
                return False
            previous = date
        return min_date is None or previous >= min_date
    except (KeyError, TypeError, ValueError, OverflowError):
        return False


def read_series(path):
    try:
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
        return payload if isinstance(payload, dict) and valid_bars(payload.get("bars")) else None
    except (OSError, ValueError, TypeError):
        return None


class KlineBars(list):
    """Bars from one fetch, plus whether the requested span was fully read."""

    def __init__(self, bars, history_complete=True, gaps=None):
        list.__init__(self, bars)
        self.history_complete = bool(history_complete)
        self.gaps = list(gaps or [])


def fetched_span_complete(bars):
    """Plain lists are complete; a fetch that skipped an unavailable window is not."""
    return getattr(bars, "history_complete", True) is not False


def history_complete(payload):
    """Historical completeness is independent of the next trading day's freshness."""
    if not isinstance(payload, dict) or payload.get("history_complete") is False:
        return False
    bars = payload.get("bars")
    return bool(valid_bars(bars) and payload.get("coverage_complete")
                and payload.get("coverage_start") == bars[0]["d"]
                and payload.get("coverage_end") == bars[-1]["d"])


def coverage_fields(bars, target_date):
    return {
        "coverage_start": bars[0]["d"] if bars else "",
        "coverage_end": bars[-1]["d"] if bars else "",
        "coverage_complete": valid_bars(bars, target_date),
    }


def merge_bars(old, new, keep=0):
    by_date = {b["d"]: b for b in old or []}
    by_date.update((b["d"], b) for b in new or [])
    bars = [by_date[d] for d in sorted(by_date)]
    return bars[-keep:] if keep else bars


def align_adjusted_history(old, new):
    """Align old adjusted prices only when overlap supports a single factor."""
    prior = {b["d"]: b for b in old}
    ratios = sorted(b["c"] / prior[b["d"]]["c"] for b in new
                    if b["d"] in prior and prior[b["d"]]["c"] != 0)
    if not ratios:
        raise ValueError("前复权增量缺少重叠价格，需重新核验完整历史")
    factor = ratios[len(ratios) // 2]
    if factor <= 0 or any(abs(r / factor - 1) > 0.01 for r in ratios):
        raise ValueError("前复权重叠比例不一致，需重新核验完整历史")
    if abs(factor - 1) <= 0.0001:
        return old
    return [dict(b, **{k: b[k] * factor for k in ("o", "c", "h", "l")}) for b in old]


def weekly_yin_fields(bars, asof=None):
    """前复权日K按ISO交易周聚合；含未结束的最新周，至少5根连续阴线。"""
    result = {"yin5w": False, "yin_weeks": 0, "pct_5w": None,
              "yin5w_asof": "", "yin5w_ready": False}
    if not valid_bars(bars):
        return result
    result["yin5w_asof"] = bars[-1]["d"]
    if asof:
        current = datetime.date.fromisoformat(asof)
        last = datetime.date.fromisoformat(bars[-1]["d"])
        if last > current or last.isocalendar()[:2] != current.isocalendar()[:2]:
            return result
    weeks = []
    for bar in bars:
        key = datetime.date.fromisoformat(bar["d"]).isocalendar()[:2]
        if not weeks or weeks[-1][0] != key:
            weeks.append([key, bar["o"], bar["c"]])
        else:
            weeks[-1][2] = bar["c"]
    if len(weeks) < 5 or any(w[1] <= 0 or w[2] <= 0 for w in weeks[-5:]):
        return result
    result["yin5w_ready"] = True
    for _, opening, closing in reversed(weeks):
        if closing >= opening:
            break
        result["yin_weeks"] += 1
    result["yin5w"] = result["yin_weeks"] >= 5
    result["pct_5w"] = round((weeks[-1][2] / weeks[-5][1] - 1) * 100, 2)
    return result
