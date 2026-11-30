"""内容完整性核验:题目要求的东西没画出来,不能算通过。"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

from eval_diagram_capability import verify_diagram  # noqa: E402

import research_diagrams as rd  # noqa: E402


def _hard(case, diagram):
    return verify_diagram(case, diagram)["hard"]


def _base(**kwargs):
    data = {"type": "plot2d", "title": "t", "shapes": [], "nodes": [],
            "edges": [], "annotations": []}
    data.update(kwargs)
    return data


def test_blank_plot2d_is_hard():
    hard = _hard({"id": "x", "expect_type": "plot2d"}, _base())
    assert any("无任何形状" in item for item in hard)


def test_slope_field_question_requires_a_field():
    curve = {"kind": "curve", "label": "解曲线", "expr": "x",
             "points": [[0, 0], [1, 1]]}
    hard = _hard({"id": "x", "expect_type": "plot2d",
                  "question": "微分方程 y'=x+y 的斜率场与一条解曲线。"},
                 _base(shapes=[curve]))
    assert any("斜率场" in item for item in hard)


def test_slope_field_with_enough_vectors_passes():
    shapes = [{"kind": "curve", "label": "解曲线", "expr": "x",
               "points": [[0, 0], [1, 1]]}]
    for i in range(5):
        shapes.append({"kind": "vector", "from": [i, 0], "to": [i + 0.2, 0.2]})
    hard = _hard({"id": "x", "expect_type": "plot2d",
                  "question": "微分方程 y'=x+y 的斜率场与一条解曲线。"},
                 _base(shapes=shapes))
    assert not any("斜率场" in item for item in hard)


def test_polar_question_requires_a_curve():
    hard = _hard({"id": "x", "expect_type": "plot2d",
                  "question": "极坐标 r=1+cosθ 是什么曲线？"},
                 _base(shapes=[
                     {"kind": "point", "x": 2, "y": 0, "label": "θ=0"},
                     {"kind": "point", "x": 0, "y": 0, "label": "θ=π"},
                 ]))
    assert any("极坐标曲线" in item for item in hard)


def test_tangent_question_requires_a_tangent():
    hard = _hard({"id": "x", "expect_type": "geometry2d",
                  "question": "椭圆上一点的切线。"},
                 _base(type="geometry2d", shapes=[
                     {"kind": "ellipse", "label": "椭圆", "rx": 2, "ry": 1,
                      "points": [[2, 0], [0, 1], [-2, 0], [0, -1]]},
                 ]))
    assert any("题目要求切线" in item for item in hard)


def test_existence_question_without_tangent_is_fine():
    hard = _hard({"id": "x", "expect_type": "plot2d",
                  "question": "y=|x| 在 x=0 处有切线吗？"},
                 _base(shapes=[
                     {"kind": "curve", "label": "y=|x|", "expr": "abs(x)",
                      "points": [[-1, 1], [0, 0], [1, 1]]},
                     {"kind": "point", "x": 0, "y": 0, "label": "尖点"},
                 ]))
    assert not any("题目要求切线" in item for item in hard)


def test_annotation_claim_without_shape_is_hard():
    hard = _hard({"id": "x", "expect_type": "plot2d", "question": "画一条曲线。"},
                 _base(shapes=[
                     {"kind": "curve", "label": "解曲线", "expr": "x",
                      "points": [[0, 0], [1, 1]]},
                 ], annotations=["每点的短线段斜率为 x+y"]))
    assert any("标注声称有斜率场" in item for item in hard)


def test_tangent_labeled_as_slope_counts_as_present():
    hard = _hard({"id": "x", "expect_type": "plot2d",
                  "question": "y=1/x 在 x=2 处的切线。"},
                 _base(shapes=[
                     {"kind": "curve", "label": "y=1/x", "expr": "1/x",
                      "points": [[1, 1], [2, 0.5], [3, 0.333]]},
                     {"kind": "point", "x": 2, "y": 0.5, "label": "切点"},
                     {"kind": "segment", "label": "斜率 -1/4",
                      "from": [1, 0.75], "to": [3, 0.25]},
                 ]))
    assert not any("题目要求切线" in item for item in hard)


def test_negated_tangent_annotation_is_not_a_claim():
    hard = _hard({"id": "x", "expect_type": "plot2d",
                  "question": "y=|x| 在 x=0 处有切线吗？"},
                 _base(shapes=[
                     {"kind": "curve", "label": "y=|x|", "expr": "abs(x)",
                      "points": [[-1, 1], [0, 0], [1, 1]]},
                     {"kind": "point", "x": 0, "y": 0, "label": "尖点"},
                 ], annotations=["x=0 不可导，无唯一切线"]))
    assert not any("标注声称有切线" in item for item in hard)


def test_polar_fallback_builds_a_complete_curve():
    raw = rd._fallback_from_question("极坐标 r=1+cosθ 是什么曲线？", "plot2d")
    assert raw is not None
    diagram = rd.prepare_diagram(raw)
    assert diagram is not None
    kinds = [shape["kind"] for shape in diagram["shapes"]]
    assert "parametric_curve" in kinds
    result = verify_diagram({"id": "x", "expect_type": "plot2d",
                             "question": "极坐标 r=1+cosθ 是什么曲线？"},
                            diagram)
    assert not result["hard"]


def test_slope_field_fallback_builds_field_and_solution():
    raw = rd._fallback_from_question(
        "微分方程 y'=x+y 的斜率场与一条解曲线。", "plot2d")
    assert raw is not None
    diagram = rd.prepare_diagram(raw)
    assert diagram is not None
    segments = [s for s in diagram["shapes"] if s["kind"] == "segment"]
    curves = [s for s in diagram["shapes"] if s["kind"] == "curve"]
    assert len(segments) >= 4
    assert curves
    result = verify_diagram({
        "id": "x", "expect_type": "plot2d",
        "question": "微分方程 y'=x+y 的斜率场与一条解曲线。"}, diagram)
    assert not result["hard"]


def test_content_incomplete_flags_polar_and_slope_gaps():
    assert rd._content_incomplete(
        "极坐标 r=1+cosθ 是什么曲线？",
        {"shapes": [{"kind": "point", "x": 2, "y": 0}]})
    assert rd._content_incomplete(
        "y'=x+y 的斜率场与解曲线",
        {"shapes": [{"kind": "curve", "points": [[0, 1], [1, 2]]}]})
    assert not rd._content_incomplete(
        "极坐标 r=1+cosθ 是什么曲线？",
        {"shapes": [{"kind": "parametric_curve", "points": [[1, 0], [0, 1]]}]})


def test_ellipse_tangent_fallback_builds_ellipse_and_tangent():
    raw = rd._fallback_from_question(
        "椭圆 x^2/9+y^2/4=1 上一点的切线。", "plot2d")
    assert raw is not None
    diagram = rd.prepare_diagram(raw)
    assert diagram is not None
    kinds = [shape["kind"] for shape in diagram["shapes"]]
    assert "ellipse" in kinds
    result = verify_diagram({
        "id": "x", "expect_type": "plot2d",
        "question": "椭圆 x^2/9+y^2/4=1 上一点的切线。"}, diagram)
    assert not result["hard"]


def test_rotated_ellipse_point_tangent_fallback():
    raw = rd._fallback_from_question(
        "椭圆 5x^2-6xy+5y^2=16 上 P(2,2) 处的切线。", "plot2d")
    assert raw is not None
    diagram = rd.prepare_diagram(raw)
    assert diagram is not None
    result = verify_diagram({
        "id": "x", "expect_type": "plot2d",
        "question": "椭圆 5x^2-6xy+5y^2=16 上 P(2,2) 处的切线。"}, diagram)
    assert not result["hard"]


def test_slope_field_segments_are_not_checked_as_tangents():
    shapes = [{"kind": "curve", "label": "解曲线", "points": [[0, 0], [1, 1]]}]
    shapes += [
        {"kind": "segment", "label": "斜率=1", "from": [-2, -2],
         "to": [-1.8, -1.4]},
        {"kind": "segment", "label": "斜率=0", "from": [0, -1],
         "to": [0.3, -1]},
        {"kind": "segment", "label": "斜率=2", "from": [1, 1],
         "to": [1.3, 1.6]},
        {"kind": "segment", "label": "斜率=-1", "from": [-1, 0],
         "to": [-0.7, -0.3]},
    ]
    hard = _hard({"id": "x", "expect_type": "plot2d",
                  "question": "微分方程 y'=x+y 的斜率场与一条解曲线。"},
                 _base(shapes=shapes))
    assert not hard


def test_surface_annotation_mentioning_tangent_is_not_a_claim():
    hard = _hard({"id": "x", "expect_type": "surface3d",
                  "question": "z=x^2+y^2 在 (1,1) 的梯度。"},
                 _base(type="surface3d", shapes=[
                     {"kind": "surface", "expr": "x^2+y^2",
                      "label": "z=x²+y²"},
                 ], annotations=["沿梯度方向截曲面，切线斜率最大"]))
    assert not any("标注声称有切线" in item for item in hard)


def test_rotated_ellipse_conic_is_converted_to_axes_and_tangent_fixed():
    axes = rd._conic_ellipse_axes("5x^2-6xy+5y^2=16")
    assert axes is not None
    rx, ry, _rotation = axes
    assert abs(rx * rx - 8) < 1e-6
    assert abs(ry * ry - 2) < 1e-6
    spec = rd.prepare_diagram({
        "type": "plot2d",
        "shapes": [
            {"kind": "ellipse", "expr": "5x^2-6xy+5y^2=16",
             "label": "5x²−6xy+5y²=16"},
            {"kind": "point", "x": 2, "y": 2, "label": "P(2,2)"},
            {"kind": "segment", "label": "切线", "from": [1.4, 0.4],
             "to": [2.6, 5.2]},
        ],
    })
    assert spec is not None
    segment = next(shape for shape in spec["shapes"]
                   if shape.get("label") == "切线")
    midpoint_y = (segment["from"][1] + segment["to"][1]) / 2
    midpoint_x = (segment["from"][0] + segment["to"][0]) / 2
    assert abs(midpoint_x + midpoint_y - 4) < 0.05
    assert abs(midpoint_y - 2) < 0.5


def test_function_tangent_fallback_and_missing_curve_detection():
    assert rd._content_incomplete(
        "y=1/x 在 x=2 处的切线。",
        {"shapes": [{"kind": "point", "x": 2, "y": 0.5},
                    {"kind": "segment", "label": "切线",
                     "from": [1, 0.75], "to": [3, 0.25]}]})
    raw = rd._fallback_from_question(
        "y=1/x 在 x=2 处的切线。", "plot2d")
    assert raw is not None
    diagram = rd.prepare_diagram(raw)
    assert diagram is not None
    result = verify_diagram({
        "id": "x", "expect_type": "plot2d",
        "question": "y=1/x 在 x=2 处的切线。"}, diagram)
    assert not result["hard"]


def test_false_tangent_curve_is_dropped():
    shapes = [
        {"kind": "curve", "label": "w=z²", "expr": "9-x^2",
         "points": [[-3, 0], [0, 9], [3, 0]]},
        {"kind": "curve", "label": "切线", "expr": "0",
         "points": [[-3, 2.714], [0, 2.714], [3, 2.714]]},
    ]
    rd._drop_false_tangent_curves(shapes)  # noqa: SLF001
    assert not any(shape.get("label") == "切线" for shape in shapes)
