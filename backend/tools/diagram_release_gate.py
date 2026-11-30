"""图解发布统计门槛:重复采样后按题计算通过率,任何一题低于阈值即失败。

用法(backend 下):
  ..\\.venv\\Scripts\\python.exe tools\\diagram_release_gate.py --only t1-circle-tangent,t5-steinmetz --repeat 5
  ..\\.venv\\Scripts\\python.exe tools\\diagram_release_gate.py --tier 1,2,3,4,5,6,7 --repeat 5

默认门槛:每题通过率 >= 0.8,硬伤总数 = 0,且每个 case 的样本数 >= repeat。
真实模型调用量 = 题数 × repeat,全量 75×5 请安排空闲时段跑。
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUT = ROOT.parent / "docs" / "reports" / "diagram-capability" / "gate"
#: 相对冻结基线允许的通过率降幅。5 次重复下 1 次偶发失败 = 0.20,
#: 落在容差内记为“抖动”;再低就是回归,不能靠“本来就有波动”糊过去。
DEFAULT_MAX_RATE_DROP = 0.2


def aggregate(records: list[dict]) -> dict[str, dict]:
    stats: dict[str, dict] = {}
    for record in records:
        case_id = str(record.get("id") or "")
        if not case_id:
            continue
        item = stats.setdefault(case_id, {"n": 0, "ok": 0, "hard": 0})
        item["n"] += 1
        item["ok"] += 1 if record.get("ok") else 0
        item["hard"] += len(record.get("hard") or [])
    for item in stats.values():
        item["rate"] = item["ok"] / item["n"] if item["n"] else 0.0
    return stats


def load_baseline(path: str | Path) -> dict[str, dict]:
    """读冻结基线:gate.json 或只含 {"cases": {...}} 的 JSON。"""
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    cases = payload.get("cases") if isinstance(payload, dict) else None
    if not isinstance(cases, dict):
        raise ValueError("基线文件缺少 cases 对象")
    return {str(key): value for key, value in cases.items()
            if isinstance(value, dict)}


def compare_baseline(stats: dict[str, dict], baseline: dict[str, dict],
                     max_rate_drop: float = DEFAULT_MAX_RATE_DROP) -> dict:
    """按题对比冻结基线,区分回归 / 抖动 / 改善。

    - 回归:通过率降幅超过容差,或硬伤比基线多;
    - 抖动:通过率没到 1.0 但仍在容差内(含基线本身就不稳定的题);
    - 改善:通过率升幅超过容差;
    - 新题:基线里没有的 case(新加题不阻塞,先积累样本再冻结)。
    """
    result: dict[str, list[str]] = {
        "regressions": [], "flakes": [], "improvements": [], "new_cases": [],
    }
    for case_id, item in sorted(stats.items()):
        base = baseline.get(case_id)
        if base is None:
            result["new_cases"].append(case_id)
            continue
        base_rate = float(base.get("rate") or 0.0)
        rate = float(item["rate"])
        drop = base_rate - rate
        regression = drop > max_rate_drop + 1e-9
        if regression:
            result["regressions"].append(
                f"{case_id}: 通过率 {base_rate:.2f} -> {rate:.2f}"
                f",降幅超过容差 {max_rate_drop:.2f}")
        base_hard = int(base.get("hard") or 0)
        if item["hard"] > base_hard:
            regression = True
            result["regressions"].append(
                f"{case_id}: 硬伤 {base_hard} -> {item['hard']}")
        if regression:
            continue
        if -drop > max_rate_drop + 1e-9:
            result["improvements"].append(
                f"{case_id}: 通过率 {base_rate:.2f} -> {rate:.2f}")
        elif 0 < rate < 1 or 0 < base_rate < 1:
            result["flakes"].append(
                f"{case_id}: 通过率 基线 {base_rate:.2f} / 本次 {rate:.2f}")
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description="图解统计门槛")
    parser.add_argument("--only", default="", help="逗号分隔的 case id")
    parser.add_argument("--tier", default="", help="逗号分隔的难度层,如 1,2,7")
    parser.add_argument("--repeat", type=int, default=5)
    parser.add_argument("--min-pass-rate", type=float, default=0.8)
    parser.add_argument("--max-hard", type=int, default=0)
    parser.add_argument("--concurrency", type=int, default=3)
    parser.add_argument("--role", default="main")
    parser.add_argument("--out", default=str(DEFAULT_OUT))
    parser.add_argument("--baseline", default="",
                        help="冻结基线 gate.json;按题对比通过率与硬伤")
    parser.add_argument("--max-rate-drop", type=float, default=DEFAULT_MAX_RATE_DROP,
                        help=f"允许的通过率降幅(默认 {DEFAULT_MAX_RATE_DROP})")
    args = parser.parse_args()
    if args.repeat < 5 or args.repeat > 10:
        print("repeat 必须在 5..10(统计门槛口径)", file=sys.stderr)
        return 2
    if (not 0 <= args.min_pass_rate <= 1 or args.max_hard < 0
            or args.concurrency < 1 or not 0 <= args.max_rate_drop <= 1):
        print("通过率/降幅必须在 0..1,硬伤上限不能为负,并发必须为正",
              file=sys.stderr)
        return 2

    # 以评测用例表确定预期覆盖范围,防止评测器静默忽略拼错的 ID。
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from tools.eval_diagram_capability import CASES

    known = {case["id"] for case in CASES}
    requested = {item.strip() for item in args.only.split(",") if item.strip()}
    if args.only and not requested:
        print("only 不能为空", file=sys.stderr)
        return 2
    unknown = requested - known
    if unknown:
        print(f"未知用例: {', '.join(sorted(unknown))}", file=sys.stderr)
        return 2
    try:
        tiers = {int(item.strip()) for item in args.tier.split(",") if item.strip()}
    except ValueError:
        print("tier 必须是逗号分隔的整数", file=sys.stderr)
        return 2
    known_tiers = {case["tier"] for case in CASES}
    if (args.tier and not tiers) or tiers - known_tiers:
        print("tier 为空或包含不存在的难度层", file=sys.stderr)
        return 2
    selected = {case["id"] for case in CASES
                if (not tiers or case["tier"] in tiers)
                and (not requested or case["id"] in requested)}
    if not selected or (requested and selected != requested):
        print("指定用例与难度层不匹配,或没有可跑的用例", file=sys.stderr)
        return 2

    baseline_cases: dict[str, dict] | None = None
    if args.baseline:
        try:
            baseline_cases = load_baseline(args.baseline)
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            print(f"基线读取失败: {exc}", file=sys.stderr)
            return 2

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    command = [
        sys.executable, "tools/eval_diagram_capability.py",
        "--repeat", str(args.repeat),
        "--concurrency", str(args.concurrency),
        "--role", args.role,
        "--out", str(out_dir),
        "--quiet",
    ]
    if args.only:
        command += ["--only", args.only]
    if args.tier:
        command += ["--tier", args.tier]
    started = time.monotonic()
    print("运行:", " ".join(command), flush=True)
    result = subprocess.run(command, cwd=ROOT, check=False)
    if result.returncode != 0:
        print(f"评测执行失败,退出码 {result.returncode}", file=sys.stderr)
        return result.returncode

    records_path = out_dir / "records.jsonl"
    records = [
        json.loads(line) for line in
        records_path.read_text(encoding="utf-8").splitlines() if line.strip()
    ]
    stats = aggregate(records)
    failures: list[str] = []
    for case_id in sorted(selected - stats.keys()):
        failures.append(f"{case_id}: 缺少全部样本")
    for case_id in sorted(stats.keys() - selected):
        failures.append(f"{case_id}: 结果不属于所选用例")
    hard_total = 0
    for case_id, item in sorted(stats.items()):
        hard_total += item["hard"]
        if item["n"] != args.repeat:
            failures.append(
                f"{case_id}: 样本 {item['n']} != repeat {args.repeat}")
        if item["rate"] < args.min_pass_rate:
            failures.append(
                f"{case_id}: 通过率 {item['rate']:.2f} < {args.min_pass_rate:.2f}"
                f" ({item['ok']}/{item['n']})")
    if hard_total > args.max_hard:
        failures.append(f"硬伤总数 {hard_total} > {args.max_hard}")

    comparison: dict[str, list[str]] | None = None
    if baseline_cases is not None:
        comparison = compare_baseline(stats, baseline_cases, args.max_rate_drop)
        failures.extend(f"基线回归 {item}" for item in comparison["regressions"])

    summary = {
        "generated": time.strftime("%Y-%m-%d %H:%M:%S"),
        "repeat": args.repeat,
        "min_pass_rate": args.min_pass_rate,
        "max_hard": args.max_hard,
        "baseline": args.baseline,
        "max_rate_drop": args.max_rate_drop,
        "regressions": comparison["regressions"] if comparison else [],
        "flakes": comparison["flakes"] if comparison else [],
        "improvements": comparison["improvements"] if comparison else [],
        "new_cases": comparison["new_cases"] if comparison else [],
        "cases": stats,
        "hard_total": hard_total,
        "failures": failures,
        "elapsed_s": round(time.monotonic() - started, 1),
    }
    (out_dir / "gate.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"case 数: {len(stats)}  样本: {len(records)}  "
          f"硬伤: {hard_total}")
    for case_id, item in sorted(stats.items()):
        print(f"  {case_id:32s} {item['ok']}/{item['n']} "
              f"rate={item['rate']:.2f} hard={item['hard']}")
    if comparison is not None:
        print(f"基线对比: 回归 {len(comparison['regressions'])}"
              f" / 抖动 {len(comparison['flakes'])}"
              f" / 改善 {len(comparison['improvements'])}"
              f" / 新题 {len(comparison['new_cases'])}")
        for line in comparison["flakes"]:
            print(f"  [抖动] {line}")
        for line in comparison["regressions"]:
            print(f"  [回归] {line}")
    if failures:
        print("门槛失败:", file=sys.stderr)
        for failure in failures:
            print("  -", failure, file=sys.stderr)
        return 1
    print(f"门槛通过(>= {args.min_pass_rate:.2f},硬伤 <= {args.max_hard})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
