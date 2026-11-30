"""只读看板数据(供 Streamlit 运维看板复用,也可单独调用)。

直接读 SQLite,不启动 Web 服务;所有查询只读,不修改线上数据。
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import db
import diagram_metrics


def _connect() -> "object":
    db.init()  # 看板可能先于业务模块启动,确保表存在
    conn = db.connect()
    conn.execute("PRAGMA query_only=ON")
    return conn


def overview() -> dict:
    """返回账号、令牌、用量与诊断的汇总数字。"""
    conn = _connect()
    try:
        users = conn.execute("SELECT COUNT(*) AS n FROM users").fetchone()["n"]
        guests = conn.execute(
            "SELECT COUNT(*) AS n FROM users WHERE uid LIKE 'guest-%'").fetchone()["n"]
        tokens = conn.execute("SELECT COUNT(*) AS n FROM tokens").fetchone()["n"]
        usage = conn.execute(
            "SELECT COUNT(*) AS n, COALESCE(SUM(json_extract(doc, '$.reply_len')), 0) AS chars "
            "FROM usage"
        ).fetchone()
        roles = {
            row["role"]: row["n"] for row in conn.execute(
                "SELECT COALESCE(json_extract(doc, '$.role'), 'main') AS role, "
                "COUNT(*) AS n FROM usage GROUP BY role ORDER BY n DESC")
        }
        workspaces = {
            row["workspace"]: row["n"] for row in conn.execute(
                "SELECT COALESCE(json_extract(doc, '$.workspace'), 'learn') AS workspace, "
                "COUNT(*) AS n FROM usage GROUP BY workspace")
        }
        diagnoses = conn.execute("SELECT COUNT(*) AS n FROM diagnoses").fetchone()["n"]
        weak = conn.execute(
            "SELECT COUNT(*) AS n FROM diagnoses WHERE score < 3").fetchone()["n"]
    finally:
        conn.close()
    return {
        "users": int(users),
        "guests": int(guests),
        "tokens": int(tokens),
        "usage_calls": int(usage["n"]),
        "usage_chars": int(usage["chars"] or 0),
        "roles": roles,
        "workspaces": workspaces,
        "diagnoses": int(diagnoses),
        "weak": int(weak),
    }


def weak_points(limit: int = 10) -> list[dict]:
    """每个知识点取最后一次诊断,按分数升序返回薄弱点。"""
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT point_id, score, doc, at FROM diagnoses d "
            "WHERE id = (SELECT MAX(id) FROM diagnoses x "
            "            WHERE x.uid = d.uid AND x.point_id = d.point_id) "
            "AND score < 3 ORDER BY score ASC, at DESC LIMIT ?",
            (limit,),
        ).fetchall()
    finally:
        conn.close()
    return [
        {"pointId": row["point_id"], "score": row["score"], "at": row["at"]}
        for row in rows
    ]


def db_path() -> Path:
    return db.DB_PATH


def diagram_health(events_path: str | Path | None = None,
                   gate_path: str | Path | None = None) -> dict:
    """图解链路健康:JSONL 指标聚合 + 最新门禁摘要。

    路径都从参数或环境变量取;文件不存在时返回零值,看板不因缺文件报错。
    """
    metrics_path = (events_path if events_path is not None
                    else os.getenv("MG_DIAGRAM_METRICS_FILE", "").strip() or None)
    gate_file = (gate_path if gate_path is not None
                 else os.getenv("MG_DIAGRAM_GATE_JSON", "").strip() or None)
    events = diagram_metrics.read_events(metrics_path)
    plans = [event for event in events if event.get("kind") == "plan"]
    ok_durations = [int(event.get("duration_ms") or 0)
                    for event in plans if event.get("ok")]
    gate = None
    if gate_file:
        try:
            payload = json.loads(Path(gate_file).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            payload = None
        if isinstance(payload, dict):
            gate = {
                "generated": str(payload.get("generated") or ""),
                "hardTotal": int(payload.get("hard_total") or 0),
                "failures": len(payload.get("failures") or []),
                "regressions": len(payload.get("regressions") or []),
                "flakes": len(payload.get("flakes") or []),
                "cases": len(payload.get("cases") or {}),
            }
    return {
        "events": len(events),
        "plans": len(plans),
        "planFailures": sum(1 for event in plans if not event.get("ok")),
        "fallbacks": sum(1 for event in events
                         if "fallback" in str(event.get("reason") or "")),
        "avgPlanMs": (round(sum(ok_durations) / len(ok_durations), 1)
                      if ok_durations else 0),
        "points": sum(int(event.get("points") or 0) for event in events),
        "gate": gate,
    }
