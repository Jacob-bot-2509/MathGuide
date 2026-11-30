"""汇总某次发布门的硬伤归属(用例|类别)并打印指定题的题干。

用法:cd backend; ..\\.venv\\Scripts\\python.exe tools\\_audit_gate_hard.py [gate目录] [题号...]
"""
import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT = ROOT.parent / "docs" / "reports" / "diagram-capability" / "round6" / "gate-final"


def main() -> int:
    gate = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT
    wanted = sys.argv[2:]
    rows = [json.loads(line) for line in
            (gate / "records.jsonl").read_text(encoding="utf-8").splitlines()
            if line.strip()]
    tally: Counter = Counter()
    for row in rows:
        for item in row.get("hard") or []:
            tally[f"{row['id']}|{item.get('category')}"] += 1
    print(f"图解运行 {len(rows)} 次,硬伤 {sum(tally.values())} 条")
    for name, count in tally.most_common():
        print(f"  {count}  {name}")
    for case_id in wanted:
        questions = {row.get("question") for row in rows if row["id"] == case_id}
        for question in questions:
            print(f"\n{case_id} 题干: {question}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
