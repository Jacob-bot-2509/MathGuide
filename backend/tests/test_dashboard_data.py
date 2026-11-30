"""dashboard_data:只读汇总查询。"""
from __future__ import annotations

import json

import dashboard_data
import diagnosis
import store
import usage


def _user(uid: str) -> dict:
    return {
        "uid": uid, "phone": None, "password_hash": None,
        "authMethod": "wechat", "nickname": uid, "avatar": "preset:sum",
        "createdAt": "2026-01-01T00:00:00",
    }


def test_empty_overview(temp_store):
    summary = dashboard_data.overview()
    assert summary == {
        "users": 0, "guests": 0, "tokens": 0,
        "usage_calls": 0, "usage_chars": 0, "roles": {}, "workspaces": {},
        "diagnoses": 0, "weak": 0,
    }


def test_overview_counts(temp_store):
    store.create_user(_user("u-1"))
    store.create_user(_user("guest-a"))
    store.issue_token("u-1")
    usage.record(uid="u-1", cmd="", prompt_len=1, reply_len=10,
                 role="main", research=False, ts=1.0)
    usage.record(uid="u-1", cmd="", prompt_len=2, reply_len=5,
                 role="deep", research=True, ts=2.0, workspace="research")
    diagnosis.record("u-1", "set-map", 2, "薄弱", source="self")
    diagnosis.record("u-1", "chain-rule", 4, "已掌握", source="self")

    summary = dashboard_data.overview()
    assert summary["users"] == 2
    assert summary["guests"] == 1
    assert summary["tokens"] == 1
    assert summary["usage_calls"] == 2
    assert summary["usage_chars"] == 15
    assert summary["roles"] == {"main": 1, "deep": 1}
    assert summary["workspaces"] == {"learn": 1, "research": 1}
    assert summary["diagnoses"] == 2
    assert summary["weak"] == 1


def test_weak_points_uses_latest_and_filters(temp_store):
    diagnosis.record("u-1", "set-map", 1, "很差", source="self")
    diagnosis.record("u-1", "set-map", 4, "后来会了", source="self")
    diagnosis.record("u-1", "derivative-def", 2, "薄弱", source="self")
    diagnosis.record("u-2", "chain-rule", 1, "薄弱", source="self")

    rows = dashboard_data.weak_points(limit=5)
    assert {row["pointId"] for row in rows} == {"derivative-def", "chain-rule"}
    assert rows[0]["score"] <= rows[-1]["score"]


def test_diagram_health_without_files(tmp_path):
    health = dashboard_data.diagram_health(
        events_path=tmp_path / "missing.jsonl",
        gate_path=tmp_path / "missing.json")
    assert health == {
        "events": 0, "plans": 0, "planFailures": 0, "fallbacks": 0,
        "avgPlanMs": 0, "points": 0, "gate": None,
    }


def test_diagram_health_aggregates_events_and_gate(tmp_path):
    events = [
        {"kind": "plan", "ok": True, "reason": "ok",
         "duration_ms": 10, "points": 3},
        {"kind": "plan", "ok": False, "reason": "invalid",
         "duration_ms": 40, "points": 0},
        {"kind": "plan", "ok": True, "reason": "exception_fallback",
         "duration_ms": 20, "points": 5},
        {"kind": "render", "ok": True, "reason": "ok",
         "duration_ms": 0, "points": 0},
    ]
    events_path = tmp_path / "diagram.jsonl"
    events_path.write_text(
        "".join(json.dumps(event) + "\n" for event in events), encoding="utf-8")
    gate_path = tmp_path / "gate.json"
    gate_path.write_text(json.dumps({
        "generated": "2026-11-30 20:00:00",
        "hard_total": 0,
        "failures": [],
        "regressions": [],
        "flakes": ["t1: 1.00 -> 0.80"],
        "cases": {"t1-circle-tangent": {"n": 5, "ok": 4, "hard": 0}},
    }), encoding="utf-8")

    health = dashboard_data.diagram_health(events_path, gate_path)

    assert health["events"] == 4
    assert health["plans"] == 3
    assert health["planFailures"] == 1
    assert health["fallbacks"] == 1
    assert health["avgPlanMs"] == 15.0
    assert health["points"] == 8
    assert health["gate"]["hardTotal"] == 0
    assert health["gate"]["cases"] == 1
    assert health["gate"]["flakes"] == 1
