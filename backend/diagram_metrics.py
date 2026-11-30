"""图解运行指标:只记阶段、原因、耗时、点数;不记用户身份、问题或回答正文。"""
from __future__ import annotations

import json
import os
import threading
import time
from collections import Counter
from pathlib import Path

from log import get_logger

log = get_logger(__name__)

DEFAULT_MAX_BYTES = 5_000_000

_lock = threading.Lock()
_file_lock = threading.Lock()
_counts: Counter[str] = Counter()
_plan_count = 0
_plan_failures = 0
_total_ms = 0
_total_points = 0


def _events_path() -> Path | None:
    """可选 JSONL 台账:配置 MG_DIAGRAM_METRICS_FILE 才落盘,默认关闭。"""
    raw = os.getenv("MG_DIAGRAM_METRICS_FILE", "").strip()
    return Path(raw) if raw else None


def _max_bytes() -> int:
    """单文件上限;<=0 关闭滚动。默认 5 MB,长期运行不会无限涨。"""
    try:
        return int(os.getenv("MG_DIAGRAM_METRICS_MAX_BYTES", str(DEFAULT_MAX_BYTES)))
    except ValueError:
        return DEFAULT_MAX_BYTES


def _rotate_if_needed(path: Path) -> None:
    limit = _max_bytes()
    if limit <= 0:
        return
    try:
        if path.stat().st_size <= limit:
            return
        path.replace(path.with_name(path.name + ".1"))
    except OSError:
        pass


def _append_event(event: dict) -> None:
    """落盘失败只记日志:指标不能反过来影响出图。"""
    path = _events_path()
    if path is None:
        return
    line = json.dumps(event, ensure_ascii=False) + "\n"
    try:
        with _file_lock:
            path.parent.mkdir(parents=True, exist_ok=True)
            _rotate_if_needed(path)
            with path.open("a", encoding="utf-8") as handle:
                handle.write(line)
    except OSError as exc:
        log.warning(f"[diagram] metrics 落盘失败: {type(exc).__name__}: {exc}")


def record(kind: str, ok: bool = True, reason: str = "",
           duration_ms: int = 0, points: int = 0) -> None:
    global _plan_count, _plan_failures, _total_ms, _total_points
    key = f"{kind}:{'ok' if ok else 'fail'}:{reason or 'none'}"
    with _lock:
        _counts[key] += 1
        if kind == "plan":
            _plan_count += 1
            if not ok:
                _plan_failures += 1
            _total_ms += max(0, duration_ms)
            _total_points += max(0, points)
    _append_event({
        "ts": int(time.time()), "kind": kind, "ok": bool(ok),
        "reason": reason or "none", "duration_ms": max(0, duration_ms),
        "points": max(0, points),
    })
    log.info(f"[diagram] {key} ms={max(0, duration_ms)} points={max(0, points)}")


def read_events(path: str | Path | None = None, limit: int = 0) -> list[dict]:
    """读回 JSONL 台账;坏行跳过,limit>0 只返回最后 limit 条。"""
    target = Path(path) if path is not None else _events_path()
    if target is None or not target.is_file():
        return []
    events: list[dict] = []
    try:
        with target.open("r", encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(event, dict):
                    events.append(event)
    except OSError:
        return []
    if limit > 0:
        events = events[-limit:]
    return events


def snapshot() -> dict:
    with _lock:
        return {
            "counts": dict(_counts),
            "planCount": _plan_count,
            "planFailures": _plan_failures,
            "avgPlanMs": round(_total_ms / _plan_count, 1) if _plan_count else 0,
            "totalPoints": _total_points,
        }


def _escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def prometheus() -> str:
    """Prometheus 文本格式;交给外部抓取,不引入厂商依赖。"""
    with _lock:
        counts = dict(_counts)
        plan_count = _plan_count
        plan_failures = _plan_failures
        avg_ms = round(_total_ms / plan_count, 1) if plan_count else 0
        points = _total_points
    lines = [
        "# HELP mg_diagram_events_total Diagram events by stage/result/reason.",
        "# TYPE mg_diagram_events_total counter",
    ]
    for key, count in sorted(counts.items()):
        parts = key.split(":")
        kind = parts[0] if parts else "unknown"
        result = parts[1] if len(parts) > 1 else "unknown"
        reason = ":".join(parts[2:]) if len(parts) > 2 else "none"
        lines.append(
            f'mg_diagram_events_total{{kind="{_escape(kind)}",'
            f'result="{_escape(result)}",reason="{_escape(reason)}"}} {count}')
    lines.extend([
        "# TYPE mg_diagram_plan_total gauge",
        f"mg_diagram_plan_total {plan_count}",
        "# TYPE mg_diagram_plan_failures_total gauge",
        f"mg_diagram_plan_failures_total {plan_failures}",
        "# TYPE mg_diagram_plan_duration_ms_avg gauge",
        f"mg_diagram_plan_duration_ms_avg {avg_ms}",
        "# TYPE mg_diagram_points_total gauge",
        f"mg_diagram_points_total {points}",
    ])
    return "\n".join(lines) + "\n"


def reset() -> None:
    global _plan_count, _plan_failures, _total_ms, _total_points
    with _lock:
        _counts.clear()
        _plan_count = 0
        _plan_failures = 0
        _total_ms = 0
        _total_points = 0
