"""核验工具:H3 交点机械校验的 3D 用例(implicit_curve3d / 两个 implicit_surface)。

用法:cd backend; ..\\.venv\\Scripts\\python.exe tools\\_verify_h3_3d.py
"""
import sys
from pathlib import Path

# Windows 默认 GBK 控制台无法打印 ²/√ 等符号;探针统一 UTF-8 输出。
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root))
import config  # noqa: E402

config.load_env()
import research_diagrams as rd  # noqa: E402


def curve_case(point_xyz, label="交点P", expr2="z-1", surfaces=False):
    shapes = []
    if surfaces:
        shapes.append({"kind": "implicit_surface", "expr": "x^2+y^2+z^2-9",
                       "domain": [-3, 3, -3, 3, -3, 3], "resolution": 20})
        shapes.append({"kind": "implicit_surface", "expr": expr2,
                       "domain": [-3, 3, -3, 3, -3, 3], "resolution": 20})
    else:
        shapes.append({"kind": "implicit_curve3d", "expr": "x^2+y^2+z^2-9",
                       "expr2": expr2, "domain": [-3, 3, -3, 3, -3, 3],
                       "resolution": 28})
    shapes.append({"kind": "point", "x": point_xyz[0], "y": point_xyz[1],
                   "z": point_xyz[2], "label": label})
    diagram = rd.prepare_diagram({"type": "geometry3d", "shapes": shapes,
                                  "annotations": []}) or {}
    kept = [s for s in diagram.get("shapes", []) if s.get("kind") == "point"]
    return [(round(float(s["x"]), 3), round(float(s["y"]), 3),
             round(float(s["z"]), 3)) for s in kept]


print("交线 = 球面 x²+y²+z²=9 与平面 z=1(半径 √8≈2.828 的圆)")
print("  A 假交点(近,偏离 0.4):", curve_case((2.4, 0.4, 1.0)),
      "→ 期望吸附到圆上")
print("  B 假交点(远,(5,5,1)):", curve_case((5.0, 5.0, 1.0)),
      "→ 期望丢弃")
print("  C 真交点(2.828,0,1):", curve_case((2.828, 0.0, 1.0)), "→ 期望保留")
print("  D 普通点(不声称交点):", curve_case((4.0, 0.0, 1.0), label="Q"),
      "→ 期望不动")
print("  E 两个 implicit_surface(无交线采样点):",
      curve_case((2.4, 0.4, 1.0), surfaces=True),
      "→ 期望投影吸附到圆上(半径应为 √8≈2.828)")
