"""对发布门的 375 次真实运行重跑复核,定位"关键点不在曲线上"点名了哪些点(带标签)。

用法:cd backend; ..\\.venv\\Scripts\\python.exe tools\\_audit_plot2d_points.py
"""
import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

RECORDS = (ROOT.parent / "docs" / "reports" / "diagram-capability"
           / "round6" / "gate" / "records.jsonl")


def main() -> int:
    from eval_diagram_capability import verify_diagram  # noqa: PLC0415

    offenders: Counter = Counter()
    per_case: dict[str, list[str]] = {}
    runs = 0
    hits = 0
    for line in RECORDS.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        record = json.loads(line)
        diagram = record.get("diagram")
        if not diagram:
            continue
        runs += 1
        result = verify_diagram({"id": record["id"]}, diagram)
        for message in result.get("hard") or []:
            if "关键点不在曲线上" not in message:
                continue
            hits += 1
            text = message.split(":", 1)[-1].strip().strip("()")
            label = "?"
            try:
                x_text, y_text = [item.strip() for item in text.split(",")]
                x, y = float(x_text), float(y_text)
                for shape in diagram.get("shapes") or []:
                    if shape.get("kind") != "point":
                        continue
                    if abs(float(shape.get("x", 1e9)) - x) < 1e-6 \
                            and abs(float(shape.get("y", 1e9)) - y) < 1e-6:
                        label = str(shape.get("label"))
                        break
            except (ValueError, IndexError):
                pass
            offenders[label] += 1
            per_case.setdefault(record["id"], []).append(f"{label} {text}")
    print(f"有图解的运行 {runs} 次;命中 {hits} 条")
    print("被点名的标签(次数):", json.dumps(
        {k: v for k, v in offenders.most_common(20)}, ensure_ascii=False))
    for name, items in list(per_case.items())[:10]:
        print(f"  {name}: {'; '.join(items[:4])}")
    print(f"受影响用例 {len(per_case)} 个")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

