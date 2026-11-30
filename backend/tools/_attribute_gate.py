"""对一次发布门做归因:每条非通过都判成 模型抽风 / 我们代码 / 兜底缺口。

判定规则(不做"平均分"式的自我安慰):
- 产出图但仍有硬伤 → OUR CODE(必须修到 100%);
- 空图(规划失败)且我们有对应兜底 → MODEL FLAKE(兜底已在产品路径吸收);
- 空图且没有兜底 → FALLBACK GAP(我们的缺口,补兜底即可 100%)。

用法:cd backend; ..\\.venv\\Scripts\\python.exe tools\\_attribute_gate.py [gate目录]
退出码:0 表示没有"我们代码"的问题(FALLBACK GAP 会以 2 返回,提示该补兜底)。
"""
import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import research_diagrams as rd  # noqa: E402


def main() -> int:
    gate = Path(sys.argv[1]) if len(sys.argv) > 1 else (
        ROOT.parent / "docs" / "reports" / "diagram-capability"
        / "round6" / "gate-final2")
    records = [json.loads(line) for line in
               (gate / "records.jsonl").read_text(encoding="utf-8").splitlines()
               if line.strip()]
    per_case: dict[str, dict] = {}
    our_bugs: list[str] = []
    gaps: list[str] = []
    flakes: list[str] = []
    for record in records:
        case_id = record["id"]
        item = per_case.setdefault(case_id, {"n": 0, "ok": 0, "hard": Counter()})
        item["n"] += 1
        hard = record.get("hard") or []
        if not hard and record.get("ok"):
            item["ok"] += 1
            continue
        for entry in hard:
            item["hard"][entry.get("category")] += 1
        has_diagram = bool(record.get("diagram"))
        if has_diagram:
            our_bugs.append(f"{case_id}: " + "; ".join(
                str(entry.get("message")) for entry in hard))
        else:
            fallback = rd._fallback_from_question(record.get("question") or "", None)
            if fallback is None:
                gaps.append(f"{case_id}: 空图且无兜底")
            else:
                flakes.append(f"{case_id}: 空图(兜底可覆盖)")
    print(f"运行 {len(records)} 次;用例 {len(per_case)} 个")
    print(f"通过 {sum(item['ok'] for item in per_case.values())}/{len(records)}")
    for name in ("OUR CODE", "FALLBACK GAP", "MODEL FLAKE"):
        bucket = {"OUR CODE": our_bugs, "FALLBACK GAP": gaps,
                  "MODEL FLAKE": flakes}[name]
        print(f"\n{name}: {len(bucket)}")
        for line in bucket[:10]:
            print(f"  - {line}")
    print("\n每题情况(只列非满分):")
    for case_id, item in sorted(per_case.items()):
        if item["ok"] == item["n"]:
            continue
        detail = ", ".join(f"{key}x{value}" for key, value in item["hard"].items())
        print(f"  {case_id}: {item['ok']}/{item['n']}  硬伤[{detail}]")
    if our_bugs:
        return 0
    return 2 if gaps else 0


if __name__ == "__main__":
    raise SystemExit(main())
