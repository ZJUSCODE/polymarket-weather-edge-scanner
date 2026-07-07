from __future__ import annotations

from dataclasses import asdict
from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any


def append_paper_snapshot(
    path: str,
    results: list[Any],
    summary: dict[str, Any],
    skipped: list[dict[str, Any]],
) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "captured_at": datetime.now(timezone.utc).isoformat(),
        "mode": "paper_trading",
        "decision": "TRADE" if results else "NO_TRADE",
        "results": [serialize_row(item) for item in results],
        "summary": summary,
        "skipped_count": len(skipped),
    }
    with target.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(payload, separators=(",", ":"), ensure_ascii=False) + "\n")


def serialize_row(item: Any) -> dict[str, Any]:
    if hasattr(item, "__dataclass_fields__"):
        return asdict(item)
    if isinstance(item, dict):
        return dict(item)
    return dict(item.__dict__)


def summarize_paper_history(path: str) -> dict[str, Any]:
    snapshots = []
    target = Path(path)
    if not target.exists():
        return {
            "history": path,
            "snapshots": 0,
            "trade_snapshots": 0,
            "no_trade_snapshots": 0,
            "signals": 0,
            "unique_markets": 0,
        }
    for line in target.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        snapshots.append(json.loads(line))

    signals = [
        row
        for snapshot in snapshots
        for row in (snapshot.get("results") or [])
    ]
    return {
        "history": path,
        "snapshots": len(snapshots),
        "trade_snapshots": sum(1 for item in snapshots if item.get("decision") == "TRADE"),
        "no_trade_snapshots": sum(1 for item in snapshots if item.get("decision") == "NO_TRADE"),
        "signals": len(signals),
        "unique_markets": len({row.get("market_slug") or row.get("market_url") for row in signals}),
        "latest_decision": snapshots[-1].get("decision") if snapshots else None,
        "latest_captured_at": snapshots[-1].get("captured_at") if snapshots else None,
    }
