"""离线生成首页 1000 交易日收盘价偏离筛选数据。"""

import argparse
import datetime
import json
import math
import os
from pathlib import Path


WINDOW = 1000
BANDS = ((-2.5, -1.7), (-1.0, -0.7))
OUTPUT_NAME = "price_deviation_1000.json"
STATUSES = ("eligible", "insufficient", "invalid", "zero_std", "stale", "missing")


def in_deviation_band(zscore, lower, upper):
    """用原始精度判断闭区间；显示舍入不能改变入选结果。"""
    return math.isfinite(zscore) and lower <= zscore <= upper


def screen_close_deviation(bars, trade_date):
    """检查最近 1000 根前复权日 K 并计算 Z 值，包含末根交易日。

    只使用窗口中的连续 1000 行；坏点、重复日期不跳过补足。前复权价格
    可为负数，但必须是有限数。分子、均值和总体标准差取同一价格序列。
    返回 status，只有 eligible 才包含可展示的统计字段。
    """
    if bars is None or bars == []:
        return {"status": "missing"}
    if not isinstance(bars, list):
        return {"status": "invalid"}
    if len(bars) < WINDOW:
        return {"status": "insufficient"}
    segment = bars[-WINDOW:]
    previous = ""
    closes = []
    try:
        if datetime.date.fromisoformat(trade_date).isoformat() != trade_date:
            return {"status": "invalid"}
        for bar in segment:
            date = bar["d"]
            close = bar["c"]
            if (not isinstance(date, str) or date <= previous
                    or datetime.date.fromisoformat(date).isoformat() != date
                    or isinstance(close, bool) or not isinstance(close, (int, float))
                    or not math.isfinite(close)):
                return {"status": "invalid"}
            previous = date
            closes.append(float(close))
        if previous != trade_date:
            return {"status": "stale"}
        # 常数浮点序列求均值可能产生一个 ULP 的误差，不能把它误判为非零方差。
        if min(closes) == max(closes):
            return {"status": "zero_std"}
        mean = math.fsum(closes) / WINDOW
        variance = math.fsum((close - mean) ** 2 for close in closes) / WINDOW
        std = math.sqrt(variance)
        if not math.isfinite(mean) or not math.isfinite(std):
            return {"status": "invalid"}
        if std == 0:
            return {"status": "zero_std"}
        zscore = (closes[-1] - mean) / std
        if not math.isfinite(zscore):
            return {"status": "invalid"}
    except (KeyError, TypeError, ValueError, OverflowError):
        return {"status": "invalid"}
    return {
        "status": "eligible",
        "date": previous,
        "window_start": segment[0]["d"],
        "samples": WINDOW,
        "close": closes[-1],
        "mean": mean,
        "std": std,
        "zscore": zscore,
    }


def build_price_deviation_payload(items, klines, trade_date):
    """从股票池及前复权日 K 构造全部可计算股票，供首页按区间筛选。"""
    rows = []
    coverage = {"total": 0, **{status: 0 for status in STATUSES}}
    for item in items or []:
        coverage["total"] += 1
        code = str(item.get("code") or "")
        stats = screen_close_deviation((klines or {}).get(code), trade_date)
        coverage[stats["status"]] += 1
        if stats["status"] != "eligible":
            continue
        dy = item.get("dy")
        if (isinstance(dy, bool) or not isinstance(dy, (int, float))
                or not math.isfinite(dy)):
            dy = None
        rows.append({
            "code": code,
            "name": item.get("name") or code,
            "dy": dy,
            **{key: value for key, value in stats.items() if key != "status"},
        })
    rows.sort(key=lambda row: (row["zscore"], row["code"]))
    return {
        "date": trade_date,
        "params": {
            "window": WINDOW,
            "ddof": 0,
            "price_basis": "qfq",
            "bands": [{"min": lower, "max": upper} for lower, upper in BANDS],
        },
        "coverage": coverage,
        "items": rows,
    }


def write_price_deviation_payload(payload, data_root):
    """原子写入独立产物，计算失败时保留已有文件。"""
    output = Path(data_root) / "meta" / OUTPUT_NAME
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.with_suffix(".json.tmp")
    text = json.dumps(payload, ensure_ascii=False, allow_nan=False)
    temporary.write_text(text, encoding="utf-8")
    os.replace(temporary, output)
    return output


def rebuild_price_deviation(data_root, trade_date=None):
    """仅从 snapshot.json 和 kline/*.json 重建，不请求网络。"""
    data_root = Path(data_root)
    snapshot = json.loads((data_root / "snapshot.json").read_text(encoding="utf-8-sig"))
    if not isinstance(snapshot, dict) or not isinstance(snapshot.get("items"), list):
        raise ValueError("股票快照格式不正确")
    trade_date = trade_date or snapshot.get("date")
    if not isinstance(trade_date, str):
        raise ValueError("股票快照缺少交易日")
    klines = {}
    for item in snapshot["items"]:
        code = str(item.get("code") or "")
        # 代码只作为单个文件名使用，拒绝目录分隔符及其他路径字符。
        if not code.isdigit() or len(code) != 6:
            klines[code] = {"invalid_code": True}
            continue
        path = data_root / "kline" / (code + ".json")
        try:
            payload = json.loads(path.read_text(encoding="utf-8-sig"))
            klines[code] = payload.get("bars", {}) if isinstance(payload, dict) else {}
        except FileNotFoundError:
            pass
        except (OSError, ValueError, TypeError):
            klines[code] = {"invalid_file": True}
    payload = build_price_deviation_payload(snapshot["items"], klines, trade_date)
    write_price_deviation_payload(payload, data_root)
    return payload


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-root", type=Path,
                        default=Path(__file__).resolve().parents[1] / "data")
    args = parser.parse_args(argv)
    payload = rebuild_price_deviation(args.data_root)
    print("1000 日偏离筛选：%s · %s" % (payload["date"],
          json.dumps(payload["coverage"], ensure_ascii=False)))
    for lower, upper in BANDS:
        count = sum(in_deviation_band(row["zscore"], lower, upper)
                    for row in payload["items"])
        print("  [%s, %s]：%d 只" % (lower, upper, count))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
