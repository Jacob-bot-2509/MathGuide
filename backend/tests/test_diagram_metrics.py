"""diagram_metrics:可选 JSONL 台账,长期运行可回看。"""
from __future__ import annotations

import json

import diagram_metrics


def test_record_appends_jsonl(tmp_path, monkeypatch):
    path = tmp_path / "logs" / "diagram.jsonl"
    monkeypatch.setenv("MG_DIAGRAM_METRICS_FILE", str(path))

    diagram_metrics.record("plan", True, "ok", duration_ms=5, points=2)

    lines = path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    event = json.loads(lines[0])
    assert event["kind"] == "plan"
    assert event["ok"] is True
    assert event["reason"] == "ok"
    assert event["duration_ms"] == 5
    assert event["points"] == 2
    assert event["ts"] > 0


def test_read_events_skips_bad_lines_and_limits(tmp_path, monkeypatch):
    path = tmp_path / "diagram.jsonl"
    monkeypatch.setenv("MG_DIAGRAM_METRICS_FILE", str(path))
    diagram_metrics.record("plan", True, "ok", duration_ms=1, points=1)
    diagram_metrics.record("plan", False, "invalid", duration_ms=2, points=0)

    with path.open("a", encoding="utf-8") as handle:
        handle.write("not json\n")
        handle.write("[1, 2]\n")

    events = diagram_metrics.read_events()
    assert len(events) == 2
    assert [event["reason"] for event in events] == ["ok", "invalid"]
    assert diagram_metrics.read_events(limit=1)[0]["reason"] == "invalid"


def test_record_survives_unwritable_metrics_path(tmp_path, monkeypatch):
    path = tmp_path / "metrics-dir"
    path.mkdir()
    monkeypatch.setenv("MG_DIAGRAM_METRICS_FILE", str(path))

    diagram_metrics.record("plan", True, "ok")

    assert diagram_metrics.snapshot()["planCount"] == 1


def test_metrics_file_rotates_at_size_limit(tmp_path, monkeypatch):
    path = tmp_path / "diagram.jsonl"
    monkeypatch.setenv("MG_DIAGRAM_METRICS_FILE", str(path))
    monkeypatch.setenv("MG_DIAGRAM_METRICS_MAX_BYTES", "50")

    diagram_metrics.record("plan", True, "ok", duration_ms=1, points=1)
    diagram_metrics.record("plan", True, "ok", duration_ms=2, points=2)

    backup = tmp_path / "diagram.jsonl.1"
    assert backup.is_file()
    assert len(backup.read_text(encoding="utf-8").splitlines()) == 1
    assert len(path.read_text(encoding="utf-8").splitlines()) == 1


def test_metrics_rotation_can_be_disabled(tmp_path, monkeypatch):
    path = tmp_path / "diagram.jsonl"
    monkeypatch.setenv("MG_DIAGRAM_METRICS_FILE", str(path))
    monkeypatch.setenv("MG_DIAGRAM_METRICS_MAX_BYTES", "0")

    diagram_metrics.record("plan", True, "ok")
    diagram_metrics.record("plan", True, "ok")

    assert not (tmp_path / "diagram.jsonl.1").exists()
    assert len(path.read_text(encoding="utf-8").splitlines()) == 2


def test_read_events_without_file_returns_empty(tmp_path, monkeypatch):
    monkeypatch.setenv("MG_DIAGRAM_METRICS_FILE", str(tmp_path / "missing.jsonl"))
    assert diagram_metrics.read_events() == []
