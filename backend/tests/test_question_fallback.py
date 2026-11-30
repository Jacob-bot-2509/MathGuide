"""规划器连续空输出时的确定性兜底:四类常见题型必须能自己出图且过评测。"""
import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

from eval_diagram_capability import verify_diagram  # noqa: E402

import research_diagrams as rd  # noqa: E402

CASES = [
    ("标准正态分布的概率密度曲线与 3σ 区间。", "plot2d"),
    ("y=tan x 在 x=π/4 处的切线,并注意渐近线。", "plot2d"),
    ("点 P(1,2,3) 到平面 2x-y+2z=6 的距离。", "geometry3d"),
    ("球面的参数方程表示。", "geometry3d"),
]


def test_each_fallback_builds_a_diagram_that_passes_the_verifier():
    for question, expected_type in CASES:
        raw = rd._fallback_from_question(question, expected_type)
        assert raw is not None, question
        assert raw["type"] == expected_type, question
        diagram = rd.prepare_diagram(raw)
        assert diagram is not None, question
        result = verify_diagram({"id": "fallback"}, diagram)
        assert not result["hard"], (question, result["hard"])
        assert len(diagram["shapes"]) >= 2, question


def test_fallback_is_honest_about_the_distance():
    """P(1,2,3) 恰在平面 2x-y+2z=6 上:距离应为 0,且不画退化线段。"""
    raw = rd._fallback_from_question(
        "点 P(1,2,3) 到平面 2x-y+2z=6 的距离。", "geometry3d")
    assert raw is not None
    assert "0" in raw["title"]
    kinds = [shape["kind"] for shape in raw["shapes"]]
    assert "segment" not in kinds  # 距离 0 时不画线段


def test_fallback_declines_unknown_questions():
    assert rd._fallback_from_question("画出实验流程图。", "flow") is None
    assert rd._fallback_from_question("", None) is None


def test_plane_coefficients_parsing():
    assert rd._plane_coefficients("2x-y+2z") == (2.0, -1.0, 2.0)
    assert rd._plane_coefficients("x+z") == (1.0, 0.0, 1.0)
    assert rd._plane_coefficients("-y") == (0.0, -1.0, 0.0)
    assert rd._plane_coefficients("") is None


def test_paraboloid_gradient_fallback_matches_analytic_gradient():
    """z=x²+y² 在 (1,1,2) 的梯度应为 (2,2);兜底图要把它画出来。"""
    raw = rd._fallback_from_question(
        "画出抛物面 z=x^2+y^2 在点 (1,1,2) 处的梯度与切平面。", "surface3d")
    assert raw is not None
    assert raw["type"] == "surface3d"
    vector = next(shape for shape in raw["shapes"] if shape["kind"] == "vector")
    dx = vector["to"][0] - vector["from"][0]
    dy = vector["to"][1] - vector["from"][1]
    assert abs(dx - 2.0) < 1e-3 and abs(dy - 2.0) < 1e-3, (dx, dy)
    diagram = rd.prepare_diagram(raw)
    assert diagram is not None
    assert not verify_diagram({"id": "grad"}, diagram)["hard"]


KNOWN_GATE_QUESTIONS = [
    "z=x^2+y^2 在点 (1,1) 处的梯度指向哪里？",
    "y=tan x 在 x=π/4 处的切线,并注意渐近线。",
    "标准正态分布的概率密度曲线与 3σ 区间。",
    "点 P(1,2,3) 到平面 2x-y+2z=6 的距离。",
    "球面的参数方程表示。",
]


def test_every_known_failing_gate_question_has_a_fallback():
    """发布门里出现过的"空图"题必须都有确定性兜底(保证 hard=0 的底线)。"""
    for question in KNOWN_GATE_QUESTIONS:
        raw = rd._fallback_from_question(question, None)
        assert raw is not None, question
        assert rd.prepare_diagram(raw) is not None, question


def test_gradient_fallback_accepts_2d_point_notation():
    """题面常写二维点 (1,1):z 由曲面自己算,画出来的梯度仍是 (2,2)。"""
    raw = rd._fallback_from_question(
        "z=x^2+y^2 在点 (1,1) 处的梯度指向哪里？", None)
    assert raw is not None
    vector = next(shape for shape in raw["shapes"] if shape["kind"] == "vector")
    assert abs(vector["from"][2] - 2.0) < 1e-6      # z0 = f(1,1) = 2
    assert abs(vector["to"][0] - 3.0) < 1e-3        # 2 + ∂f/∂x = 2+2


def test_plan_diagram_falls_back_when_the_model_keeps_failing(monkeypatch):
    """端到端:模型永远返回垃圾时,plan_diagram 仍必须给出确定性兜底图。

    这条证明的是**接线**(而不仅是 builder):之前的发布门里这几题偶发空图。
    """
    calls: list[int] = []

    async def fake_stream(system, context, **kwargs):
        calls.append(1)
        yield "这不是 JSON"

    monkeypatch.setattr(rd.llm, "is_configured", lambda role=None: True)
    monkeypatch.setattr(rd.llm, "stream_chat", fake_stream)
    rd.reset_planner_breaker()
    try:
        result = asyncio.run(rd.plan_diagram(
            "y=tan x 在 x=π/4 处的切线,并注意渐近线。", "", [], "plot2d",
            mode="learn"))
    finally:
        rd.reset_planner_breaker()
    assert result is not None, "模型连续失败时仍应有兜底图,而不是空图"
    assert result["type"] == "plot2d"
    assert any(shape.get("kind") == "curve" for shape in result["shapes"])
    assert len(calls) >= 2, "应当先按正常路径重试,失败后再兜底"

