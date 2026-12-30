"""用修复后的前复权日线补算两个市场的周阴线，不改变原有行情和历史快照。"""
import json
import os
from pathlib import Path

from pipeline.kline import weekly_yin_fields


def rebuild_market(folder):
    folder = Path(folder)
    path = folder / "snapshot.json"
    if not path.exists():
        return 0, 0
    snapshot = json.loads(path.read_text(encoding="utf-8"))
    target = snapshot.get("kline_date") or snapshot["date"]
    ready = hits = 0
    for item in snapshot["items"]:
        code = str(item["code"])
        if not code.isdigit() or len(code) not in (5, 6):
            raise ValueError("快照代码无效")
        try:
            payload = json.loads((folder / "kline" / (code + ".json")).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            payload = None
        if isinstance(payload, dict) and str(payload.get("code", code)) == code:
            bars = payload.get("bars") or []
            # K 线可能先于估值刷新，历史重算不使用快照日之后的价格。
            if (isinstance(bars, list) and bars and isinstance(bars[-1], dict)
                    and str(bars[-1].get("d")) > target):
                bars = [bar for bar in bars if not isinstance(bar, dict) or str(bar.get("d", "")) <= target]
            item.update(weekly_yin_fields(bars, target))
        elif not item.get("yin5w_asof") or item["yin5w_asof"] > target:
            item.update(weekly_yin_fields([], target))
        ready += bool(item.get("yin5w_ready"))
        hits += bool(item.get("yin5w_ready") and item.get("yin5w"))
    if ready:
        temp = path.with_suffix(".json.tmp")
        temp.write_text(json.dumps(snapshot, ensure_ascii=False, allow_nan=False), encoding="utf-8")
        os.replace(temp, path)
    return ready, hits


if __name__ == "__main__":
    root = Path(__file__).resolve().parents[1] / "data"
    for name, location in [("A股", root), ("港股通", root / "hk")]:
        count, selected = rebuild_market(location)
        print(f"{name}：周线可用 {count} 只，连续至少 5 周收阴 {selected} 只")
        if not count:
            print(f"::warning::{name}周线缓存不足，保留已有快照")
