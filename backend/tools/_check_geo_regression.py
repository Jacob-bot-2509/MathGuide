"""G1 回归:把第三轮真实模型产出的 GeoGebra 计划重新过一遍新校验器。跑完即删。"""
import glob
import json
import sys
from pathlib import Path

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root))
import config  # noqa: E402

config.load_env()
import research_diagrams as rd  # noqa: E402

rejected = 0
rewritten_any = 0
total = 0
for path in sorted(glob.glob(str(
        root.parent / "docs/reports/diagram-capability/round3/geogebra/diagrams/*.json"))):
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if data.get("type") not in rd.GEO_TYPES:
        continue
    commands = data.get("commands") or []
    total += 1
    out = rd.validate_geogebra({"type": data["type"], "commands": commands,
                                "title": data.get("title")})
    name = Path(path).stem
    if out is None:
        rejected += 1
        print(f"REJECTED {name}: {commands}")
        continue
    changed = [c for c in out["commands"] if c not in commands]
    if changed:
        rewritten_any += 1
        print(f"ok  {name} 改写: {changed}")
    else:
        print(f"ok  {name}")
print(f"合计 {total} 组,被拒 {rejected},发生别名改写 {rewritten_any}")
sys.exit(1 if rejected else 0)
