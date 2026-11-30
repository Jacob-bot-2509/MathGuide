"""长期维护护栏:①前后端常量必须一致/自洽 ②确定性兜底不得产出非法坐标。

这两类是过去真实踩过的坑:
- 常量:前端 MAX_POINTS 放大而后端仍 2000(还被写进白名单测试),两边各持一份数字;
- 兜底:如果哪天有人往兜底里塞了 NaN/超大坐标,整张图会黑屏而不报错。
"""
import json
import math
import re
from pathlib import Path

import pytest

import research_diagrams as rd

FRONTEND = Path(__file__).resolve().parents[2] / "frontend" / "src"
SPEC = FRONTEND / "utils" / "diagramSpec.ts"
MESH = FRONTEND / "utils" / "meshBinary.ts"


def _ts_number(path: Path, name: str) -> float | None:
    """从 TS 源码里取 `const NAME = 1234` / `export const NAME = 1e6`。"""
    match = re.search(
        rf"(?:export\s+)?const\s+{name}\s*(?::\s*number\s*)?=\s*([0-9_]+(?:\.[0-9]+)?(?:e[+-]?[0-9]+)?)",
        path.read_text(encoding="utf-8"))
    if not match:
        return None
    return float(match.group(1).replace("_", ""))


def test_coord_limits_agree_across_layers():
    """坐标上限:后端 _MAX_COORD == 前端 MAX_COORD == mesh MAX_MESH_COORD。

    三处任一不同,就会出现"曲线画得出、网格被丢"或反之的静默降级。
    """
    backend = float(rd._MAX_COORD)
    spec = _ts_number(SPEC, "MAX_COORD")
    mesh = _ts_number(MESH, "MAX_MESH_COORD")
    assert spec is not None, "没找到 diagramSpec.ts 的 MAX_COORD"
    assert mesh is not None, "没找到 meshBinary.ts 的 MAX_MESH_COORD"
    assert backend == spec == mesh, (backend, spec, mesh)


def test_point_budgets_stay_consistent():
    """点预算:后端单曲线/总点数都必须落在前端预算之内(否则前端会抽稀/截断)。"""
    max_points = _ts_number(SPEC, "MAX_POINTS")
    max_total = _ts_number(SPEC, "MAX_TOTAL_POINTS")
    assert max_points is not None and max_total is not None
    assert rd._CURVE_SAMPLES <= max_points, (rd._CURVE_SAMPLES, max_points)
    assert rd._CURVE_SAMPLES_MAX <= max_points, (rd._CURVE_SAMPLES_MAX, max_points)
    assert rd._PARAM_CURVE_SAMPLES_MAX <= max_points
    assert float(rd.MAX_TOTAL_POINTS) <= max_total, (rd.MAX_TOTAL_POINTS, max_total)


def test_matrix_grid_is_bounded_on_both_sides():
    grid = _ts_number(SPEC, "MAX_MATRIX_GRID")
    assert grid is not None and 2 <= grid <= 101
    assert rd._MAX_SURFACE_GRID >= 2


FALLBACK_QUESTIONS = [
    "标准正态分布的概率密度曲线与 3σ 区间。",
    "y=tan x 在 x=π/4 处的切线,并注意渐近线。",
    "点 P(1,2,3) 到平面 2x-y+2z=6 的距离。",
    "球面的参数方程表示。",
]


@pytest.mark.parametrize("question", FALLBACK_QUESTIONS)
def test_fallback_output_is_numerically_safe(question):
    """兜底图的所有坐标必须有限、在坐标上限内,且能严格 JSON 序列化。"""
    raw = rd._fallback_from_question(question, None)
    assert raw is not None
    diagram = rd.prepare_diagram(raw)
    assert diagram is not None
    limit = float(rd._MAX_COORD)
    for shape in diagram["shapes"]:
        values = []
        for key in ("x", "y", "z", "r", "rx", "ry", "height"):
            value = shape.get(key)
            if isinstance(value, (int, float)):
                values.append(float(value))
        for key in ("from", "to", "normal", "axis"):
            item = shape.get(key)
            if isinstance(item, list):
                values.extend(float(v) for v in item if isinstance(v, (int, float)))
        for point in shape.get("points") or []:
            if isinstance(point, list):
                values.extend(float(v) for v in point[:3] if isinstance(v, (int, float)))
        for value in values:
            assert math.isfinite(value), (question, shape.get("kind"), value)
            assert abs(value) <= limit, (question, shape.get("kind"), value)
    json.dumps(diagram, ensure_ascii=False, allow_nan=False)
