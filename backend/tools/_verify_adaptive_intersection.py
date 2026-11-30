"""核验工具:自适应采样(保真/成本/直线预判);结论见 ANALYSIS_ROUND6_VERIFY.md。

H3 只覆盖 3D 交线,不在本探针里;请跑 tools/_verify_h3_3d.py。

用法:cd backend; ..\\.venv\\Scripts\\python.exe tools\\_verify_adaptive_intersection.py
"""
import math
import sys
import time
from pathlib import Path

# Windows 默认 GBK 控制台无法打印 ²/√ 等符号;探针统一 UTF-8 输出。
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root))
import config  # noqa: E402

config.load_env()
import research_diagrams as rd  # noqa: E402


def polyline_of(expr: str, domain: list[float], samples: int) -> list[list[float]]:
    spec = {"type": "plot2d", "shapes": [
        {"kind": "axis", "from": [0, 0], "to": [1, 0], "label": "x"},
        {"kind": "axis", "from": [0, 0], "to": [0, 1], "label": "y"},
        {"kind": "curve", "expr": expr, "domain": domain, "samples": samples,
         "label": expr}], "annotations": []}
    diagram = rd.prepare_diagram(spec) or {}
    shape = next((s for s in diagram.get("shapes", []) if s.get("kind") == "curve"), None)
    if shape is None:
        return []
    if shape.get("segments"):
        return [pt for seg in shape["segments"] for pt in seg]
    return shape.get("points") or []


def deviation(points: list[list[float]], exact) -> float:
    """密集真值点到折线的最短距离最大值(越小越贴合)。"""
    worst = 0.0
    for index in range(2001):
        x = exact[0] + (exact[1] - exact[0]) * index / 2000
        y = exact[2](x)
        if not math.isfinite(y):
            continue
        best = float("inf")
        for i in range(len(points) - 1):
            x1, y1 = points[i]
            x2, y2 = points[i + 1]
            dx, dy = x2 - x1, y2 - y1
            length_sq = dx * dx + dy * dy
            t = 0.0 if length_sq == 0 else max(0.0, min(1.0,
                ((x - x1) * dx + (y - y1) * dy) / length_sq))
            best = min(best, math.hypot(x - (x1 + t * dx), y - (y1 + t * dy)))
        worst = max(worst, best)
    return worst


def segment_count(expr: str, domain: list[float], samples: int) -> int:
    spec = {"type": "plot2d", "shapes": [
        {"kind": "axis", "from": [0, 0], "to": [1, 0], "label": "x"},
        {"kind": "axis", "from": [0, 0], "to": [0, 1], "label": "y"},
        {"kind": "curve", "expr": expr, "domain": domain, "samples": samples,
         "label": expr}], "annotations": []}
    diagram = rd.prepare_diagram(spec) or {}
    shape = next((s for s in diagram.get("shapes", []) if s.get("kind") == "curve"), None)
    segs = (shape or {}).get("segments") or []
    return len(segs)


print("== 自适应采样:保真 vs 均匀(同 400 点) ==")
for expr, domain, exact in (
        ("y=|x|", [-2, 2], (-2, 2, lambda x: abs(x))),
        ("y=sin(20x)", [-2, 2], (-2, 2, lambda x: math.sin(20 * x))),
        ("y=x^2", [-2, 2], (-2, 2, lambda x: x * x))):
    points = polyline_of(expr, domain, 400)
    if not points:
        print(f"  {expr}: 没有曲线")
        continue
    xs = sorted(float(p[0]) for p in points)
    gaps = [xs[i + 1] - xs[i] for i in range(len(xs) - 1)]
    uniform_gap = (domain[1] - domain[0]) / 399
    print(f"  {expr}: 点 {len(points)}  最大偏差 {deviation(points, exact):.2e}  "
          f"步距 最小/最大 {min(gaps):.2e}/{max(gaps):.2e} (均匀应为 {uniform_gap:.2e})")

print("== 自适应采样:tan 的渐近线是否仍被切开 ==")
segs = segment_count("y=tan(x)", [-2, 2], 400)
print(f"  y=tan(x) on [-2,2] → 段数 {segs} → " +
      ("OK(切开)" if segs >= 2 else "可疑:可能把渐近线连成了实线"))

print("== 自适应采样:成本 ==")
start = time.perf_counter()
polyline_of("y=x^3-3x", [-3, 3], 600)
print(f"  600 点一次采样耗时 {(time.perf_counter() - start) * 1000:.1f} ms(含 prepare_diagram)")

print("== 2048 点采样:直线预判 vs 建堆(O(n log n)) ==")
for name, fn in (
        ("真直线 y=2x+1(走预判)", lambda x: (x, 2 * x + 1)),
        ("几乎直线 2x+1+1e-6x²(走堆)", lambda x: (x, 2 * x + 1 + 1e-6 * x * x)),
        ("抛物线 x²(走堆)", lambda x: (x, x * x))):
    tick = time.perf_counter()
    for _ in range(20):
        rd._adaptive_params(fn, -3.0, 3.0, 2048)
    print(f"  {name}: {(time.perf_counter() - tick) / 20 * 1000:.2f} ms/次")

print("\n== H3 交点机械校验 ==")
print("  仅覆盖 3D 交线;请跑 tools/_verify_h3_3d.py(本探针不再用 2D 点冒充 H3)。")
