"""从发布门记录里抽出"关键点不在曲线上/脱离曲面"的失败图解,存成回归样本并打印要点。

用法:cd backend; ..\\.venv\\Scripts\\python.exe tools\\_extract_gate_failures.py
输出:docs/reports/diagram-capability/round6/gate/failures/<case>-<n>.json
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GATE = Path(sys.argv[1]) if len(sys.argv) > 1 else (
    ROOT.parent / "docs" / "reports" / "diagram-capability" / "round6" / "gate-final")
RECORDS = GATE / "records.jsonl"
OUT = GATE / "failures"

WANTED = ("关键点不在曲线上", "关键点脱离曲面", "悬空切线", "立体/圆半径缺失")


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    count = 0
    seen: dict[str, int] = {}
    for line in RECORDS.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        record = json.loads(line)
        for item in record.get("hard") or []:
            key = str(item.get("category"))
            seen[key] = seen.get(key, 0) + 1
    print("记录里出现过的类别:", json.dumps(seen, ensure_ascii=False))
    first = json.loads(RECORDS.read_text(encoding="utf-8").splitlines()[0])
    print("记录的字段:", sorted(first.keys()))
    for key, value in first.items():
        if isinstance(value, (list, dict)) and key != "diagram":
            print(f"  {key} = {json.dumps(value, ensure_ascii=False)[:200]}")
    for line in RECORDS.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        record = json.loads(line)
        hard = record.get("hard") or []
        hits = [item for item in hard if item.get("category") in WANTED]
        if not hits:
            continue
        count += 1
        diagram = record.get("diagram")
        name = f"{record['id']}-{count:02d}.json"
        if diagram:
            (OUT / name).write_text(
                json.dumps(diagram, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"### {record['id']}  -> {name}")
        for item in hits:
            print(f"    [{item['category']}] {item['message']}")
        if not diagram:
            print("    (无图解)")
            continue
        for shape in diagram.get("shapes") or []:
            kind = shape.get("kind")
            if kind == "curve":
                print(f"    curve label={shape.get('label')!r} "
                      f"expr={shape.get('expr')!r} pts={len(shape.get('points') or [])}")
            elif kind == "point":
                print(f"    point label={shape.get('label')!r} "
                      f"x={shape.get('x')} y={shape.get('y')}")
    print(f"\n共 {count} 条;样本已存到 {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
