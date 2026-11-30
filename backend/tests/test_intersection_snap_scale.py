"""H3 吸附的两处优化:容差随图幅走 + 两曲面退化时投影吸附。"""
import research_diagrams as rd


def _points(diagram):
    return {shape["label"]: (shape["x"], shape["y"], shape["z"])
            for shape in diagram["shapes"] if shape["kind"] == "point"}


def test_small_figure_offset_is_snapped_not_treated_as_on_curve():
    """小图幅:绝对容差 0.08 会把"差了 14% 图幅"的点当成已在曲线上。

    交线是半径 0.01 的圆(尺度≈0.173),声称交点偏离 0.005 —— 必须被吸附上去。
    """
    raw = {
        "type": "geometry3d",
        "shapes": [
            {"kind": "implicit_curve3d", "label": "交线",
             "expr": "x^2+y^2-1e-4", "expr2": "x^2+z^2-1e-4",
             "domain": [-0.05, 0.05, -0.05, 0.05, -0.05, 0.05],
             "resolution": 40},
            {"kind": "point", "label": "交点 P", "x": 0.0, "y": 0.015, "z": 0.01},
        ],
        "annotations": [],
    }
    diagram = rd.prepare_diagram(raw)
    assert diagram is not None
    x, y, z = _points(diagram)["交点 P"]
    # 吸附后应同时接近两条方程(半径 0.01 的圆上)
    assert abs(x * x + y * y - 1e-4) < 5e-5
    assert abs(x * x + z * z - 1e-4) < 5e-5


def test_two_surface_intersection_is_snapped_instead_of_dropped():
    """只有两个 implicit_surface(没有交线采样点)时,应投影吸附而不是丢点。"""
    raw = {
        "type": "geometry3d",
        "shapes": [
            {"kind": "implicit_surface", "label": "球",
             "expr": "x^2+y^2+z^2-9", "domain": [-3, 3, -3, 3, -3, 3],
             "resolution": 20},
            {"kind": "implicit_surface", "label": "平面",
             "expr": "z-1", "domain": [-3, 3, -3, 3, -3, 3], "resolution": 20},
            {"kind": "point", "label": "交点 P", "x": 2.4, "y": 0.4, "z": 1.0},
        ],
        "annotations": [],
    }
    diagram = rd.prepare_diagram(raw)
    assert diagram is not None
    points = _points(diagram)
    assert "交点 P" in points, "应吸附到交线上,而不是被丢弃"
    x, y, z = points["交点 P"]
    assert abs(z - 1) < 1e-3
    assert abs(x * x + y * y + z * z - 9) < 1e-2


def test_far_claimed_intersection_is_still_dropped():
    """投影也救不了的远点(超出吸附范围)仍然丢弃。"""
    raw = {
        "type": "geometry3d",
        "shapes": [
            {"kind": "implicit_surface", "expr": "x^2+y^2+z^2-9",
             "domain": [-3, 3, -3, 3, -3, 3], "resolution": 16},
            {"kind": "implicit_surface", "expr": "z-1",
             "domain": [-3, 3, -3, 3, -3, 3], "resolution": 16},
            {"kind": "point", "label": "交点 P", "x": 40.0, "y": 40.0, "z": 1.0},
        ],
        "annotations": [],
    }
    diagram = rd.prepare_diagram(raw)
    assert diagram is not None
    assert "交点 P" not in _points(diagram)
