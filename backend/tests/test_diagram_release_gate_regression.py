import json
from types import SimpleNamespace

from tools import diagram_release_gate as gate


def run_gate(monkeypatch, tmp_path, records, *options):
    (tmp_path / "records.jsonl").write_text(
        "".join(json.dumps(record) + "\n" for record in records), encoding="utf-8"
    )
    monkeypatch.setattr(gate.sys, "argv", ["diagram_release_gate", "--out", str(tmp_path), *options])
    monkeypatch.setattr(gate.subprocess, "run", lambda *args, **kwargs: SimpleNamespace(returncode=0))
    return gate.main()


def test_gate_rejects_missing_explicit_case(monkeypatch, tmp_path):
    records = [{"id": "t1-circle-tangent", "ok": True, "hard": []}] * 5
    assert run_gate(monkeypatch, tmp_path, records, "--only", "t1-circle-tangent,t5-steinmetz") == 1


def test_gate_rejects_duplicate_samples(monkeypatch, tmp_path):
    records = [{"id": "t1-circle-tangent", "ok": True, "hard": []}] * 6
    assert run_gate(monkeypatch, tmp_path, records, "--only", "t1-circle-tangent") == 1


def test_gate_rejects_unknown_case_and_invalid_threshold(monkeypatch, tmp_path):
    assert run_gate(monkeypatch, tmp_path, [], "--only", "t1-circle-tangent,typo") == 2
    assert run_gate(monkeypatch, tmp_path, [], "--only", "t1-circle-tangent",
                    "--min-pass-rate", "nan") == 2


def test_gate_rejects_unknown_and_empty_selectors(monkeypatch, tmp_path):
    assert run_gate(monkeypatch, tmp_path, [], "--tier", "1,99") == 2
    assert run_gate(monkeypatch, tmp_path, [], "--tier", ",") == 2
    assert run_gate(monkeypatch, tmp_path, [], "--only", ",") == 2


def test_gate_rejects_empty_output(monkeypatch, tmp_path):
    assert run_gate(monkeypatch, tmp_path, [], "--only", "t1-circle-tangent") == 1


def test_gate_passes_when_all_explicit_cases_are_present(monkeypatch, tmp_path):
    records = [{"id": case, "ok": True, "hard": []} for case in (
        "t1-circle-tangent", "t5-steinmetz"
    ) for _ in range(5)]
    assert run_gate(monkeypatch, tmp_path, records, "--only", "t1-circle-tangent,t5-steinmetz") == 0


def test_gate_rejects_missing_cases_for_tier(monkeypatch, tmp_path):
    records = [{"id": "t1-circle-tangent", "ok": True, "hard": []}] * 5
    assert run_gate(monkeypatch, tmp_path, records, "--tier", "1") == 1


def _baseline(tmp_path, rates):
    path = tmp_path / "baseline.json"
    path.write_text(json.dumps({"cases": {
        case_id: {"n": 5, "ok": round(rate * 5), "hard": 0, "rate": rate}
        for case_id, rate in rates.items()
    }}), encoding="utf-8")
    return str(path)


def _records(case_id, ok_count, hard=()):
    return [{"id": case_id, "ok": index < ok_count,
             "hard": list(hard) if index == 0 else []} for index in range(5)]


def test_gate_baseline_tolerates_one_flake(monkeypatch, tmp_path):
    baseline = _baseline(tmp_path, {"t1-circle-tangent": 1.0})
    assert run_gate(monkeypatch, tmp_path, _records("t1-circle-tangent", 4),
                    "--only", "t1-circle-tangent", "--min-pass-rate", "0",
                    "--baseline", baseline) == 0
    summary = json.loads((tmp_path / "gate.json").read_text(encoding="utf-8"))
    assert summary["regressions"] == []
    assert len(summary["flakes"]) == 1


def test_gate_baseline_flags_rate_regression(monkeypatch, tmp_path):
    baseline = _baseline(tmp_path, {"t1-circle-tangent": 1.0})
    assert run_gate(monkeypatch, tmp_path, _records("t1-circle-tangent", 3),
                    "--only", "t1-circle-tangent", "--min-pass-rate", "0",
                    "--baseline", baseline) == 1
    summary = json.loads((tmp_path / "gate.json").read_text(encoding="utf-8"))
    assert summary["regressions"]


def test_gate_baseline_flags_new_hard(monkeypatch, tmp_path):
    baseline = _baseline(tmp_path, {"t1-circle-tangent": 1.0})
    assert run_gate(monkeypatch, tmp_path,
                    _records("t1-circle-tangent", 5, hard=("新硬伤",)),
                    "--only", "t1-circle-tangent", "--min-pass-rate", "0",
                    "--max-hard", "10", "--baseline", baseline) == 1
    summary = json.loads((tmp_path / "gate.json").read_text(encoding="utf-8"))
    assert any("硬伤" in line for line in summary["regressions"])


def test_gate_baseline_ignores_cases_outside_scope(monkeypatch, tmp_path):
    baseline = _baseline(tmp_path, {
        "t1-circle-tangent": 1.0, "t5-steinmetz": 1.0,
    })
    assert run_gate(monkeypatch, tmp_path, _records("t1-circle-tangent", 5),
                    "--only", "t1-circle-tangent", "--baseline", baseline) == 0
    summary = json.loads((tmp_path / "gate.json").read_text(encoding="utf-8"))
    assert summary["new_cases"] == []
    assert summary["regressions"] == []


def test_gate_rejects_unreadable_baseline(monkeypatch, tmp_path):
    assert run_gate(monkeypatch, tmp_path, _records("t1-circle-tangent", 5),
                    "--only", "t1-circle-tangent",
                    "--baseline", str(tmp_path / "missing.json")) == 2
