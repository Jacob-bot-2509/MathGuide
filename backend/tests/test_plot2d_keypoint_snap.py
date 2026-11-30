"""plot2d 关键点必须落在曲线上:给评测器加阳性对照,并锁住管线满足它。

背景:round6 发布门曾有 8 条「关键点不在曲线上」,后来在提示词层修好(不再乱标)。
提示词层的修复最容易回潮,所以这里用三条测试把**口径**与**管线**都钉住:
1. 评测器对"声称在曲线上却不在"的点必须报错(阳性对照 —— 证明确实会触发);
2. 管线产出的图必须满足该口径(否则发布门会再红);
3. 没声称在曲线上的点(σ 轴标记、观测点)不该被误伤。
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

from eval_diagram_capability import verify_diagram  # noqa: E402

import research_diagrams as rd  # noqa: E402


def _curve_shape(expr: str = "x^2", samples: int = 60) -> dict:
    run = rd._compile_expr(expr)
    points = []
    for index in range(samples):
        x = -2 + 4 * index / (samples - 1)
        points.append([x, float(run(x))])
    return {"kind": "curve", "expr": expr, "points": points, "label": f"y={expr}"}


def _plot2d(*shapes: dict) -> dict:
    return {"schemaVersion": 1, "type": "plot2d", "nodes": [], "edges": [],
            "shapes": list(shapes), "annotations": []}


def test_verifier_flags_claimed_point_off_the_curve():
    """阳性对照:标为"极小值"却在曲线外的点,评测器必须报「关键点不在曲线上」。"""
    bad = _plot2d(_curve_shape(),
                  {"kind": "point", "x": 0.0, "y": 0.5, "label": "极小值"})
    result = verify_diagram({"id": "control"}, bad)
    assert any("关键点不在曲线上" in item for item in result["hard"]), result["hard"]


def test_verifier_accepts_point_on_the_curve_and_ignores_non_claiming_labels():
    good = _plot2d(_curve_shape(),
                   {"kind": "point", "x": 0.0, "y": 0.0, "label": "极小值"},
                   {"kind": "point", "x": 0.5, "y": 50.0, "label": "观测点"})
    result = verify_diagram({"id": "control"}, good)
    assert not any("关键点不在曲线上" in item for item in result["hard"]), result["hard"]


def test_pipeline_output_satisfies_the_verifier():
    """管线不变量:声称在图上的关键点,prepare_diagram 之后必须满足评测口径。

    用评测器认得的标签(极值点/交点),否则测不到真正的口径。
    """
    spec = _plot2d(_curve_shape(),
                   {"kind": "point", "x": 0.0, "y": 0.4, "label": "极值点"},
                   {"kind": "point", "x": 1.0, "y": 0.6, "label": "交点"})
    diagram = rd.prepare_diagram(spec)
    assert diagram is not None
    result = verify_diagram({"id": "pipeline"}, diagram)
    assert not any("关键点不在曲线上" in item for item in result["hard"]), result["hard"]
    # 近的吸附到曲线上(y 校正为 f(x)),而不是原样留着
    points = {str(shape.get("label")): shape
              for shape in diagram["shapes"] if shape.get("kind") == "point"}
    assert abs(float(points["极值点"]["y"]) - 0.0) < 1e-6
    assert abs(float(points["交点"]["y"]) - 1.0) < 1e-6


def test_dangling_tangent_without_any_curve_is_removed():
    """图里只有"切线"却没有任何曲线/圆/椭圆:切线必须删掉(悬空切线硬伤)。"""
    spec = {"schemaVersion": 1, "type": "plot2d", "nodes": [], "edges": [],
            "annotations": [],
            "shapes": [
                {"kind": "segment", "from": [0, 0], "to": [2, 2], "label": "切线"},
                {"kind": "point", "x": 1, "y": 1, "label": "切点(1,1)"},
            ]}
    diagram = rd.prepare_diagram(spec)
    # 丢掉悬空切线后没有别的形状 → 不出图(None)也是可接受的正确结果
    if diagram is None:
        return
    labels = [str(shape.get("label")) for shape in diagram["shapes"]]
    assert not any("切线" in label for label in labels), labels
    assert not any("切点" in label for label in labels), labels


def test_solid_without_radius_is_dropped():
    """sphere 缺 r 时前端会用默认半径画假球:必须丢。"""
    spec = {"schemaVersion": 1, "type": "geometry3d", "nodes": [], "edges": [],
            "annotations": [],
            "shapes": [
                {"kind": "sphere", "x": 0, "y": 0, "z": 0, "label": "球"},
                {"kind": "sphere", "x": 0, "y": 0, "z": 0, "r": 2, "label": "球2"},
                {"kind": "point", "x": 1, "y": 1, "z": 1, "label": "P"},
            ]}
    diagram = rd.prepare_diagram(spec)
    labels = [str(shape.get("label")) for shape in diagram["shapes"]]
    assert "球" not in labels      # 缺 r 被丢
    assert "球2" in labels         # 有 r 保留


def test_far_claimed_point_is_dropped_and_unclaimed_marker_kept():
    """离曲线离谱的"关键点"要丢;不声称在曲线上的标记(σ/观测点)不动。"""
    spec = _plot2d(_curve_shape(),
                   {"kind": "point", "x": 0.0, "y": 50.0, "label": "极值点"},
                   {"kind": "point", "x": 0.5, "y": 50.0, "label": "σ"})
    diagram = rd.prepare_diagram(spec)
    assert diagram is not None
    labels = {str(shape.get("label")) for shape in diagram["shapes"]
              if shape.get("kind") == "point"}
    assert "极值点" not in labels      # 错标直接丢
    assert "σ" in labels               # 合法标记保留

