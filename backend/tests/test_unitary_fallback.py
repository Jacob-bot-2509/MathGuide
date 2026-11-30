"""酉矩阵"题面没给矩阵"时的确定性兜底(此前会直接空图)。"""
import math

import linear_algebra as la


def test_unitary_concept_question_gets_a_canonical_example():
    """题干无矩阵:必须仍能画出单位圆 + 谱(90° 旋转,谱 = ±i)。"""
    diagram = la._unitary_spectrum_from_question("2×2 酉矩阵的几何意义。")
    assert diagram is not None
    assert diagram["type"] == "plot2d"
    assert "示例" in diagram["title"]
    points = [shape for shape in diagram["shapes"] if shape["kind"] == "point"]
    lambdas = [shape for shape in points if str(shape.get("label", "")).startswith("λ")]
    assert len(lambdas) == 2
    for shape in lambdas:
        # 谱落在单位圆上
        assert abs(math.hypot(shape["x"], shape["y"]) - 1.0) < 1e-6
    assert {round(shape["y"], 3) for shape in lambdas} == {1.0, -1.0}
    # 有一条单位圆曲线,且标注里说明"这是示例"
    kinds = [shape["kind"] for shape in diagram["shapes"]]
    assert "curve" in kinds
    texts = " ".join(str(note.get("text", "")) for note in diagram["annotations"])
    assert "示例" in texts or "90°" in texts


def test_non_unitary_question_still_returns_none():
    assert la._unitary_spectrum_from_question("画出矩阵的秩与零空间。") is None
