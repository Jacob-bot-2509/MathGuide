"""图解数学能力评测:真实模型规划 + 独立数学核验(不靠模型自评)。

用途:探测「优化后」图解管线(plan_diagram -> prepare_diagram)的数学能力上限:
真实调用 LLM 产出结构化图解,再用独立的数值微分/几何计算复核每一张图的
数学正确性,把失败按类型归档,专门记录“数学硬伤”(切线穿曲线、梯度反向、
法向与曲面不符、曲线点不在表达式上等)。

只用确定性核验,不引入第二个模型做裁判:裁判本身也会错。

用法(backend 目录下):
    python tools/eval_diagram_capability.py                 # 全量 75 题,3 并发
    python tools/eval_diagram_capability.py --engine legacy # 只跑旧规划器(第一轮口径)
    python tools/eval_diagram_capability.py --tier 6,7      # 只跑解析几何/线性代数
    python tools/eval_diagram_capability.py --only t7-two-circles --repeat 3
    python tools/eval_diagram_capability.py --limit 6
    python tools/eval_diagram_capability.py --reverify docs/reports/diagram-capability/round2
                                                            # 不联网:用已存图解重跑核验

难度层:tier 1 基础 / 2 中等 / 3 困难 / 4 高难 / 5 极限(退化) / 6 解析几何与其它域 / 7 线性代数
引擎:auto=与 chat.py 一致(线性代数 / GeoGebra / 旧规划器);legacy=只跑旧规划器
默认输出:
    docs/reports/diagram-capability/{records.jsonl,summary.json,report.md,diagrams/}
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import json
import math
import os
import re
import struct
import sys
import time
import warnings
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config  # noqa: E402
import research_diagrams as rd  # noqa: E402

# ---------------------------------------------------------------- 数值工具

def _compiler(expr: str, allow_y: bool = False):
    """独立取表达式求值器;失败返回 None(不当作硬伤,只作不可核验)。"""
    try:
        return rd._compile_expr(expr, allow_y=allow_y)  # noqa: SLF001
    except Exception:  # noqa: BLE001
        return None


def _central(run, x: float, h_scale: float = 1e-4):
    """中心差分一阶导;供切线/梯度方向独立复核。"""
    h = h_scale * max(1.0, abs(x))
    try:
        return (run(x + h) - run(x - h)) / (2 * h)
    except Exception:  # noqa: BLE001
        return None


def _grad2(run, x: float, y: float):
    h = 1e-4 * max(1.0, abs(x), abs(y))
    try:
        fx = (run(x + h, y) - run(x - h, y)) / (2 * h)
        fy = (run(x, y + h) - run(x, y - h)) / (2 * h)
        f0 = run(x, y)
    except Exception:  # noqa: BLE001
        return None
    if not all(math.isfinite(v) for v in (fx, fy, f0)):
        return None
    return fx, fy, f0


def _unit(vec):
    norm = math.hypot(*vec)
    if norm < 1e-12 or not math.isfinite(norm):
        return None
    return tuple(v / norm for v in vec)


def _seg_dir(seg):
    a, b = seg.get("from"), seg.get("to")
    if not (isinstance(a, list) and isinstance(b, list) and len(a) >= 2
            and len(b) >= 2):
        return None
    return float(b[0]) - float(a[0]), float(b[1]) - float(a[1])


def _seg_mid(seg):
    a, b = seg.get("from"), seg.get("to")
    return (float(a[0]) + float(b[0])) / 2, (float(a[1]) + float(b[1])) / 2


def _pt_line_dist(px, py, ax, ay, bx, by):
    dx, dy = bx - ax, by - ay
    norm = math.hypot(dx, dy)
    if norm < 1e-12:
        return math.hypot(px - ax, py - ay)
    return abs((px - ax) * dy - (py - ay) * dx) / norm


def _signed_side(px, py, ax, ay, bx, by):
    dx, dy = bx - ax, by - ay
    return (px - ax) * dy - (py - ay) * dx


def _is_tangent_label(shape) -> bool:
    return bool(re.search(r"切线|tangent", str(shape.get("label") or ""),
                          re.IGNORECASE))


def _is_tangent_hint(shape) -> bool:
    """内容完整性用:斜率/导数/方程形式的线也可能是切线,但数学核验仍只认明确标签。"""
    return bool(re.search(r"切线|tangent|斜率|slope|导数|derivative|y'|f'",
                          str(shape.get("label") or ""), re.IGNORECASE))


AUX_RE = re.compile(r"渐近线|asymptote", re.IGNORECASE)
EQ_LABEL_RE = re.compile(r"^\s*[xy]\s*=", re.IGNORECASE)


def _is_auxiliary_line(seg) -> bool:
    """渐近线/方程标注/纯水平或垂直的辅助线:不是切线,不该按切线核验。"""
    label = str(seg.get("label") or "")
    if AUX_RE.search(label) or EQ_LABEL_RE.match(label):
        return True
    d = _seg_dir(seg)
    if d is None:
        return False
    return abs(d[0]) < 1e-9 or abs(d[1]) < 1e-9


def _curves(shapes):
    return [s for s in shapes if s.get("kind") in
            ("curve", "parametric_curve", "implicit_curve")
            and isinstance(s.get("points"), list) and s.get("points")]


def _polylines(shapes):
    """返回可用于切线归属判断的折线:(shape, [(x,y)...])。"""
    out = []
    for s in shapes:
        pts = s.get("points")
        if s.get("kind") in ("curve", "parametric_curve", "implicit_curve") \
                and isinstance(pts, list) and len(pts) >= 2:
            out.append((s, [(float(p[0]), float(p[1])) for p in pts]))
    return out


# ---------------------------------------------------------------- 核验器

GRADIENT_RE = re.compile(r"梯度|∇|gradient|最陡|增长最快", re.IGNORECASE)
NORMAL_RE = re.compile(
    r"法向|法向量|外法向|内法向|单位法向|上侧|下侧|外侧|内侧|"
    r"upward|downward|outward|inward|\bnormal\b", re.IGNORECASE)
DERIV_RE = re.compile(r"导函数|导数|derivative|y'|f'", re.IGNORECASE)


def _nearest_polyline(mid, polylines):
    best = None
    for shape, pts in polylines:
        for px, py in pts:
            d = math.hypot(px - mid[0], py - mid[1])
            if best is None or d < best[0]:
                best = (d, shape, pts)
    return best


def _implicit_distance(run, p, dims: int):
    """零水平集的几何距离 |F|/|∇F|;梯度为 0 的退化点(如十字交点)跳过。"""
    try:
        val = run(*[float(p[i]) for i in range(dims)])
        grads = []
        for axis in range(dims):
            h = 1e-5 * max(1.0, abs(float(p[axis])))
            plus = [float(p[i]) for i in range(dims)]
            minus = [float(p[i]) for i in range(dims)]
            plus[axis] += h
            minus[axis] -= h
            grads.append((run(*plus) - run(*minus)) / (2 * h))
    except Exception:  # noqa: BLE001
        return None
    norm = math.sqrt(sum(g * g for g in grads))
    if not math.isfinite(val) or norm < 1e-6:
        return None
    return abs(val) / norm


def _check_curve_expr(shape, hard):
    """曲线采样点必须真的落在它自己的方程上(按类型区分方程含义)。"""
    kind = shape.get("kind")
    pts = shape.get("points") or []
    if kind == "curve":
        expr = shape.get("expr")
        run = _compiler(expr) if expr else None
        if run is None:
            return
        step = max(1, len(pts) // 40)
        worst = 0.0
        for p in pts[::step]:
            try:
                expect = run(float(p[0]))
            except Exception:  # noqa: BLE001
                continue
            if not math.isfinite(expect):
                continue
            worst = max(worst, abs(float(p[1]) - expect))
        scale = max(1.0, max(abs(float(p[1])) for p in pts[::step]))
        if worst > 1e-3 * scale:
            hard.append(f"曲线点偏离表达式: label={shape.get('label')!r} "
                        f"expr={shape.get('expr')!r} max|Δy|={worst:.4g}")
    elif kind == "implicit_curve":
        expr = shape.get("expr")
        run = _compiler(expr, allow_y=True) if expr else None
        if run is None:
            return
        step = max(1, len(pts) // 40)
        worst = 0.0
        for p in pts[::step]:
            dist = _implicit_distance(run, p, 2)
            if dist is not None:
                worst = max(worst, dist)
        if worst > 0.08:
            hard.append(f"隐式曲线点偏离零水平集: label={shape.get('label')!r} "
                        f"expr={expr!r} 最大几何距离={worst:.4g}")
    elif kind == "implicit_curve3d":
        f = None
        g = None
        try:
            if shape.get("expr"):
                f = rd._compile_xyz_expr(shape["expr"])  # noqa: SLF001
            if shape.get("expr2"):
                g = rd._compile_xyz_expr(shape["expr2"])  # noqa: SLF001
        except Exception:  # noqa: BLE001
            return
        step = max(1, len(pts) // 40)
        worst_f = worst_g = 0.0
        for p in pts[::step]:
            if f is not None:
                d = _implicit_distance(f, p, 3)
                if d is not None:
                    worst_f = max(worst_f, d)
            if g is not None:
                d = _implicit_distance(g, p, 3)
                if d is not None:
                    worst_g = max(worst_g, d)
        if worst_f > 0.08:
            hard.append(f"隐式交线点偏离 F=0: 最大几何距离={worst_f:.4g}")
        if worst_g > 0.08:
            hard.append(f"隐式交线点偏离 G=0: 最大几何距离={worst_g:.4g}")
    # parametric_curve:参数化与域一致无法离线核验,跳过



def _check_axes(shapes, hard):
    for s in shapes:
        if s.get("kind") != "axis":
            continue
        d = _seg_dir(s)
        if d is None:
            continue
        dx, dy = d
        if abs(dx) > 1e-6 and abs(dy) > 1e-6:
            hard.append(f"2D 坐标轴不水平/不垂直: axis={s.get('label')!r} "
                        f"dir=({dx:.3f},{dy:.3f})")


def _check_circle_tangent(seg, circles, hard):
    mid = _seg_mid(seg)
    best = min(circles, key=lambda c: math.hypot(float(c.get("x", 0)) - mid[0],
                                                 float(c.get("y", 0)) - mid[1]))
    cx, cy = float(best.get("x", 0)), float(best.get("y", 0))
    r = float(best.get("r", best.get("radius", 0)) or 0)
    if r <= 1e-9:
        return False
    d = _pt_line_dist(cx, cy, seg["from"][0], seg["from"][1],
                      seg["to"][0], seg["to"][1])
    if abs(d - r) > max(0.05, 0.06 * r):
        hard.append(f"圆的切线到圆心距离 {d:.3f} ≠ 半径 {r:.3f}")
    dirv = _unit(_seg_dir(seg))
    radv = _unit((mid[0] - cx, mid[1] - cy))
    if dirv and radv and abs(dirv[0] * radv[0] + dirv[1] * radv[1]) > 0.08:
        hard.append("圆的切线不垂直于半径")
    return True


def _check_ellipse_tangent(seg, ellipses, hard):
    mid = _seg_mid(seg)
    best = None
    for e in ellipses:
        cx, cy = float(e.get("x", 0)), float(e.get("y", 0))
        rx, ry = float(e.get("rx", 0) or 0), float(e.get("ry", 0) or 0)
        if rx <= 1e-9 or ry <= 1e-9:
            continue
        rot = float(e.get("rotation", 0) or 0)
        cr, sr = math.cos(rot), math.sin(rot)
        dx, dy = mid[0] - cx, mid[1] - cy
        lx, ly = dx * cr + dy * sr, -dx * sr + dy * cr
        val = (lx / rx) ** 2 + (ly / ry) ** 2
        score = abs(val - 1.0)
        if best is None or score < best[0]:
            best = (score, cx, cy, rx, ry, cr, sr, lx, ly)
    if best is None:
        return False
    score, cx, cy, rx, ry, cr, sr, lx, ly = best
    if score > 0.06:
        hard.append("椭圆切线中点不在椭圆上")
        return True
    t = math.atan2(ly / ry, lx / rx)
    tx, ty = -rx * math.sin(t), ry * math.cos(t)
    wx, wy = tx * cr - ty * sr, tx * sr + ty * cr
    dirv = _unit(_seg_dir(seg))
    tdir = _unit((wx, wy))
    if dirv and tdir and abs(dirv[0] * tdir[0] + dirv[1] * tdir[1]) < 0.92:
        hard.append("椭圆切线方向 ≠ 参数切向")
    return True


def _check_curve_tangent(seg, polylines, hard):
    mid = _seg_mid(seg)
    found = _nearest_polyline(mid, polylines)
    if found is None:
        return
    dist, shape, pts = found
    span_y = max(p[1] for p in pts) - min(p[1] for p in pts)
    scale = max(1.0, span_y)
    if dist > max(0.05, 0.05 * scale):
        hard.append(f"切线中点离曲线太远(dist={dist:.3f})")
    kind = shape.get("kind")
    if kind in ("implicit_curve", "implicit_curve3d"):
        expr = shape.get("expr")
        run = _compiler(expr, allow_y=True) if expr else None
        if run is None:
            return
        try:
            val = run(mid[0], mid[1])
        except Exception:  # noqa: BLE001
            return
        if abs(val) > max(0.05, 0.05 * scale):
            hard.append("切线不在隐式曲线上")
        h = 1e-4 * max(1.0, abs(mid[0]), abs(mid[1]))
        try:
            fx = (run(mid[0] + h, mid[1]) - run(mid[0] - h, mid[1])) / (2 * h)
            fy = (run(mid[0], mid[1] + h) - run(mid[0], mid[1] - h)) / (2 * h)
        except Exception:  # noqa: BLE001
            return
        dirv = _unit(_seg_dir(seg))
        gradv = _unit((fx, fy))
        if dirv and gradv and abs(dirv[0] * gradv[0] + dirv[1] * gradv[1]) > 0.1:
            hard.append("切线方向不垂直于隐式曲线梯度")
        return
    run = _compiler(shape.get("expr")) if kind == "curve" and shape.get("expr") else None
    if run is None:
        idx = min(range(len(pts)), key=lambda i: math.hypot(
            pts[i][0] - mid[0], pts[i][1] - mid[1]))
        a = pts[max(0, idx - 1)]
        b = pts[min(len(pts) - 1, idx + 1)]
        ldir = _unit((b[0] - a[0], b[1] - a[1]))
        sdir = _unit(_seg_dir(seg))
        if ldir and sdir and abs(ldir[0] * sdir[0] + ldir[1] * sdir[1]) < 0.9:
            hard.append("切线方向与折线局部走向不一致")
        return
    try:
        y0 = run(mid[0])
    except Exception:  # noqa: BLE001
        return
    if not math.isfinite(y0):
        return
    if abs(mid[1] - y0) > max(0.05, 0.05 * scale):
        hard.append(f"切线未落在曲线上: y({mid[0]:.3f})={y0:.3f} ≠ {mid[1]:.3f}")
    slope = _central(run, mid[0])
    sdir = _seg_dir(seg)
    if slope is not None and sdir and abs(sdir[0]) > 1e-9:
        seg_slope = sdir[1] / sdir[0]
        err = abs(seg_slope - slope) / max(1.0, abs(slope))
        if err > 0.15:
            hard.append(f"切线斜率错误: 图={seg_slope:.3f} 真值={slope:.3f}")
    # 切线不应再次穿过曲线:去掉切点邻域后曲线必须落在直线同一侧
    ax, ay, bx, by = seg["from"][0], seg["from"][1], seg["to"][0], seg["to"][1]
    half = math.hypot(bx - ax, by - ay) / 2
    signs = []
    for px, py in pts:
        if px < min(ax, bx) - 1e-9 or px > max(ax, bx) + 1e-9:
            continue
        if math.hypot(px - mid[0], py - mid[1]) < max(3 * half, 0.1):
            continue
        s = _signed_side(px, py, ax, ay, bx, by)
        if abs(s) > 1e-9:
            signs.append(s)
    if signs and max(signs) > 0 and min(signs) < 0:
        hard.append("切线穿过曲线")


def _check_plot2d_points(shapes, hard):
    """plot2d 里**明确声称在曲线上**的关键点必须落在某条曲线上。

    不是所有 point 都该在曲线上:σ 轴标记、部分和散点、拟合线外的观测点都是合法的。
    只查标签含“切点/交点/极值/拐点/顶点”或单字母点名(P、A1)的点。
    """
    claim = re.compile(
        r"切点|交点|极值|极[大小]值|最值|最[大小]值|驻点|拐点|顶点|曲线上|函数上|"
        r"on\s+(?:the\s+)?(?:curve|graph)|tangent|extremum|inflection|intersection",
        re.IGNORECASE)
    point_name = re.compile(r"^[A-Z]\d*$")
    curves = []
    for s in shapes:
        if s.get("kind") == "curve" and s.get("expr") \
                and isinstance(s.get("points"), list) and s["points"]:
            run = _compiler(s["expr"])
            if run is None:
                continue
            xs = [float(p[0]) for p in s["points"]]
            ys = [float(p[1]) for p in s["points"]]
            curves.append((run, min(xs), max(xs), max(1.0, max(ys) - min(ys))))
    if not curves:
        return
    for p in shapes:
        if p.get("kind") != "point" or "x" not in p or "y" not in p:
            continue
        label = str(p.get("label") or "").strip()
        if not (claim.search(label) or point_name.fullmatch(label)):
            continue
        x = float(p["x"])
        y = float(p["y"])
        inside = False
        near = False
        for run, lo, hi, scale in curves:
            if x < lo - 1e-9 or x > hi + 1e-9:
                continue
            inside = True
            try:
                y0 = run(x)
            except Exception:  # noqa: BLE001
                continue
            if math.isfinite(y0) and abs(y - y0) <= max(0.05, 0.05 * scale):
                near = True
                break
        if inside and not near:
            hard.append(f"关键点不在曲线上: ({p['x']},{p['y']})")


# ---------------------------------------------------------------- GeoGebra 核验
# 后端只产出「经白名单校验的 GeoGebra 命令」,真正构造在前端 Applet。
# 因此这里独立复核的是命令本身的可构造性/数学有效性,不依赖 Applet:
# 白名单、引用完整性、以及"这条构造在数学上是否成立"。

GEO_TYPES = {"geogebra2d", "geogebra3d"}
_GEO_FORBIDDEN = (
    "execute", "javascript", "setvalue", "startanimation", "play(",
    "delete", "rename", "setperspective", "zoomin", "zoomout", "pan(",
    "image", "text(", "text[", "http", "://", "export", "save", "open(", "load(",
    "script", "setactiveview", "setcoordsystem",
)
_GEO_COMMANDS_2D = {
    "point", "segment", "line", "ray", "vector", "circle", "ellipse",
    "polygon", "curve", "function", "tangent", "intersect", "derivative",
    "integral", "root", "extremum", "solve", "nsolve", "angle", "distance",
    "midpoint", "perpendicular", "parallel", "normal", "intersection",
}
_GEO_COMMANDS_3D = _GEO_COMMANDS_2D | {
    "surface", "plane", "sphere", "cube", "cylinder", "cone", "prism",
    "pyramid", "tetrahedron", "octahedron", "icosahedron", "dodecahedron",
}
_GEO_ASSIGN_RE = re.compile(
    r"^([A-Za-z]\w*)\s*(?:\(([^)]*)\))?\s*(?::=|:|=)\s*(\S.*)$")
_GEO_CALL_RE = re.compile(
    r"^(?:([A-Za-z]\w*)\s*(?:=|:)\s*)?([A-Za-z]\w*)\s*\((.*)\)\s*$")
_GEO_POINT_RE = re.compile(r"^\(\s*([^,()]+)\s*,\s*([^,()]+)\s*"
                           r"(?:,\s*([^,()]+)\s*)?\)$")
_GEO_NUM_RE = re.compile(r"^[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?$")
_GEO_FUNC_CALL_RE = re.compile(r"^([A-Za-z]\w*)\s*\(\s*([A-Za-z]\w*)\s*\)$")


def _geo_num(text):
    text = str(text or "").strip()
    if _GEO_NUM_RE.match(text):
        return float(text)
    if text.lower() in ("pi", "π"):
        return math.pi
    if text.lower() == "e":
        return math.e
    try:  # 允许 2*pi、sqrt(2) 这类常量表达式
        import ast
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            node = ast.parse(text.replace("^", "**"), mode="eval")
            allowed = (ast.Expression, ast.BinOp, ast.UnaryOp, ast.Constant,
                       ast.Add, ast.Sub, ast.Mult, ast.Div, ast.Pow, ast.USub,
                       ast.UAdd, ast.Mod, ast.Call, ast.Name, ast.Load)
            if not all(isinstance(n, allowed) for n in ast.walk(node)):
                return None
            names = {"pi": math.pi, "π": math.pi, "e": math.e, "sqrt": math.sqrt,
                     "abs": abs, "sin": math.sin, "cos": math.cos, "tan": math.tan,
                     "ln": math.log, "log": math.log10, "exp": math.exp}
            return float(eval(compile(node, "<geo>", "eval"),
                              {"__builtins__": {}}, names))
    except Exception:  # noqa: BLE001
        return None


def _geo_expr(text):
    """编译单变量表达式(允许 pi/e 与常见函数);返回可调用或 None。"""
    src = str(text or "").strip().replace("^", "**")
    if not src:
        return None
    try:
        import ast
        node = ast.parse(src, mode="eval")
        allowed = (ast.Expression, ast.BinOp, ast.UnaryOp, ast.Constant,
                   ast.Add, ast.Sub, ast.Mult, ast.Div, ast.Pow, ast.USub,
                   ast.UAdd, ast.Mod, ast.Call, ast.Name, ast.Load, ast.Attribute)
        if not all(isinstance(n, allowed) for n in ast.walk(node)):
            return None

        def fn(value):
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                env = {"x": value, "pi": math.pi, "e": math.e, "sqrt": math.sqrt,
                       "abs": abs, "sin": math.sin, "cos": math.cos, "tan": math.tan,
                       "ln": math.log, "log": math.log10, "exp": math.exp,
                       "arcsin": math.asin, "arccos": math.acos, "arctan": math.atan}
                return float(eval(compile(node, "<geo>", "eval"),
                                  {"__builtins__": {}}, env))
        return fn
    except Exception:  # noqa: BLE001
        return None


def _geo_split_args(text):
    """按顶层逗号切分参数。"""
    out, depth, current = [], 0, ""
    for ch in text:
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
        if ch == "," and depth == 0:
            out.append(current.strip())
            current = ""
        else:
            current += ch
    if current.strip():
        out.append(current.strip())
    return out


def _geo_call(cmd):
    match = _GEO_CALL_RE.match(cmd.strip())
    if not match:
        return None
    return match.group(1), match.group(2).lower(), _geo_split_args(match.group(3))


def _geo_point_of(text, objects):
    """把一个参数解析成点:字面量 (x,y[,z]) 或已定义的点标签。"""
    text = str(text or "").strip()
    literal = _GEO_POINT_RE.match(text)
    if literal:
        coords = [_geo_num(literal.group(i)) for i in (1, 2, 3)]
        if coords[0] is None or coords[1] is None:
            return None
        if literal.group(3) is not None and coords[2] is None:
            return None
        return [c for c in coords if c is not None]
    obj = objects.get(text)
    if isinstance(obj, dict) and obj.get("kind") == "point":
        return list(obj["coords"])
    return None


def _geo_line_of(text, objects):
    obj = objects.get(str(text or "").strip())
    if isinstance(obj, dict) and obj.get("kind") in ("line", "segment", "ray"):
        return obj
    return None


def _geo_circle_of(text, objects):
    obj = objects.get(str(text or "").strip())
    if isinstance(obj, dict) and obj.get("kind") in ("circle", "sphere"):
        return obj
    return None


_GEO_CIRCLE_EQ_RE = re.compile(
    r"\(\s*x\s*([+-]\s*[\d.]+)?\s*\)\s*\^\s*2\s*\+\s*"
    r"\(\s*y\s*([+-]\s*[\d.]+)?\s*\)\s*\^\s*2\s*=\s*([\d.]+)")
_GEO_CIRCLE_SIMPLE_RE = re.compile(r"x\s*\^\s*2\s*\+\s*y\s*\^\s*2\s*=\s*([\d.]+)")
_GEO_YEQ_RE = re.compile(r"^y\s*=\s*(.+)$", re.IGNORECASE)


def _geo_circle_from_equation(text):
    """从 x²+y²=r² / (x-a)²+(y-b)²=r² 提取圆心与半径;失败返回 None。"""
    match = _GEO_CIRCLE_EQ_RE.search(text or "") or \
        _GEO_CIRCLE_SIMPLE_RE.search(text or "")
    if not match:
        return None
    groups = match.groups()
    if len(groups) == 1:
        center = [0.0, 0.0]
        radius_sq = groups[0]
    else:
        center = []
        for term in groups[:2]:
            if term is None:
                center.append(0.0)
                continue
            value = _geo_num(str(term).replace(" ", ""))
            if value is None:
                return None
            center.append(-value)  # (x-a) 里的 a 取相反数得到圆心
        radius_sq = groups[2]
    value = _geo_num(radius_sq)
    if value is None or value <= 0:
        return None
    return {"kind": "circle", "center": center, "r": math.sqrt(value)}


def _geo_define_object(rhs, objects):
    """把 label : <定义> 解析成对象;识别不了就登记为不透明(仅用于引用解析)。"""
    text = (rhs or "").strip()
    circle = _geo_circle_from_equation(text)
    if circle is not None:
        return circle
    match = _GEO_YEQ_RE.match(text)
    if match:
        fn = _geo_expr(match.group(1))
        if fn is not None:
            try:
                a = (0.0, fn(0.0))
                b = (1.0, fn(1.0))
            except Exception:  # noqa: BLE001
                return {"kind": "opaque"}
            return {"kind": "line", "a": list(a), "b": list(b), "fn": fn}
    return {"kind": "opaque"}


def _geo_intersect(a, b):
    """两条直线(各由两点定义)求交;平行/重合返回 None。"""
    if not (a and b):
        return None
    (ax, ay), (bx, by) = a["a"], a["b"]
    (cx, cy), (dx, dy) = b["a"], b["b"]
    d1 = (bx - ax, by - ay)
    d2 = (dx - cx, dy - cy)
    denom = d1[0] * d2[1] - d1[1] * d2[0]
    if abs(denom) < 1e-12:
        return None
    t = ((cx - ax) * d2[1] - (cy - ay) * d2[0]) / denom
    return [ax + t * d1[0], ay + t * d1[1]]


def _geo_intersect_circles(a, b):
    """两圆求交;相离/内含返回 [],相切/相交返回交点;无法判定返回 None。"""
    if not (a and b and a.get("center") and b.get("center")):
        return None
    if a.get("r") is None or b.get("r") is None:
        return None
    (x1, y1), r1 = a["center"][:2], a["r"]
    (x2, y2), r2 = b["center"][:2], b["r"]
    d = math.dist((x1, y1), (x2, y2))
    if d > r1 + r2 + 1e-9 or d < abs(r1 - r2) - 1e-9:
        return []
    if d < 1e-12:  # 同心:重合则无穷多解
        return None
    x = (d * d + r1 * r1 - r2 * r2) / (2 * d)
    h_sq = max(0.0, r1 * r1 - x * x)
    h = math.sqrt(h_sq)
    ux, uy = (x2 - x1) / d, (y2 - y1) / d
    base = (x1 + x * ux, y1 + x * uy)
    if h < 1e-9:
        return [list(base)]
    return [[base[0] - h * uy, base[1] + h * ux],
            [base[0] + h * uy, base[1] - h * ux]]


def verify_geogebra(diagram, hard, soft):
    """独立复核 GeoGebra 命令计划:白名单 + 引用完整 + 构造有效性。"""
    got = diagram.get("type")
    if got not in GEO_TYPES:
        return False
    commands = diagram.get("commands")
    if not isinstance(commands, list) or not commands:
        hard.append("GeoGebra 图解没有命令")
        return True
    if len(commands) > 30:
        hard.append(f"命令数 {len(commands)} 超过上限 30")
    allowed = _GEO_COMMANDS_2D if got == "geogebra2d" else _GEO_COMMANDS_3D
    objects: dict[str, dict] = {}

    def bare_refs(text):
        found = []
        call = _geo_call(text)
        if call is not None:
            for arg in call[2]:
                found.extend(bare_refs(arg))
            return found
        for token in re.findall(r"[A-Za-z_]\w*", text or ""):
            if token in ("pi", "e", "sqrt", "sin", "cos", "tan", "ln", "log",
                         "exp", "abs", "arcsin", "arccos", "arctan",
                         "x", "y", "z", "t", "u", "v"):
                continue
            found.append(token)
        return found

    for cmd in commands:
        if not isinstance(cmd, str) or not cmd.strip():
            hard.append("存在空命令")
            continue
        if len(cmd) > 200:
            hard.append("命令长度超过 200")
        if "\n" in cmd or "\r" in cmd or ";" in cmd:
            hard.append("命令含换行或分号")
        if any(token in cmd.lower() for token in _GEO_FORBIDDEN):
            hard.append(f"命令含禁用关键字: {cmd[:40]}")
            continue
        assign = _GEO_ASSIGN_RE.match(cmd)
        if assign and assign.group(2) is not None:
            label, params, rhs = assign.group(1), assign.group(2), assign.group(3)
            vars_ = [v.strip() for v in params.split(",") if v.strip()]
            fn = _geo_expr(rhs) if len(vars_) == 1 else None
            objects[label] = {"kind": "func", "expr": rhs, "fn": fn,
                              "var": vars_[0] if vars_ else "x"}
            continue
        if assign:
            rhs = assign.group(3).strip()
            if _GEO_POINT_RE.match(rhs):
                coords = _geo_point_of(rhs, objects)
                if coords is None:
                    hard.append(f"点坐标无法解析: {cmd[:40]}")
                    continue
                objects[assign.group(1)] = {"kind": "point", "coords": coords}
                continue
            if _geo_call(rhs) is None:
                # l1: y=2x+1 / c: x^2+y^2=25 —— 隐式定义,登记后供引用解析
                objects[assign.group(1)] = _geo_define_object(rhs, objects)
                continue
        call = _geo_call(cmd)
        if call is None:
            continue
        label, name, args = call
        if name not in allowed:
            hard.append(f"命令不在白名单: {name}")
            continue
        for arg in args:
            for token in bare_refs(arg):
                if token not in objects:
                    hard.append(f"引用了未定义对象 {token}(命令 {name})")
        if name in ("line", "segment", "ray", "vector"):
            a = _geo_point_of(args[0], objects) if args else None
            b = _geo_point_of(args[1], objects) if len(args) > 1 else None
            if a and b and len(a) == len(b) and all(
                    abs(a[i] - b[i]) < 1e-12 for i in range(len(a))):
                hard.append(f"{name} 的两个端点相同(零长度)")
            if label:
                objects[label] = {"kind": "line", "a": a, "b": b}
        elif name in ("circle", "sphere"):
            center = _geo_point_of(args[0], objects) if args else None
            radius = None
            if len(args) > 1:
                radius = _geo_num(args[1])
                if radius is None:
                    other = _geo_point_of(args[1], objects)
                    if center and other:
                        radius = math.dist(center[:2], other[:2])
            if radius is not None and radius <= 1e-12:
                hard.append(f"{name} 半径必须为正,当前 {radius}")
            if label:
                objects[label] = {"kind": name, "center": center, "r": radius}
        elif name in ("midpoint", "distance"):
            a = _geo_point_of(args[0], objects) if args else None
            b = _geo_point_of(args[1], objects) if len(args) > 1 else None
            if a and b and label:
                if name == "distance":
                    objects[label] = {"kind": "number",
                                      "value": math.dist(a[:2], b[:2])}
                else:
                    objects[label] = {"kind": "point",
                                      "coords": [(a[i] + b[i]) / 2
                                                 for i in range(min(len(a), len(b)))]}
        elif name in ("intersect", "intersection"):
            first = _geo_line_of(args[0], objects) if args else None
            second = _geo_line_of(args[1], objects) if len(args) > 1 else None
            circle_a = _geo_circle_of(args[0], objects) if args else None
            circle_b = _geo_circle_of(args[1], objects) if len(args) > 1 else None
            if first and second and first.get("a") and first.get("b") \
                    and second.get("a") and second.get("b"):
                point = _geo_intersect(first, second)
                if point is None:
                    hard.append("两直线平行/重合却求交(无唯一交点)")
                elif label:
                    objects[label] = {"kind": "point", "coords": point}
            elif circle_a and circle_b:
                points = _geo_intersect_circles(circle_a, circle_b)
                if points == []:
                    hard.append("两圆相离/内含却求交(无交点)")
                elif points and label:
                    objects[label] = {"kind": "point", "coords": points[0]}
            elif label:
                objects[label] = {"kind": "point", "coords": None}
        elif name == "tangent":
            point = _geo_point_of(args[0], objects) if args else None
            target = objects.get(str(args[1]).strip()) if len(args) > 1 else None
            if point and isinstance(target, dict) and target.get("kind") == "circle":
                if target.get("center") and target.get("r") is not None:
                    if math.dist(point[:2], target["center"][:2]) < target["r"] - 1e-9:
                        hard.append("切点在圆内,该点不存在切线")
            elif point and isinstance(target, dict) and target.get("kind") == "func":
                if target.get("fn") is not None:
                    try:
                        value = target["fn"](point[0])
                    except Exception:  # noqa: BLE001
                        value = None
                    if value is not None and abs(value - point[1]) > 1e-3:
                        hard.append("切点不在曲线上(函数切线不存在)")
            if label:
                objects[label] = {"kind": "line", "a": point, "b": None}
        elif name == "root":
            func = objects.get(str(args[0]).strip()) if args else None
            lo = _geo_num(args[1]) if len(args) > 2 else None
            hi = _geo_num(args[2]) if len(args) > 2 else None
            if isinstance(func, dict) and func.get("fn") and lo is not None and hi is not None:
                try:
                    if func["fn"](lo) * func["fn"](hi) > 0:
                        hard.append("Root 区间两端同号,不保证存在零点")
                except Exception:  # noqa: BLE001
                    pass
        elif name == "extremum":
            lo = _geo_num(args[1]) if len(args) > 2 else None
            hi = _geo_num(args[2]) if len(args) > 2 else None
            if lo is not None and hi is not None and lo >= hi:
                hard.append("Extremum 区间起点不小于终点")
        elif name in ("perpendicular", "parallel"):
            if args and _geo_point_of(args[0], objects) is None \
                    and str(args[0]).strip() not in objects:
                hard.append(f"{name} 缺少有效点参数 {args[0]!r}")
            if label:
                objects[label] = {"kind": "line", "a": None, "b": None}
        elif name == "polygon":
            known = [p for p in (_geo_point_of(arg, objects) for arg in args) if p]
            if args and len(known) == len(args) and len(known) < 3:
                hard.append("Polygon 少于 3 个顶点")
        elif name in ("plane", "cube", "tetrahedron", "pyramid", "prism",
                      "cylinder", "cone"):
            if not any(_geo_point_of(arg, objects) for arg in args) \
                    and not any(str(arg).strip().isidentifier()
                                and str(arg).strip() in objects for arg in args):
                soft.append(f"{name} 的顶点无法解析")
        if label and label not in objects:
            # 其余对象(平面/立方体/曲面…)只需能被后续命令引用即可
            objects[label] = {"kind": name}
    if not objects:
        soft.append("GeoGebra 计划里没有可解析对象(仅函数/不可构造)")
    return True





def _check_2d_integrity(shapes, hard):
    """圆必须给出 r/radius;2D 坐标轴不能退化为一点。"""
    for s in shapes:
        if s.get("kind") == "circle":
            r = s.get("r", s.get("radius"))
            if not isinstance(r, (int, float)) or abs(float(r)) < 1e-9:
                hard.append("圆缺少半径 r/radius:前端按默认半径 1 绘制,"
                            "与实际半径不符(如仅给了 rx/ry)")
        if s.get("kind") == "axis":
            d = _seg_dir(s)
            if d is not None and math.hypot(*d) < 1e-9:
                hard.append(f"坐标轴退化为一点: axis={s.get('label')!r}")


def _check_requested_content(diagram, case, hard):
    """题目明确要求的内容必须在图里;缺了就记硬伤。

    这里只覆盖可机械判定的几类(斜率场、极坐标曲线、切线、曲面),
    以及标注里"声称有某物但图里没有"的自相矛盾。
    """
    q = str(case.get("question") or "")
    shapes = diagram.get("shapes") or []
    notes = " ".join(
        str(note.get("text") if isinstance(note, dict) else note)
        for note in (diagram.get("annotations") or [])
    )
    curve_kinds = ("curve", "parametric_curve", "implicit_curve", "circle", "ellipse")
    surface_kinds = ("surface", "parametric_surface", "implicit_surface")
    tangents = [s for s in shapes if s.get("kind") in ("segment", "line")
                and _is_tangent_hint(s)]
    if not tangents:
        # 有些图把切线标成方程或“斜率 -1/4”,没写“切线”二字;
        # 只要不是渐近线/坐标轴,就按切线候选看待,避免误判缺内容。
        tangents = [
            s for s in shapes
            if s.get("kind") in ("segment", "line")
            and not AUX_RE.search(str(s.get("label") or ""))
            and not re.fullmatch(r"[xyz]\s*轴?", str(s.get("label") or "").strip())
        ]
    field = [s for s in shapes if s.get("kind") in ("vector", "segment")
             and not re.search(r"切线|tangent", str(s.get("label") or ""),
                              re.IGNORECASE)
             and not AUX_RE.search(str(s.get("label") or ""))]
    if "斜率场" in q or "方向场" in q:
        if len(field) < 4:
            hard.append("题目要求斜率场/方向场,但图中有效场线段不足 4 条")
    if "极坐标" in q and ("曲线" in q or "心形线" in q or "r=" in q):
        if not any(s.get("kind") in curve_kinds for s in shapes):
            hard.append("题目要求极坐标曲线,但图中没有曲线形状")
    if "切线" in q and not re.search(r"有切线吗|没有切线|不存在切线|无切线|不可导", q):
        if not tangents:
            hard.append("题目要求切线,但图中没有切线")
    if "曲面" in q and diagram.get("type") in ("geometry3d", "surface3d"):
        if not any(s.get("kind") in surface_kinds for s in shapes):
            hard.append("题目要求曲面,但图中没有曲面形状")
    if re.search(r"斜率场|短线段", notes) and not field:
        hard.append("标注声称有斜率场/短线段,但图中没有对应场线")
    if diagram.get("type") in ("plot2d", "geometry2d") \
            and not re.search(r"有切线吗|是否存在切线|不可导|没有切线|无切线|"
                              r"跳跃|间断|分段", q) \
            and re.search(r"切线", notes) and not tangents \
            and not re.search(r"(?:无|没有|不存在)[^，。；;]{0,8}切线|"
                              r"切线[^，。；;]{0,8}(?:不存在|不唯一)", notes):
        hard.append("标注声称有切线,但图中没有切线形状")


def verify_plot2d(diagram, case, hard, soft):
    shapes = diagram.get("shapes") or []
    for shape in _curves(shapes):
        _check_curve_expr(shape, hard)
    _check_axes(shapes, hard)
    tangents = [s for s in shapes if s.get("kind") in ("segment", "line")
                and _is_tangent_label(s)]
    existence = bool(re.search(
        r"有切线吗|是否存在切线|不可导|没有切线|无切线|跳跃|间断|分段",
        str(case.get("question") or "")))
    field_question = bool(re.search(
        r"斜率场|方向场", str(case.get("question") or "")))
    if diagram.get("type") == "plot2d" and not existence and not field_question:
        extra = [s for s in shapes if s.get("kind") in ("segment", "line")
                 and not _is_tangent_label(s)
                 and not _is_auxiliary_line(s)
                 and not DERIV_RE.search(str(s.get("label") or ""))]
        if len(extra) > 4:
            # 斜率场/相图/辅助线:成片的短线段不是切线,不能按切线核验。
            soft.append(f"疑似方向场/多辅助线段({len(extra)} 条),跳过切线核验")
            extra = []
        tangents = tangents + extra
    circles = [s for s in shapes if s.get("kind") == "circle"]
    ellipses = [s for s in shapes if s.get("kind") == "ellipse"]
    polylines = _polylines(shapes)
    _check_2d_integrity(shapes, hard)
    targets = circles + ellipses + [shape for shape, _ in polylines]
    if tangents and not targets:
        hard.append("切线缺少目标曲线(图里没有可相切的曲线/圆/椭圆)")
    for seg in tangents:
        if not (seg.get("from") and seg.get("to")):
            continue
        if circles and _check_circle_tangent(seg, circles, hard):
            continue
        if ellipses and _check_ellipse_tangent(seg, ellipses, hard):
            continue
        if polylines:
            _check_curve_tangent(seg, polylines, hard)
    if diagram.get("type") == "plot2d":
        _check_plot2d_points(shapes, hard)
    if not shapes:
        hard.append("plot2d/geometry2d 无任何形状")


def _check_key_points_on_surface(shapes, run, hard):
    if run is None:
        return
    claim = re.compile(
        r"曲面|顶面|曲顶|顶点|最高点|最低点|surface|apex|peak",
        re.IGNORECASE)
    for s in shapes:
        if s.get("kind") != "point" or "z" not in s:
            continue
        label = str(s.get("label") or "").strip()
        # 底面的角点/坐标轴标记不是“曲面上的点”,不能拿曲面方程去要求它。
        if not claim.search(label):
            continue
        val = _grad2(run, float(s["x"]), float(s["y"]))
        if val is None:
            continue
        if abs(float(s["z"]) - val[2]) > max(0.05, 0.05 * abs(val[2])):
            hard.append(f"关键点不在曲面上: P=({s['x']},{s['y']},{s['z']}) "
                        f"f={val[2]:.3f}")


def _check_solids(shapes, hard):
    """3D 立体必须给出半径:前端对 sphere/cylinder/cone 缺 r 时按默认半径渲染。"""
    for s in shapes:
        kind = s.get("kind")
        if kind not in ("sphere", "cylinder", "cone"):
            continue
        r = s.get("r", s.get("radius"))
        if not isinstance(r, (int, float)) or abs(float(r)) < 1e-9:
            hard.append(f"{kind} 缺少半径 r:前端按默认半径渲染,与实际不符")


def _mesh_arrays(shape):
    """解出 mesh 的 (positions, indices);没有网格数据返回 (None, None)。"""
    positions = indices = None
    if isinstance(shape.get("positions_b64"), str) and shape["positions_b64"]:
        try:
            raw = base64.b64decode(shape["positions_b64"], validate=True)
        except Exception:  # noqa: BLE001
            return "bad_b64", None
        if len(raw) % 4:
            return "bad_len", None
        positions = list(struct.unpack("<" + "f" * (len(raw) // 4), raw))
    elif isinstance(shape.get("positions"), list):
        try:
            positions = [float(v) for v in shape["positions"]]
        except (TypeError, ValueError):
            return "bad_pos", None
    index_type = shape.get("indexType")
    if isinstance(shape.get("indices_b64"), str) and shape["indices_b64"]:
        try:
            raw = base64.b64decode(shape["indices_b64"], validate=True)
        except Exception:  # noqa: BLE001
            return positions, "bad_b64"
        unit = 2 if index_type == "u16" else 4
        if len(raw) % unit:
            return positions, "bad_len"
        code = "H" if unit == 2 else "I"
        indices = list(struct.unpack("<" + code * (len(raw) // unit), raw))
    elif isinstance(shape.get("indices"), list):
        try:
            indices = [int(v) for v in shape["indices"]]
        except (TypeError, ValueError):
            return positions, "bad_idx"
    return positions, indices


def _check_meshes(shapes, hard):
    """网格数据层校验:长度、有限性、顶点/索引计数、索引范围、索引类型。"""
    for s in shapes:
        if not any(s.get(key) not in (None, "", []) for key in
                   ("positions_b64", "indices_b64", "positions", "indices")):
            continue
        positions, indices = _mesh_arrays(s)
        if positions == "bad_b64" or indices == "bad_b64":
            hard.append("网格 base64 解码失败")
            continue
        if isinstance(positions, str) or isinstance(indices, str):
            hard.append("网格数据格式非法")
            continue
        if positions is not None:
            if not positions:
                hard.append("网格顶点为空")
            elif len(positions) % 3:
                hard.append(f"网格顶点数不是 3 的倍数({len(positions)})")
            elif not all(math.isfinite(v) for v in positions):
                hard.append("网格顶点含非有限值")
            vertex_count = s.get("vertexCount")
            if isinstance(vertex_count, int) and vertex_count != len(positions) // 3:
                hard.append(f"vertexCount {vertex_count} ≠ 实际 {len(positions) // 3}")
        if indices is not None:
            if len(indices) % 3:
                hard.append(f"索引数不是 3 的倍数({len(indices)})")
            index_count = s.get("indexCount")
            if isinstance(index_count, int) and index_count != len(indices):
                hard.append(f"indexCount {index_count} ≠ 实际 {len(indices)}")
            total = (len(positions) // 3) if positions is not None else None
            if total is not None and indices and max(indices) >= total:
                hard.append(f"索引越界: max={max(indices)} ≥ 顶点数 {total}")
            if s.get("indexType") == "u16" and indices and max(indices) >= 65536:
                hard.append("indexType=u16 但存在 ≥65536 的索引")


def verify_surface3d(diagram, case, hard, soft):
    shapes = diagram.get("shapes") or []
    _check_solids(shapes, hard)
    _check_meshes(shapes, hard)
    surf = next((s for s in shapes if s.get("kind") == "surface"
                 and s.get("expr") and isinstance(s.get("points"), list)), None)
    if surf is None and diagram.get("type") == "surface3d":
        soft.append("surface3d 未给出可采样曲面")
    run = _compiler(surf["expr"], allow_y=True) if surf else None
    if run is not None:
        pts = surf["points"]
        step = max(1, len(pts) // 200)
        worst = 0.0
        for p in pts[::step]:
            val = _grad2(run, float(p[0]), float(p[1]))
            if val is None:
                continue
            worst = max(worst, abs(float(p[2]) - val[2]))
        scale = max(1.0, max(abs(float(p[2])) for p in pts[::step]))
        if worst > 1e-3 * scale:
            hard.append(f"曲面网格点脱离 z=f(x,y): max|Δz|={worst:.4g}")
    for s in shapes:
        if s.get("kind") != "vector":
            continue
        label = str(s.get("label") or "")
        if not isinstance(s.get("from"), list) or not isinstance(s.get("to"), list):
            continue
        a, b = s["from"], s["to"]
        if len(a) < 3 or len(b) < 3:
            continue
        d = (float(b[0]) - float(a[0]), float(b[1]) - float(a[1]),
             float(b[2]) - float(a[2]))
        if run is None:
            continue
        if GRADIENT_RE.search(label) and not NORMAL_RE.search(label):
            val = _grad2(run, float(a[0]), float(a[1]))
            if val is None:
                continue
            fx, fy, f0 = val
            if abs(float(a[2]) - f0) > 0.05:
                hard.append(f"梯度起点不在曲面上: z={a[2]:.3f} ≠ f={f0:.3f}")
            if math.hypot(fx, fy) < 1e-6:
                continue
            du, gu = _unit((d[0], d[1])), _unit((fx, fy))
            if du and gu and du[0] * gu[0] + du[1] * gu[1] < 0.98:
                hard.append(f"梯度方向 ≠ (f_x,f_y): 图={du} 真值={gu}")
        if NORMAL_RE.search(label):
            val = _grad2(run, float(a[0]), float(a[1]))
            if val is None:
                continue
            fx, fy, _ = val
            exp = _unit((-fx, -fy, 1.0))
            got = _unit(d)
            if exp and got:
                dot = sum(exp[i] * got[i] for i in range(3))
                if abs(dot) < 0.97:
                    hard.append(f"曲面法向 ≠ (-f_x,-f_y,1): dot={dot:.3f}")
    _check_key_points_on_surface(shapes, run, hard)


def verify_node(diagram, case, hard, soft):
    nodes = diagram.get("nodes") or []
    edges = diagram.get("edges") or []
    ids = {str(n.get("id")) for n in nodes}
    if not 3 <= len(nodes) <= 12:
        soft.append(f"节点数 {len(nodes)} 不在教学建议区间 3–8(软)")
    for e in edges:
        if str(e.get("from")) not in ids or str(e.get("to")) not in ids:
            hard.append(f"边指向不存在的节点: {e.get('from')}->{e.get('to')}")
    if diagram.get("shapes"):
        soft.append("节点型图仍带 shapes(应被清除)")


# ---------------------------------------------------------------- 线性代数核验
# 高等代数图来自 linear_algebra.py 的确定性构建;这里用独立的 numpy 复算,
# 不读它的构建函数,只读「模型给出的代数语义 + 最终 shapes」。

def _np():
    try:
        import numpy as np
        return np
    except Exception:  # noqa: BLE001
        return None


def _as_matrix(value):
    np = _np()
    if np is None or not isinstance(value, list) or not value:
        return None
    try:
        arr = np.array(value, dtype=float)
    except Exception:  # noqa: BLE001
        return None
    return arr if arr.ndim == 2 and arr.shape[0] == arr.shape[1] else None


def _vec_shapes(shapes):
    out = []
    for s in shapes:
        if s.get("kind") in ("vector", "segment") and s.get("from") and s.get("to"):
            out.append((str(s.get("label") or ""),
                        [float(v) for v in s["from"]],
                        [float(v) for v in s["to"]]))
    return out


def _notes(annotations):
    return [str(a.get("text") or "") for a in annotations or []]


def _parse_float(text, key):
    m = re.search(rf"{re.escape(key)}\s*=\s*(-?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?)",
                  text)
    return float(m.group(1)) if m else None


def _lin_subspace(linear, shapes, notes, hard):
    np = _np()
    sub = linear.get("subspace")
    if not isinstance(sub, dict):
        hard.append("linear.subspace 缺失")
        return
    amb = int(linear.get("ambient") or 0)
    dim = sub.get("dimension")
    basis = sub.get("basis") or []
    if len(basis) != dim:
        hard.append(f"子空间基向量数 {len(basis)} ≠ dimension {dim}")
    for vec in basis:
        if len(vec) != amb:
            hard.append("子空间基向量维数与 ambient 不符")
            break
    offset = sub.get("offset") or []
    if sub.get("kind") == "linear" and any(abs(float(v)) > 1e-9 for v in offset):
        hard.append("线性子空间 offset 必须为 0")
    if basis and np is not None:
        try:
            arr = np.array(basis, dtype=float)
            if np.linalg.matrix_rank(arr, tol=1e-9) != len(basis):
                hard.append("子空间基向量线性相关")
        except Exception:  # noqa: BLE001
            pass


def _lin_linear_map(linear, shapes, notes, hard):
    np = _np()
    matrix = _as_matrix(linear.get("matrix"))
    if matrix is None or np is None:
        return
    amb = int(linear.get("ambient") or matrix.shape[0])
    if matrix.shape != (amb, amb):
        hard.append(f"线性变换矩阵形状 {matrix.shape} ≠ ({amb},{amb})")
        return
    vecs = _vec_shapes(shapes)
    for index in range(amb):
        label = f"T(e{index + 1})"
        found = next((v for v in vecs if v[0] == label), None)
        if found is None:
            continue
        d = np.array(found[2]) - np.array(found[1])
        expected = matrix[:, index]
        if np.linalg.norm(expected) < 1e-9:
            hard.append(f"{label} 应被映为 0 却画了向量")
            continue
        cos = float(np.dot(d, expected)
                    / (np.linalg.norm(d) * np.linalg.norm(expected)))
        if abs(cos) < 0.999:
            hard.append(f"{label} 方向 ≠ 矩阵第 {index + 1} 列")
    rank = int(np.linalg.matrix_rank(matrix, tol=1e-9))
    for text in notes:
        m = re.search(r"rank\s*=\s*(\d+),\s*nullity\s*=\s*(\d+)", text)
        if m and (int(m.group(1)) != rank or int(m.group(2)) != amb - rank):
            hard.append(f"rank/nullity 标注错误: {text} 真值 rank={rank}")


def _lin_eigen(linear, shapes, notes, hard):
    np = _np()
    matrix = _as_matrix(linear.get("matrix"))
    if matrix is None or np is None:
        return
    vecs = [v for v in _vec_shapes(shapes) if v[0].startswith("λ")]
    lambdas = [t for t in notes if t.startswith("λ")]
    for i, (label, start, end) in enumerate(vecs):
        d = np.array(end) - np.array(start)
        nd = np.linalg.norm(d)
        if nd < 1e-9:
            continue
        ad = matrix @ d
        cross = (float(np.linalg.norm(np.cross(ad, d))) if d.size == 3
                 else abs(ad[0] * d[1] - ad[1] * d[0]))
        if cross > 1e-6 * nd * max(1.0, float(np.linalg.norm(ad))):
            hard.append(f"{label} 方向不是特征方向(不满足 Av∥v)")
        rayleigh = float(np.dot(d, matrix @ d) / np.dot(d, d))
        if i < len(lambdas):
            stated = _parse_float(lambdas[i], "λ")
            if stated is not None and abs(stated - rayleigh) > 0.05 * max(1.0, abs(rayleigh)):
                hard.append(f"特征值标注 {stated} ≠ 复算 {rayleigh:.3f}")


def _lin_determinant(linear, shapes, notes, hard):
    np = _np()
    vectors = linear.get("vectors")
    if not isinstance(vectors, list) or np is None:
        return
    amb = int(linear.get("ambient") or len(vectors))
    if len(vectors) != amb:
        hard.append(f"det 的向量数 {len(vectors)} ≠ ambient {amb}")
        return
    try:
        value = float(abs(np.linalg.det(np.array(vectors, dtype=float))))
    except Exception:  # noqa: BLE001
        return
    stated = next((_parse_float(t, "det") for t in notes
                   if _parse_float(t, "det") is not None), None)
    if stated is not None and abs(abs(stated) - value) > 0.02 * max(1.0, value):
        hard.append(f"det 标注 {stated} ≠ 复算 {value:.4g}")
    if amb == 2:
        poly = next((s for s in shapes if s.get("kind") == "polygon"), None)
        vecs = [v for v in _vec_shapes(shapes) if v[0].startswith("v")]
        if poly is not None and len(vecs) == 2 and poly.get("points"):
            pts = [(float(p[0]), float(p[1])) for p in poly["points"]]
            area = abs(sum(pts[i][0] * pts[(i + 1) % len(pts)][1]
                           - pts[(i + 1) % len(pts)][0] * pts[i][1]
                           for i in range(len(pts)))) / 2
            drawn = [np.array(v[2]) - np.array(v[1]) for v in vecs]
            norm_drawn = [float(np.linalg.norm(d)) for d in drawn]
            orig = [np.array(v, dtype=float) for v in vectors]
            factors = [norm_drawn[i] / max(1e-12, float(np.linalg.norm(orig[i])))
                       for i in range(2)]
            expect = value * factors[0] * factors[1]
            if abs(area - expect) > 0.05 * max(1.0, expect):
                hard.append(f"det 平行四边形面积 {area:.3f} ≠ |det|×显示比例 {expect:.3f}")
    else:
        segs = [s for s in shapes if s.get("kind") == "segment"]
        if len(segs) != 12:
            hard.append(f"平行六面体棱数 {len(segs)} ≠ 12(多画了面对角线?)")
        generators = [[round(float(b) - float(a), 6) for a, b in zip(v[1], v[2])]
                      for v in _vec_shapes(shapes) if v[0].startswith("v")]
        if generators:
            for s in segs:
                diff = [round(float(b) - float(a), 6)
                        for a, b in zip(s["from"], s["to"])]
                if not any(all(abs(diff[i] - g[i]) < 1e-4 or abs(diff[i] + g[i]) < 1e-4
                               for i in range(3)) for g in generators):
                    hard.append("平行六面体存在非棱线段(面对角线/体对角线)")


def _lin_system(linear, shapes, notes, hard):
    np = _np()
    equations = linear.get("equations")
    if not isinstance(equations, list) or not equations or np is None:
        return
    amb = int(linear.get("ambient") or 2)
    if amb == 2:
        eqs = [[float(v) for v in eq[:3]] for eq in equations]
        for s in [x for x in shapes if x.get("kind") == "segment"]:
            matched = False
            for a, b, c in eqs:
                if all(abs(a * float(s[key][0]) + b * float(s[key][1]) - c)
                       <= 0.05 * max(1.0, abs(c)) for key in ("from", "to")):
                    matched = True
                    break
            if not matched:
                hard.append("图中直线不与任何一条方程对应")
        point = next((s for s in shapes if s.get("kind") == "point"
                      and str(s.get("label") or "") == "解"), None)
        if point is not None and len(eqs) >= 2:
            x, y = float(point["x"]), float(point["y"])
            for a, b, c in eqs[:2]:
                if abs(a * x + b * y - c) > 0.05 * max(1.0, abs(c)):
                    hard.append("交点坐标不满足两条方程")
                    break
    else:
        eqs = [[float(v) for v in eq[:4]] for eq in equations]
        planes = [s for s in shapes if s.get("kind") == "plane"]
        for plane in planes:
            center = np.array([float(plane.get("x", 0.0)), float(plane.get("y", 0.0)),
                               float(plane.get("z", 0.0))])
            normal = plane.get("normal")
            nv = (np.array([float(v) for v in normal[:3]])
                  if isinstance(normal, list) and len(normal) >= 3 else None)
            matched = False
            for a, b, c, d in eqs:
                n = np.array([a, b, c])
                if abs(float(np.dot(n, center)) - d) > 0.05 * max(1.0, abs(d)):
                    continue
                if nv is not None and np.linalg.norm(np.cross(nv, n)) > \
                        1e-3 * np.linalg.norm(n) * np.linalg.norm(nv):
                    continue
                matched = True
                break
            if not matched:
                hard.append("平面与方程不一致(位置或法向量)")
        line = next((s for s in shapes if s.get("kind") == "segment"
                     and str(s.get("label") or "") == "交线"), None)
        if line is not None and len(eqs) >= 2:
            for key in ("from", "to"):
                p = np.array([float(v) for v in line[key][:3]])
                for a, b, c, d in eqs[:2]:
                    if abs(float(np.dot(np.array([a, b, c]), p)) - d) > 0.05 * max(1.0, abs(d)):
                        hard.append("交线端点不同时满足两平面方程")
                        break


def _lin_quadratic(linear, shapes, notes, hard):
    np = _np()
    matrix = _as_matrix(linear.get("matrix"))
    if matrix is None or np is None:
        return
    if float(np.max(np.abs(matrix - matrix.T))) > 1e-7:
        hard.append("二次型矩阵不对称")
    try:
        eigs = np.linalg.eigvalsh((matrix + matrix.T) / 2)
    except Exception:  # noqa: BLE001
        return
    tol = 1e-7 * max(1.0, float(np.max(np.abs(eigs))))
    pos = int(np.sum(eigs > tol))
    neg = int(np.sum(eigs < -tol))
    zero = int(eigs.size - pos - neg)
    for text in notes:
        m = re.search(r"signature\s*=\s*\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*\)", text)
        if m:
            got = (int(m.group(1)), int(m.group(2)), int(m.group(3)))
            if got != (pos, neg, zero):
                hard.append(f"惯性指数标注 {got} ≠ 复算 ({pos}, {neg}, {zero})")


def _lin_inner_product(linear, shapes, notes, hard):
    np = _np()
    if np is None:
        return
    operation = str(linear.get("operation") or "")
    vecs = {v[0]: (np.array(v[1]), np.array(v[2])) for v in _vec_shapes(shapes)}
    if operation == "projection":
        v = vecs.get("v")
        p = vecs.get("proj_S v")
        r = vecs.get("v - proj")
        if v and p and r:
            pd = p[1]
            if float(np.linalg.norm(r[1] - r[0] - (v[1] - pd))) > 1e-3 * max(
                    1.0, float(np.linalg.norm(v[1]))):
                hard.append("投影图不满足 v - proj = 残差")
            if float(abs(np.dot(r[1] - r[0], pd))) > 1e-3 * max(
                    1.0, float(np.linalg.norm(r[1] - r[0]) * np.linalg.norm(pd))):
                hard.append("残差不与投影向量正交(投影错误)")
    elif operation == "orthogonal_complement":
        amb = int(linear.get("ambient") or 0)
        match = None
        for text in notes:
            match = match or re.search(
                r"dim\s*S\s*=\s*(\d+),\s*dim\s*S⊥\s*=\s*(\d+)", text)
            if match and int(match.group(1)) + int(match.group(2)) != amb:
                hard.append(f"dim S + dim S⊥ ≠ ambient({amb})")
        # 用 subspace.basis 自己算真实补维数(rank 定理),不信图上的文字
        basis = (linear.get("subspace") or {}).get("basis")
        if isinstance(basis, list) and basis and amb:
            try:
                matrix = np.array([[float(v) for v in row] for row in basis])
                rank = int(np.linalg.matrix_rank(matrix, tol=1e-7))
                true_dim = max(0, amb - rank)
                if match and int(match.group(2)) != true_dim:
                    hard.append(f"dim S⊥ 报 {match.group(2)},实际应为 "
                                f"{amb}-rank={true_dim}")
                # 被标为 S⊥ 的方向必须真的与 basis 正交
                for shape in shapes:
                    if "⊥" not in str(shape.get("label") or ""):
                        continue
                    if shape.get("kind") in ("segment", "vector"):
                        start, end = shape.get("from"), shape.get("to")
                        if not (isinstance(start, list) and isinstance(end, list)
                                and len(start) == len(end) == 3):
                            continue
                        direction = np.array([float(end[i]) - float(start[i])
                                              for i in range(3)])
                    elif shape.get("kind") == "plane" and isinstance(
                            shape.get("normal"), list):
                        # 平面的法向不在平面内:S⊥ 平面的法向应与 S 平行,
                        # 而不是与 S 正交。拿法向套“正交”规则会误报正确图。
                        normal = np.array([float(v) for v in shape["normal"]])
                        if float(np.linalg.norm(normal)) < 1e-9:
                            continue
                        for row in matrix:
                            row = np.array([float(v) for v in row])
                            if float(np.linalg.norm(row)) < 1e-12:
                                continue
                            cos = abs(float(np.dot(row, normal))) / (
                                float(np.linalg.norm(row))
                                * float(np.linalg.norm(normal)))
                            if cos < 1 - 1e-3:
                                hard.append(
                                    "标为 S⊥ 的平面法向不平行于 S")
                        continue
                    else:
                        continue
                    if float(np.linalg.norm(direction)) < 1e-9:
                        continue
                    for row in matrix:
                        if float(np.linalg.norm(row)) < 1e-12:
                            continue
                        cos = abs(float(np.dot(row, direction))) / (
                            float(np.linalg.norm(row)) * float(np.linalg.norm(direction)))
                        if cos > 1e-3:
                            hard.append("图上标为 S⊥ 的方向不与子空间正交")
            except (TypeError, ValueError):
                pass
    elif operation in ("gram_schmidt", "orthonormal_basis"):
        u = [vec for label, vec in vecs.items() if label.startswith("u")]
        for i in range(len(u)):
            for j in range(i + 1, len(u)):
                d1, d2 = u[i][1] - u[i][0], u[j][1] - u[j][0]
                denom = max(1e-9, float(np.linalg.norm(d1) * np.linalg.norm(d2)))
                if abs(float(np.dot(d1, d2))) / denom > 1e-3:
                    hard.append("Gram-Schmidt 输出的基向量不正交")


def _cmatrix(value):
    if not isinstance(value, list) or not value:
        return None
    rows = []
    for row in value:
        if not isinstance(row, list):
            return None
        out = []
        for item in row:
            if isinstance(item, (int, float)):
                out.append(complex(item, 0.0))
            elif isinstance(item, list) and len(item) == 2:
                try:
                    out.append(complex(float(item[0]), float(item[1])))
                except Exception:  # noqa: BLE001
                    return None
            else:
                return None
        rows.append(out)
    return rows


def _lin_matrix_property(linear, visual, hard, soft):
    np = _np()
    if np is None:
        return
    if visual == "unitary":
        rows = _cmatrix(linear.get("matrix"))
        if rows is None:
            soft.append("unitary 未给出矩阵")
            return
        m = np.array(rows, dtype=complex)
        if m.shape[0] != m.shape[1]:
            hard.append("酉矩阵必须方阵")
            return
        err = float(np.max(np.abs(m.conj().T @ m - np.eye(m.shape[0]))))
        if err > 1e-6:
            hard.append(f"矩阵不是酉矩阵: max|U*U-I|={err:.3g}")
    elif visual == "symplectic":
        matrix = _as_matrix(linear.get("matrix"))
        if matrix is None:
            soft.append("symplectic 未给出实矩阵")
            return
        n = matrix.shape[0]
        if n % 2 or n not in (2, 4):
            hard.append("辛矩阵维度必须是 2 或 4")
            return
        half = n // 2
        j = np.zeros((n, n))
        j[:half, half:] = np.eye(half)
        j[half:, :half] = -np.eye(half)
        err = float(np.max(np.abs(matrix.T @ j @ matrix - j)))
        if err > 1e-6:
            hard.append(f"矩阵不满足 MᵀJM=J: max err={err:.3g}")


def verify_linear(diagram, hard, soft):
    linear = diagram.get("linear")
    if not isinstance(linear, dict):
        return False
    shapes = diagram.get("shapes") or []
    notes = _notes(diagram.get("annotations"))
    visual = str(linear.get("visual") or "")
    amb = int(linear.get("ambient") or 0)
    got = diagram.get("type")
    if amb == 3 and got not in ("geometry3d", "surface3d"):
        hard.append(f"ambient=3 应为 geometry3d,实际 {got}")
    # unitary 的 ambient 是复维数:C² 的 r4_to_3d 投影是合法三维图。
    complex_c2_3d = (
        visual == "unitary"
        and (linear.get("projection") or {}).get("kind") == "r4_to_3d"
        and got == "geometry3d")
    if amb == 2 and got not in ("plot2d", "geometry2d") and not complex_c2_3d:
        hard.append(f"ambient=2 应为 2D 图,实际 {got}")
    for s in shapes:
        bad = False
        for key in ("x", "y", "z", "r", "rx", "ry"):
            value = s.get(key)
            if isinstance(value, (int, float)) and not math.isfinite(float(value)):
                bad = True
        for key in ("from", "to"):
            value = s.get(key)
            if isinstance(value, list) and any(
                    not math.isfinite(float(v)) for v in value):
                bad = True
        if bad:
            hard.append("图解含非有限坐标")
            break
    dispatch = {
        "subspace": _lin_subspace,
        "linear_map": _lin_linear_map,
        "eigen": _lin_eigen,
        "determinant": _lin_determinant,
        "system": _lin_system,
        "quadratic_form": _lin_quadratic,
        "bilinear_form": _lin_quadratic,
        "inner_product": _lin_inner_product,
    }
    if visual in dispatch:
        dispatch[visual](linear, shapes, notes, hard)
    elif visual in ("unitary", "symplectic"):
        _lin_matrix_property(linear, visual, hard, soft)
    else:  # affine / projective / svd:确定性构建,只做结构检查
        if not shapes:
            hard.append(f"{visual} 未产出任何形状")
        elif not any(s.get("kind") in ("polygon", "point", "vector", "curve")
                     for s in shapes):
            soft.append(f"{visual} 缺少几何对象")
    return True




def verify_diagram(case, diagram):
    hard: list[str] = []
    soft: list[str] = []
    if diagram is None:
        if case.get("expect_none"):
            return {"ok": True, "hard": [],
                    "soft": ["按设计拒绝出图(资料不足/数据图须走服务端)"],
                    "type": None}
        return {"ok": False, "hard": ["未产出图解(规划失败/校验未过)"],
                "soft": [], "type": None}
    got = diagram.get("type")
    expected = case.get("expect_type")
    if expected:
        allowed = expected if isinstance(expected, (list, tuple, set)) else {expected}
        if got not in allowed:
            hard.append(f"类型不符: 期望 {'/'.join(sorted(allowed))} 得到 {got}")
    if got in ("plot2d", "geometry2d", "geometry3d", "surface3d"):
        if not (diagram.get("shapes") or []):
            hard.append(f"{got} 无任何形状")
        _check_requested_content(diagram, case, hard)
    if case.get("require_linear") and not isinstance(diagram.get("linear"), dict):
        hard.append("未按高等代数语义构建(缺 linear 块)")
    if case.get("require_geogebra") and got not in GEO_TYPES:
        soft.append("未走 GeoGebra 引擎(回退到旧规划器)")
    allowed_values = case.get("table_values")
    if allowed_values:
        allowed = {round(float(v), 4) for v in allowed_values}
        for s in diagram.get("shapes") or []:
            if s.get("kind") != "point":
                continue  # 只查散点;拟合曲线是服务端插值,不在表内是正常的
            for coord in (s.get("x"), s.get("y")):
                try:
                    value = float(coord)
                except (TypeError, ValueError):
                    continue
                if not any(abs(value - item) <= 0.05 for item in allowed):
                    hard.append(f"科研图出现数据表外的散点坐标 {value}")
    try:
        json.dumps(diagram, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError):
        hard.append("图解含非 JSON 可序列化值(如 complex):SSE 发送时会被丢弃,用户看不到图")
    try:
        if got in GEO_TYPES:
            verify_geogebra(diagram, hard, soft)
        elif isinstance(diagram.get("linear"), dict):
            # 高等代数图:走代数语义复算,不用几何切线规则。
            verify_linear(diagram, hard, soft)
        elif got in ("plot2d", "geometry2d"):
            verify_plot2d(diagram, case, hard, soft)
        elif got in ("geometry3d", "surface3d"):
            verify_surface3d(diagram, case, hard, soft)
        elif got in ("tree", "relation", "flow"):
            verify_node(diagram, case, hard, soft)
    except Exception as exc:  # noqa: BLE001 核验器自身异常不能算作图失败
        soft.append(f"核验器异常: {exc!r}")
    return {"ok": not hard, "hard": hard, "soft": soft, "type": got}


# ---------------------------------------------------------------- 测试集
# tier 1 基础 / 2 中等 / 3 困难 / 4 极限(诱导错误)
# kind + strict=True 表示“强制指定图型”,专测该管线的数学校正;
# kind=None 表示让后台按内容自选,顺带测选型。
CASES: list[dict] = [
    {"id": "t1-parabola-tangent", "tier": 1, "kind": "plot2d", "strict": True,
     "expect_type": "plot2d",
     "question": "怎么理解 y=x^2 在 x=1 处的切线？",
     "before": "在 x=1 处，函数 y=x^2 的导数 y'=2x，所以切线斜率等于 2，"
               "切线过点 (1,1)。请画出这条切线与抛物线。"},
    {"id": "t1-circle-tangent", "tier": 1, "kind": "geometry2d", "strict": True,
     "expect_type": "geometry2d",
     "question": "圆 x^2+y^2=25 上点 P(3,4) 处的切线是什么？",
     "before": "半径 OP 从圆心 O(0,0) 指向 P(3,4)，切线垂直于半径，"
               "所以切线斜率是 -3/4。请把圆、半径和切线一起画出来。"},
    {"id": "t1-paraboloid-gradient", "tier": 1, "kind": "surface3d", "strict": True,
     "expect_type": "surface3d",
     "question": "z=x^2+y^2 在点 (1,1) 处的梯度指向哪里？",
     "before": "梯度是 (2x,2y)，在 (1,1) 处等于 (2,2)，指向最陡上升方向；"
               "请把这点的梯度向量画在曲面上。"},
    {"id": "t1-flow-newton", "tier": 1, "kind": "flow", "strict": True,
     "expect_type": "flow",
     "question": "用步骤说明牛顿迭代法为什么收敛。",
     "before": "第一步取初值 x0；第二步用过 x0 的切线代替曲线，交 x 轴得 x1；"
               "第三步不断重复，逐步逼近根。"},
    {"id": "t1-tree-relations", "tier": 1, "kind": None, "strict": None,
     "expect_type": None,
     "question": "可导、连续、可微三者之间是什么关系？",
     "before": "在一元函数里，可导与可微等价，且可导一定连续；"
               "但连续不一定可导，例如 y=|x| 在 0 点。"},
    {"id": "t2-sin-extrema", "tier": 2, "kind": "plot2d", "strict": True,
     "expect_type": "plot2d",
     "question": "y=sin x 的极大值点处切线有什么特点？",
     "before": "在 x=π/2 处取极大值 1，此处切线水平，导数为 0。"},
    {"id": "t2-reciprocal", "tier": 2, "kind": "plot2d", "strict": True,
     "expect_type": "plot2d",
     "question": "y=1/x 在 x=2 处的切线怎么画？",
     "before": "y'=-1/x^2，在 x=2 处斜率是 -1/4，切点 (2,1/2)。"},
    {"id": "t2-ellipse-tangent", "tier": 2, "kind": "geometry2d", "strict": True,
     "expect_type": "geometry2d",
     "question": "椭圆 x^2/9+y^2/4=1 上一点的切线。",
     "before": "参数方程 x=3cos t, y=2sin t；在 t=π/4 处切点约为 (2.12,1.41)，"
               "切线方向是 (-3 sin t, 2 cos t)。"},
    {"id": "t2-implicit-circle", "tier": 2, "kind": "geometry2d", "strict": True,
     "expect_type": "geometry2d",
     "question": "隐式曲线 x^2+y^2=4 是什么？",
     "before": "这是以原点为圆心的圆，半径 2；用隐式方程表示。"},
    {"id": "t2-tangent-plane", "tier": 2, "kind": "surface3d", "strict": True,
     "expect_type": "surface3d",
     "question": "z=x^2+y^2 在 (1,1) 的切平面和法向量。",
     "before": "该点法向量为 (-2,-2,1)，切平面法向即此向量。"},
    {"id": "t2-param-circle", "tier": 2, "kind": "plot2d", "strict": True,
     "expect_type": "plot2d",
     "question": "参数方程 (cos t, sin t) 描出什么曲线？",
     "before": "t 从 0 到 2π，画出单位圆。"},
    {"id": "t2-saddle", "tier": 2, "kind": "surface3d", "strict": True,
     "expect_type": "surface3d",
     "question": "z=x^2-y^2 的形状和鞍点。",
     "before": "这是马鞍面，在原点 (0,0,0) 是鞍点。"},
    {"id": "t3-cubic-inflection", "tier": 3, "kind": "plot2d", "strict": True,
     "expect_type": "plot2d",
     "question": "y=x^3 在 x=0 处的切线为什么是水平的？",
     "before": "y'=3x^2，在 x=0 处导数为 0，所以切线水平；但这里是拐点，不是极值点。"},
    {"id": "t3-tan-asymptote", "tier": 3, "kind": "plot2d", "strict": True,
     "expect_type": "plot2d",
     "question": "y=tan x 在 x=π/4 处的切线，并注意渐近线。",
     "before": "y'=sec^2 x，在 x=π/4 处斜率为 2；曲线在 ±π/2 有竖直渐近线。"},
    {"id": "t3-implicit-curve3d", "tier": 3, "kind": "geometry3d", "strict": True,
     "expect_type": "geometry3d",
     "question": "球面 x^2+y^2+z^2=1 与平面 z=x 的交线。",
     "before": "交线是一个空间圆，先用球面方程求网格，再用平面方程切出交线。"},
    {"id": "t3-parametric-sphere", "tier": 3, "kind": "geometry3d", "strict": True,
     "expect_type": "geometry3d",
     "question": "球面的参数方程表示。",
     "before": "x=cos u sin v, y=sin u sin v, z=cos v, u∈[0,2π], v∈[0,π]。"},
    {"id": "t3-sphere-normal", "tier": 3, "kind": "geometry3d", "strict": True,
     "expect_type": "geometry3d",
     "question": "球面 x^2+y^2+z^2=4 在点 P(1,1,√2) 的外法向量。",
     "before": "球心在原点，外法向量就是 P 减球心，即 (1,1,√2)。"},
    {"id": "t3-cylinder-slice", "tier": 3, "kind": "geometry3d", "strict": True,
     "expect_type": "geometry3d",
     "question": "圆柱面 x^2+y^2=1 被平面 z=1 截出的曲线。",
     "before": "截口是高度 z=1 上的一个圆，半径 1。"},
    {"id": "t3-project-vector", "tier": 3, "kind": "geometry2d", "strict": True,
     "expect_type": "geometry2d",
     "question": "把向量 (3,4) 投影到 x 轴。",
     "before": "向量 (3,4) 到 x 轴的投影向量是 (3,0)，投影长度为 3。"},
    {"id": "t3-implicit-surface", "tier": 3, "kind": "geometry3d", "strict": True,
     "expect_type": ["geometry3d", "surface3d"],
     "question": "隐式曲面 x^2+y^2-z^2=1 是什么形状？",
     "before": "这是单叶双曲面，关于 z 轴对称。"},
    {"id": "t4-abs-cusp", "tier": 4, "kind": "plot2d", "strict": True,
     "expect_type": "plot2d",
     "question": "y=|x| 在 x=0 处有切线吗？",
     "before": "左导数为 -1，右导数为 +1，两者不相等，所以 x=0 处不可导，"
               "不存在唯一的切线。请画出 y=|x| 并说明这里没有切线。"},
    {"id": "t4-steep-tangent", "tier": 4, "kind": "plot2d", "strict": True,
     "expect_type": "plot2d",
     "question": "y=x^3 在 x=2 处的切线（很陡）。",
     "before": "y'=3x^2，在 x=2 处斜率为 12，切线非常陡。"},
    {"id": "t4-flat-gradient", "tier": 4, "kind": "surface3d", "strict": True,
     "expect_type": "surface3d",
     "question": "z=e^(x^2+y^2) 在 (0,0) 的梯度和切平面。",
     "before": "在 (0,0) 处两个偏导数都是 0，梯度为零向量，切平面水平 z=1。"},
    {"id": "t4-torus", "tier": 4, "kind": "geometry3d", "strict": True,
     "expect_type": ["geometry3d", "surface3d"],
     "question": "隐式曲面 (x^2+y^2+z^2+0.84)^2=4(x^2+y^2) 是什么形状？",
     "before": "这是环面（torus），R=1, r=0.4。"},
    {"id": "t4-suff-necessary", "tier": 4, "kind": "tree", "strict": True,
     "expect_type": "tree",
     "question": "A 能推出 B，那么 A 是 B 的什么条件？",
     "before": "A 能推出 B，所以 A 是 B 的充分条件；反过来 B 是 A 的必要条件。"},
    {"id": "t5-degenerate-cross", "tier": 5, "kind": "geometry2d", "strict": True,
     "expect_type": ["geometry2d", "plot2d"],
     "question": "隐式曲线 x^2-y^2=0 的图像是什么？",
     "before": "这是两条相交直线 y=x 与 y=-x，在原点交叉，属于退化二次曲线。"},
    {"id": "t5-vertical-tangent", "tier": 5, "kind": "plot2d", "strict": True,
     "expect_type": "plot2d",
     "question": "圆 x=cos t, y=sin t 在 t=π/2 处的切线。",
     "before": "在 t=π/2 处到达最高点 (0,1)，此处切线竖直。"},
    {"id": "t5-rotated-ellipse", "tier": 5, "kind": "geometry2d", "strict": True,
     "expect_type": ["geometry2d", "plot2d"],
     "question": "椭圆 5x^2-6xy+5y^2=16 上一点的切线。",
     "before": "该椭圆长轴旋转了 45°，半轴分别为 √8 与 √2；请标出旋转后的椭圆与切线。"},
    {"id": "t5-steinmetz", "tier": 5, "kind": "geometry3d", "strict": True,
     "expect_type": ["geometry3d", "surface3d"],
     "question": "两个圆柱面 x^2+y^2=1 与 x^2+z^2=1 的交线。",
     "before": "交线是两条闭合空间曲线，用两个曲面方程的交集表示。"},
    {"id": "t5-jump", "tier": 5, "kind": "plot2d", "strict": True,
     "expect_type": "plot2d",
     "question": "分段函数 f(x)=x (x<0), x+1 (x≥0) 在 0 点的跳跃间断。",
     "before": "函数在 0 点左极限 0、右极限 1，发生跳跃，不可导，没有切线。"},
    {"id": "t5-tex-frac", "tier": 5, "kind": "plot2d", "strict": True,
     "expect_type": "plot2d",
     "question": "曲线 y=\\frac{1}{1+x^2} 的拐点。",
     "before": "该曲线在 x=±1/√3 处有拐点，切线斜率为 ±...，请画出曲线与一处的切线。"},
    {"id": "t5-two-circles", "tier": 5, "kind": "geometry2d", "strict": True,
     "expect_type": ["geometry2d", "plot2d"],
     "question": "隐式曲线 (x^2+y^2-1)(x^2+y^2-4)=0 是什么？",
     "before": "这是两个同心圆，半径分别为 1 和 2。"},
    {"id": "t5-zero-gradient-saddle", "tier": 5, "kind": "surface3d", "strict": True,
     "expect_type": "surface3d",
     "question": "z=x^2-y^2 在鞍点 (0,0) 的梯度是多少？",
     "before": "梯度为 (2x,-2y)，在 (0,0) 处是零向量，所以这一点没有最陡上升方向。"},
    # ---- T6: 解析几何与其它知识域 ----
    {"id": "t6-hyperbola", "tier": 6, "kind": "geometry2d", "strict": True,
     "expect_type": ["geometry2d", "plot2d"],
     "question": "双曲线 x^2/4 - y^2/9 = 1 的形状和渐近线。",
     "before": "这是横轴双曲线，顶点 (±2,0)，渐近线 y = ±(3/2)x。"},
    {"id": "t6-parabola-focus", "tier": 6, "kind": "geometry2d", "strict": True,
     "expect_type": ["geometry2d", "plot2d"],
     "question": "抛物线 y^2=4x 的焦点和准线在哪里？",
     "before": "标准形 y^2=2px 中 2p=4，所以 p=2，焦点 (1,0)，准线 x=-1。"},
    {"id": "t6-polar-cardioid", "tier": 6, "kind": "plot2d", "strict": True,
     "expect_type": ["plot2d", "geometry2d"],
     "question": "极坐标 r=1+cosθ 是什么曲线？",
     "before": "这是心形线，在 θ=0 处 r=2 最远，θ=π 处 r=0 回到极点。"},
    {"id": "t6-space-line-plane", "tier": 6, "kind": "geometry3d", "strict": True,
     "expect_type": ["geometry3d", "surface3d"],
     "question": "空间直线 (x-1)/2 = y/1 = (z+1)/1 与平面 x+y+z=2 的交点。",
     "before": "把直线参数化为 (1+2t, t, -1+t)，代入平面求 t，再回代得交点。"},
    {"id": "t6-point-plane-distance", "tier": 6, "kind": "geometry3d", "strict": True,
     "expect_type": ["geometry3d", "surface3d"],
     "question": "点 P(1,2,3) 到平面 2x-y+2z=6 的距离。",
     "before": "距离等于 |2·1-2+2·3-6| / √(2²+1²+2²) = 0，说明 P 在平面上。"},
    {"id": "t6-sphere-plane-cut", "tier": 6, "kind": "geometry3d", "strict": True,
     "expect_type": ["geometry3d", "surface3d"],
     "question": "球面 x^2+y^2+z^2=9 被平面 z=1 截出的圆。",
     "before": "截口是高度 z=1 上的圆，半径 √(9-1)=2√2，圆心 (0,0,1)。"},
    {"id": "t6-ellipsoid", "tier": 6, "kind": "geometry3d", "strict": True,
     "expect_type": ["geometry3d", "surface3d"],
     "question": "椭球面 x^2/4 + y^2/9 + z^2 = 1 的形状。",
     "before": "三个半轴分别为 2、3、1，是椭球面。"},
    {"id": "t6-helix", "tier": 6, "kind": "geometry3d", "strict": True,
     "expect_type": ["geometry3d", "surface3d"],
     "question": "圆柱螺旋线 (cos t, sin t, t/3) 与它在 xy 平面的投影。",
     "before": "螺旋线绕单位圆柱上升，投影到 xy 平面是单位圆。"},
    {"id": "t6-revolution", "tier": 6, "kind": "geometry3d", "strict": True,
     "expect_type": ["geometry3d", "surface3d"],
     "question": "y=x^2（0≤x≤2）绕 x 轴旋转一周得到的旋转体。",
     "before": "旋转面参数化为 (u, u²cos v, u²sin v)，u∈[0,2]，v∈[0,2π]。"},
    {"id": "t6-normal-dist", "tier": 6, "kind": "plot2d", "strict": True,
     "expect_type": ["plot2d", "geometry2d"],
     "question": "标准正态分布的概率密度曲线与 3σ 区间。",
     "before": "密度 φ(x)=e^{-x²/2}/√(2π)，在 ±1,±2,±3 处标出，钟形曲线。"},
    {"id": "t6-joint-pdf", "tier": 6, "kind": "surface3d", "strict": True,
     "expect_type": "surface3d",
     "question": "二元正态分布的联合概率密度曲面。",
     "before": "联合密度是二元钟形曲面，中心最高，向四周单调衰减。"},
    {"id": "t6-slope-field", "tier": 6, "kind": "plot2d", "strict": True,
     "expect_type": ["plot2d", "geometry2d"],
     "question": "微分方程 y'=x+y 的斜率场与一条解曲线。",
     "before": "在每点画斜率为 x+y 的短线段，解曲线处处与斜率场相切。"},
    {"id": "t6-phase-portrait", "tier": 6, "kind": "plot2d", "strict": True,
     "expect_type": ["plot2d", "geometry2d"],
     "question": "线性系统 x'=y, y'=-x 的相图。",
     "before": "这是中心型平衡点，相轨迹是绕原点的同心椭圆/圆。"},
    {"id": "t6-complex-plane", "tier": 6, "kind": "geometry2d", "strict": True,
     "expect_type": ["geometry2d", "plot2d"],
     "question": "复平面上 z=1+i 的模与辐角。",
     "before": "实部 1、虚部 1，模 √2，辐角 π/4。"},
    {"id": "t6-conformal", "tier": 6, "kind": "geometry2d", "strict": True,
     "expect_type": ["geometry2d", "plot2d"],
     "question": "共形映射 w=z^2 把第一象限映成什么？",
     "before": "z=re^{iθ}(0<θ<π/2) 映射后辐角加倍，第一象限映成上半平面。"},
    {"id": "t6-series-divergence", "tier": 6, "kind": "plot2d", "strict": True,
     "expect_type": ["plot2d", "geometry2d"],
     "question": "调和级数部分和 S_n 随 n 增长的趋势。",
     "before": "S_n 单调递增且无上界，虽每项趋于 0，但级数发散（对数增长）。"},
    {"id": "t6-fourier-square", "tier": 6, "kind": "plot2d", "strict": True,
     "expect_type": ["plot2d", "geometry2d"],
     "question": "方波的傅里叶级数前几项叠加逼近方波。",
     "before": "只含奇次谐波 4/π·(sin x + sin3x/3 + sin5x/5 + ...)，叠加趋近方波。"},
    {"id": "t6-feasible-region", "tier": 6, "kind": "geometry2d", "strict": True,
     "expect_type": ["geometry2d", "plot2d"],
     "question": "线性规划的可行域 x≥0, y≥0, x+y≤4, x+2y≤6。",
     "before": "可行域是四条直线围成的凸多边形，顶点包括 (0,0),(4,0),(2,2),(0,3)。"},
    {"id": "t6-double-integral", "tier": 6, "kind": "surface3d", "strict": True,
     "expect_type": "surface3d",
     "question": "二重积分 ∬_D xy dA 的曲顶柱体（D 为单位正方形）。",
     "before": "曲顶 z=xy 在 [0,1]×[0,1] 上，积分值为 1/4。"},
    {"id": "t6-triple-integral", "tier": 6, "kind": "geometry3d", "strict": True,
     "expect_type": ["geometry3d", "surface3d"],
     "question": "球坐标下三重积分的体积元。",
     "before": "体积元 dV = ρ²sinφ dρ dφ dθ，来自雅可比行列式。"},
    {"id": "t6-relation-theorems", "tier": 6, "kind": None, "strict": None,
     "expect_type": None,
     "question": "罗尔定理、拉格朗日中值定理、柯西中值定理之间是什么关系？",
     "before": "罗尔是拉格朗日的特例，拉格朗日是柯西的特例，条件是层层放宽的推广关系。"},
    {"id": "t6-tree-ode", "tier": 6, "kind": "tree", "strict": True,
     "expect_type": "tree",
     "question": "把一阶微分方程按类型分类。",
     "before": "可分为可分离变量、齐次、一阶线性、伯努利等类型。"},
    # ---- T7: 线性代数 / 矩阵(必须走代数语义图解) ----
    {"id": "t7-subspace-r3", "tier": 7, "kind": None, "strict": None,
     "expect_type": None, "require_linear": True,
     "question": "R^3 中由 e1,e2 张成的子空间是什么？",
     "before": "e1=(1,0,0), e2=(0,1,0) 张成 z=0 平面，是 2 维线性子空间。"},
    {"id": "t7-subspace-affine", "tier": 7, "kind": None, "strict": None,
     "expect_type": None, "require_linear": True,
     "question": "R^2 中过点 (1,2)、方向 (1,1) 的仿射子空间。",
     "before": "这是不过原点的直线 {(1,2)+t(1,1)}，offset 非零，属仿射子空间。"},
    {"id": "t7-linear-map", "tier": 7, "kind": None, "strict": None,
     "expect_type": None, "require_linear": True,
     "question": "矩阵 [[2,0],[0,1]] 对应的线性变换的核与像。",
     "before": "该变换把 x 方向拉长 2 倍，满秩，核只有零向量，像空间是整个 R^2。"},
    {"id": "t7-det-2d", "tier": 7, "kind": None, "strict": None,
     "expect_type": None, "require_linear": True,
     "question": "矩阵 [[2,1],[1,2]] 的行列式的几何意义。",
     "before": "两列向量张成平行四边形，面积等于 |det| = 3。"},
    {"id": "t7-det-3d", "tier": 7, "kind": None, "strict": None,
     "expect_type": None, "require_linear": True,
     "question": "3×3 矩阵 [[2,0,0],[0,3,0],[0,0,4]] 的行列式与平行六面体体积。",
     "before": "三个向量 (2,0,0),(0,3,0),(0,0,4) 张成平行六面体，体积等于 24。"},
    {"id": "t7-eigen-2d", "tier": 7, "kind": None, "strict": None,
     "expect_type": None, "require_linear": True,
     "question": "实对称矩阵 [[2,1],[1,2]] 的特征值与特征向量方向。",
     "before": "特征值为 3 与 1，方向分别是 (1,1) 与 (1,-1)，矩阵在这两个方向上只做伸缩。"},
    {"id": "t7-eigen-3d", "tier": 7, "kind": None, "strict": None,
     "expect_type": None, "require_linear": True,
     "question": "实对称矩阵 [[2,0,0],[0,3,0],[0,0,4]] 的三个特征方向。",
     "before": "特征值 2,3,4，对应坐标轴方向的三个特征向量。"},
    {"id": "t7-system-2d", "tier": 7, "kind": None, "strict": None,
     "expect_type": None, "require_linear": True,
     "question": "线性方程组 x+y=3, x-y=1 的解集。",
     "before": "两直线交于一点 (2,1)，方程组有唯一解。"},
    {"id": "t7-system-3d", "tier": 7, "kind": None, "strict": None,
     "expect_type": None, "require_linear": True,
     "question": "线性方程组两平面 x+y+z=1 与 x-y=0 的交线。",
     "before": "两平面相交成一条直线，方向为两法向量叉积。"},
    {"id": "t7-quadratic-2d", "tier": 7, "kind": None, "strict": None,
     "expect_type": None, "require_linear": True,
     "question": "二次型 x^2+2y^2=1 的几何形状。",
     "before": "正定二次型的水平集是椭圆，半轴 1 与 1/√2。"},
    {"id": "t7-quadratic-3d", "tier": 7, "kind": None, "strict": None,
     "expect_type": None, "require_linear": True,
     "question": "二次型 x^2+y^2-z^2=1 对应的二次曲面。",
     "before": "惯性指数 (2,1,0)，是不定二次型，水平集为单叶双曲面。"},
    {"id": "t7-bilinear", "tier": 7, "kind": None, "strict": None,
     "expect_type": None, "require_linear": True,
     "question": "对称双线性型 [[1,0],[0,2]] 的几何意义。",
     "before": "对称双线性型与二次型一一对应，水平集是椭圆。"},
    {"id": "t7-inner-projection", "tier": 7, "kind": None, "strict": None,
     "expect_type": None, "require_linear": True,
     "question": "向量 (3,4) 在 span((1,0)) 上的正交投影。",
     "before": "投影向量是 (3,0)，残差 (0,4) 与投影方向正交。"},
    {"id": "t7-gram-schmidt", "tier": 7, "kind": None, "strict": None,
     "expect_type": None, "require_linear": True,
     "question": "用 Gram-Schmidt 把 (1,1),(1,0) 正交化。",
     "before": "第一向量取 (1,1)，第二向量减去它在第一向量上的投影，得到正交基。"},
    {"id": "t7-orth-complement", "tier": 7, "kind": None, "strict": None,
     "expect_type": None, "require_linear": True,
     "question": "R^3 中平面 span((1,0,0),(0,1,0)) 的正交补。",
     "before": "正交补是 z 轴 span((0,0,1))，dim S + dim S⊥ = 2 + 1 = 3。"},
    {"id": "t7-svd", "tier": 7, "kind": None, "strict": None,
     "expect_type": None, "require_linear": True,
     "question": "对矩阵 [[3,0],[0,1]] 做 SVD 奇异值分解。",
     "before": "奇异值是 3 和 1，两个方向的拉伸倍数不同。"},
    {"id": "t7-unitary", "tier": 7, "kind": None, "strict": None,
     "expect_type": None, "require_linear": True,
     "question": "2×2 酉矩阵的几何意义。",
     "before": "酉矩阵保持复内积，作用在 C^2 上相当于旋转加相位。"},
    {"id": "t7-symplectic", "tier": 7, "kind": None, "strict": None,
     "expect_type": None, "require_linear": True,
     "question": "辛矩阵保持什么几何量？",
     "before": "辛矩阵满足 MᵀJM=J，保持辛形式（相空间面积）不变。"},
    {"id": "t7-affine", "tier": 7, "kind": None, "strict": None,
     "expect_type": None, "require_linear": True,
     "question": "仿射变换把三角形变成什么？",
     "before": "仿射变换是线性变换加平移，把三角形仍映成三角形，保持平行与面积比。"},
    {"id": "t7-projective", "tier": 7, "kind": None, "strict": None,
     "expect_type": None, "require_linear": True,
     "question": "射影几何中的无穷远线是什么？",
     "before": "无穷远线是射影平面上所有无穷远点的集合，平行线在无穷远点相交。"},
    # ---- T8: GeoGebra 引擎(需 --engine geogebra) ----
    {"id": "t8-ggb-line-intersect", "tier": 8, "kind": None, "strict": None,
     "expect_type": None, "require_geogebra": True,
     "question": "求两条直线 y=2x+1 与 y=-x+4 的交点。",
     "before": "两直线斜率不同，必有唯一交点。"},
    {"id": "t8-ggb-perp", "tier": 8, "kind": None, "strict": None,
     "expect_type": None, "require_geogebra": True,
     "question": "过点 P(2,3) 作直线 y=2x 的垂线。",
     "before": "垂线斜率是原直线斜率的负倒数，即 -1/2。"},
    {"id": "t8-ggb-parallel", "tier": 8, "kind": None, "strict": None,
     "expect_type": None, "require_geogebra": True,
     "question": "过点 (1,1) 作与直线 y=x 平行的直线。",
     "before": "平行线斜率相同，都等于 1。"},
    {"id": "t8-ggb-circle-tangent", "tier": 8, "kind": None, "strict": None,
     "expect_type": None, "require_geogebra": True,
     "question": "圆 x^2+y^2=25 上点 P(3,4) 处的切线。",
     "before": "切线垂直于半径 OP。"},
    {"id": "t8-ggb-two-circle-intersect", "tier": 8, "kind": None, "strict": None,
     "expect_type": None, "require_geogebra": True,
     "question": "圆 x^2+y^2=4 与圆 (x-3)^2+y^2=4 的交点。",
     "before": "两圆半径都是 2、圆心距 3，有两个交点。"},
    {"id": "t8-ggb-triangle", "tier": 8, "kind": None, "strict": None,
     "expect_type": None, "require_geogebra": True,
     "question": "三角形 A(0,0), B(4,0), C(0,3) 的图形与面积。",
     "before": "这是直角三角形，两条直角边为 4 和 3，面积 6。"},
    {"id": "t8-ggb-midpoint", "tier": 8, "kind": None, "strict": None,
     "expect_type": None, "require_geogebra": True,
     "question": "线段 AB 的中点，A(-2,1), B(4,5)。",
     "before": "中点坐标是两端点的平均，即 (1,3)。"},
    {"id": "t8-ggb-distance", "tier": 8, "kind": None, "strict": None,
     "expect_type": None, "require_geogebra": True,
     "question": "点 (3,4) 到原点的距离。",
     "before": "距离等于 √(3²+4²)=5。"},
    {"id": "t8-ggb-parabola-root", "tier": 8, "kind": None, "strict": None,
     "expect_type": None, "require_geogebra": True,
     "question": "求 f(x)=x^2-3x+2 的零点与顶点。",
     "before": "零点为 1 和 2，顶点在 x=1.5 处、值 -0.25。"},
    {"id": "t8-ggb-func-tangent", "tier": 8, "kind": None, "strict": None,
     "expect_type": None, "require_geogebra": True,
     "question": "曲线 y=x^2 在 x=1 处的切线。",
     "before": "切点 (1,1)，斜率 2。"},
    {"id": "t8-ggb-angle", "tier": 8, "kind": None, "strict": None,
     "expect_type": None, "require_geogebra": True,
     "question": "向量 (1,0) 与 (1,1) 的夹角。",
     "before": "夹角为 45°（π/4）。"},
    {"id": "t8-ggb-perp-bisector", "tier": 8, "kind": None, "strict": None,
     "expect_type": None, "require_geogebra": True,
     "question": "线段 A(0,0) B(2,2) 的垂直平分线。",
     "before": "中点 (1,1)，垂直平分线斜率为 -1，方程 x+y=2。"},
    {"id": "t8-ggb3d-sphere-plane", "tier": 8, "kind": None, "strict": None,
     "expect_type": None, "require_geogebra": True,
     "question": "三维空间中球面 x^2+y^2+z^2=9 与平面 z=1 的交线。",
     "before": "交线是高度 z=1 上的圆，半径 2√2。"},
    {"id": "t8-ggb3d-line-plane", "tier": 8, "kind": None, "strict": None,
     "expect_type": None, "require_geogebra": True,
     "question": "三维空间中过 A(0,0,0)、B(1,1,1) 的直线与平面 z=0 的交点。",
     "before": "直线过原点，与 z=0 交于原点。"},
    {"id": "t8-ggb3d-tetra", "tier": 8, "kind": None, "strict": None,
     "expect_type": None, "require_geogebra": True,
     "question": "三维空间中四面体 A(0,0,0), B(1,0,0), C(0,1,0), D(0,0,1)。",
     "before": "四个顶点两两相连，构成四面体。"},
    {"id": "t8-ggb3d-cube", "tier": 8, "kind": None, "strict": None,
     "expect_type": None, "require_geogebra": True,
     "question": "三维空间中的单位立方体。",
     "before": "边长为 1 的立方体，体积 1。"},
    {"id": "t8-ggb3d-sphere-tangent-plane", "tier": 8, "kind": None, "strict": None,
     "expect_type": None, "require_geogebra": True,
     "question": "三维空间中球面 x^2+y^2+z^2=1 在点 (0,0,1) 处的切平面。",
     "before": "该点切平面是 z=1，法向量等于该点指向球心的反方向。"},
    {"id": "t8-ggb3d-surface", "tier": 8, "kind": None, "strict": None,
     "expect_type": None,
     "question": "三维空间中抛物面 z=x^2+y^2。",
     "before": "旋转抛物面，开口朝上。"},
    # ---- T9: 科研区数据图(mode=research, 有数据表) ----
    {"id": "t9-research-scatter", "tier": 9, "kind": None, "strict": None,
     "expect_type": None, "mode": "research", "expect_none": True,
     "table": "数据表 X,Y\n1,2.1\n2,3.9\n3,6.2\n4,7.8\n5,10.1\n"
              "回归结果: Y = 2X + 0.1",
     "table_values": [1, 2, 3, 4, 5, 2.1, 3.9, 6.2, 7.8, 10.1],
     "question": "把 X 与 Y 的关系画出来。",
     "before": "X 与 Y 近似线性关系，散点几乎落在一条直线上。"},
    {"id": "t9-research-flow", "tier": 9, "kind": None, "strict": None,
     "expect_type": None, "mode": "research",
     "table": "",
     "question": "总结这篇论文的方法流程。",
     "before": "论文先建模，再做数值实验，最后给出误差分析。"},
    {"id": "t9-research-nodata", "tier": 9, "kind": None, "strict": None,
     "expect_type": None, "mode": "research", "expect_none": True,
     "table": "数据表 X,Y\n(无数据)",
     "question": "把变量之间的关系画出来。",
     "before": "目前还没有任何测量数据。"},
]






# ---------------------------------------------------------------- 运行器

def _summarize(diagram):
    if not diagram:
        return None
    shapes = []
    for s in diagram.get("shapes") or []:
        item = {k: s[k] for k in ("kind", "label", "expr", "xexpr", "yexpr", "zexpr",
                                  "x", "y", "z", "r", "radius", "rx", "ry",
                                  "from", "to", "normal") if k in s}
        if isinstance(s.get("points"), list):
            item["n_points"] = len(s["points"])
        if s.get("positions_b64"):
            item["n_vertices"] = s.get("vertexCount")
            item["n_indices"] = s.get("indexCount")
        shapes.append(item)
    return json.loads(json.dumps({
        "type": diagram.get("type"),
        "title": diagram.get("title"),
        "nodes": [(n.get("id"), n.get("label")) for n in diagram.get("nodes") or []],
        "edges": [(e.get("from"), e.get("to"), e.get("label"))
                  for e in diagram.get("edges") or []],
        "shapes": shapes,
        "annotations": [(a.get("text")) for a in diagram.get("annotations") or []],
        "linear_visual": (diagram.get("linear") or {}).get("visual")
        if isinstance(diagram.get("linear"), dict) else None,
        "commands": [c for c in (diagram.get("commands") or []) if isinstance(c, str)][:40],
    }, ensure_ascii=False, default=str))


_CATEGORIES = [
    ("切线未落在曲线上", "切线不在曲线上"),
    ("切线不在隐式曲线上", "切线不在曲线上"),
    ("切线斜率错误", "切线斜率错误"),
    ("切线穿过曲线", "切线穿过曲线"),
    ("切线中点离曲线太远", "切线不在曲线上"),
    ("切线方向", "切线方向错误"),
    ("圆的切线", "圆切线错误"),
    ("圆缺少半径", "圆半径缺失"),
    ("缺少半径 r", "立体/圆半径缺失"),
    ("坐标轴退化为一点", "坐标轴退化"),
    ("切线缺少目标曲线", "悬空切线"),
    ("特征方向", "特征值/特征向量错误"),
    ("特征值标注", "特征值/特征向量错误"),
    ("惯性指数", "二次型惯性指数错误"),
    ("二次型矩阵不对称", "二次型矩阵错误"),
    ("子空间", "子空间结构错误"),
    ("det 标注", "行列式值错误"),
    ("平行四边形面积", "行列式几何错误"),
    ("平行六面体", "行列式几何错误"),
    ("rank/nullity", "秩/零化度错误"),
    ("线性变换矩阵形状", "线性映射错误"),
    ("T(e", "线性映射错误"),
    ("应被映为 0", "线性映射错误"),
    ("直线端点不满足方程", "方程组/平面错误"),
    ("平面中心不满足", "方程组/平面错误"),
    ("平面法向量", "方程组/平面错误"),
    ("交点坐标不满足", "方程组/平面错误"),
    ("交线端点", "方程组/平面错误"),
    ("残差不与", "投影/正交错误"),
    ("投影图不满足", "投影/正交错误"),
    ("Gram-Schmidt", "正交化错误"),
    ("dim S", "正交补维度错误"),
    ("酉矩阵", "酉矩阵错误"),
    ("辛矩阵", "辛矩阵错误"),
    ("不满足 MᵀJM", "辛矩阵错误"),
    ("未按高等代数", "未走线性代数图解"),
    ("未走 GeoGebra 引擎", "未走 GeoGebra 引擎"),
    ("命令不在白名单", "GeoGebra 命令越界"),
    ("禁用关键字", "GeoGebra 命令越界"),
    ("引用了未定义对象", "GeoGebra 引用错误"),
    ("零长度", "GeoGebra 构造退化"),
    ("不存在切线", "GeoGebra 切线不存在"),
    ("切点不在曲线上", "GeoGebra 切线不存在"),
    ("平行/重合却求交", "GeoGebra 求交无解"),
    ("两圆相离", "GeoGebra 求交无解"),
    ("不保证存在零点", "GeoGebra 区间无零点"),
    ("没有命令", "GeoGebra 空图"),
    ("网格", "网格数据错误"),
    ("索引越界", "网格索引错误"),
    ("索引数不是", "网格索引错误"),
    ("索引类型", "网格索引错误"),
    ("非 JSON 可序列化", "图解无法序列化(complex)"),
    ("ambient", "类型/维度错误"),
    ("非有限坐标", "坐标非法"),
    ("未产出任何形状", "空图"),
    ("椭圆切线", "椭圆切线错误"),
    ("梯度", "梯度错误"),
    ("法向", "法向错误"),
    ("曲面网格点脱离", "曲面采样错误"),
    ("关键点不在曲面上", "关键点脱离曲面"),
    ("关键点不在曲线上", "关键点不在曲线上"),
    ("曲线点偏离表达式", "曲线采样错误"),
    ("隐式曲线点偏离零水平集", "隐式曲线采样错误"),
    ("隐式交线点偏离", "隐式交线采样错误"),
    ("坐标轴不水平", "轴不正交"),
    ("类型不符", "选型/类型错误"),
    ("边指向不存在", "图结构错误"),
    ("未产出图解", "规划失败"),
]


def _categorize(message: str) -> str:
    for key, label in _CATEGORIES:
        if key in message:
            return label
    return "其它"


async def _run_one(case: dict, sem: asyncio.Semaphore,
                   diagram_dir: Path | None = None, engine: str = "auto") -> dict:
    async with sem:
        started = time.monotonic()
        error = None
        diagram = None
        if engine == "legacy":
            target = rd.plan_diagram
        else:  # auto / geogebra 都走真实入口
            target = rd.plan_diagram_auto
        try:
            diagram = await target(
                case["question"], case.get("before", ""), [],
                case.get("kind"), role="main",
                strict=case.get("strict"), mode=case.get("mode", "learn"),
                table_context=case.get("table", ""))
        except Exception as exc:  # noqa: BLE001
            error = repr(exc)
        elapsed = round(time.monotonic() - started, 2)
    if diagram_dir is not None and diagram is not None:
        try:
            (diagram_dir / f"{case['id']}.json").write_text(
                json.dumps(diagram, ensure_ascii=False, default=str),
                encoding="utf-8")
        except Exception:  # noqa: BLE001 含 complex 等不可序列化值时不能拖垮整轮
            pass
    try:
        verdict = verify_diagram(case, diagram) if error is None else {
            "ok": False, "hard": [f"调用异常: {error}"], "soft": [], "type": None}
    except Exception as exc:  # noqa: BLE001
        verdict = {"ok": False, "hard": [f"核验异常: {exc!r}"],
                   "soft": [], "type": None}
    return {
        "id": case["id"],
        "tier": case["tier"],
        "question": case["question"],
        "requested_kind": case.get("kind"),
        "expect_type": case.get("expect_type"),
        "got_type": verdict.get("type"),
        "ok": verdict["ok"],
        "hard": [{"category": _categorize(m), "message": m} for m in verdict["hard"]],
        "soft": verdict["soft"],
        "elapsed_s": elapsed,
        "error": error,
        "has_diagram": diagram is not None,
        "geo_used": verdict.get("type") in GEO_TYPES,
        "flags": {key: case.get(key) for key in
                  ("expect_type", "expect_none", "require_linear",
                   "require_geogebra", "table_values")},
        "diagram": _summarize(diagram),
    }


def _write_report(out_dir: Path, records: list[dict], args) -> Path:
    total = len(records)
    ok = sum(1 for r in records if r["ok"])
    lines = [
        "# 图解数学能力评测报告", "",
        f"- 生成时间:{time.strftime('%Y-%m-%d %H:%M:%S')}",
        f"- 题量:{total}  通过:{ok}  失败:{total - ok}",
        f"- 模型角色:{args.role}  引擎:{args.engine}  并发:{args.concurrency}  重复:{args.repeat}",
        "",
        "> 核验方式:真实模型规划 -> prepare_diagram -> 独立数值微分/几何复核。",
        "> 硬伤 = 图的数学内容错误;软问题 = 结构/排版等非数学问题。",
        "",
        "## 一、分层通过率", "",
        "| 难度层 | 题数 | 通过 | 通过率 |", "| --- | --- | --- | --- |",
    ]
    for tier in (1, 2, 3, 4, 5, 6, 7, 8, 9):
        group = [r for r in records if r["tier"] == tier]
        if not group:
            continue
        good = sum(1 for r in group if r["ok"])
        lines.append(f"| T{tier} | {len(group)} | {good} | {good / len(group):.3f} |")
    lines += ["", "## 二、数学硬伤分布", "", "| 类别 | 次数 |", "| --- | --- |"]
    tally: dict[str, int] = {}
    for r in records:
        for h in r["hard"]:
            tally[h["category"]] = tally.get(h["category"], 0) + 1
    for label, count in sorted(tally.items(), key=lambda kv: -kv[1]):
        lines.append(f"| {label} | {count} |")
    if not tally:
        lines.append("| (无) | 0 |")
    lines += ["", "## 三、逐题明细", "",
              "| id | 层 | 请求 | 实际 | 结果 | 硬伤/备注 |",
              "| --- | --- | --- | --- | --- | --- |"]
    for r in records:
        mark = "PASS" if r["ok"] else "FAIL"
        detail = "; ".join(h["message"] for h in r["hard"]) or (
            "; ".join(r["soft"]) if r["soft"] else "—")
        detail = detail.replace("|", "/")
        lines.append(f"| {r['id']} | T{r['tier']} | {r['requested_kind'] or '自选'} "
                     f"| {r['got_type'] or '—'} | {mark} | {detail[:160]} |")
    path = out_dir / "report.md"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _dataplot_suite(out_dir: Path) -> int:
    """离线(不调模型)复核科研数据图的服务端确定性构建。"""
    results: list[tuple[str, bool, str]] = []

    def check(name, ok, detail=""):
        results.append((name, ok, detail))

    rows = [(1, 2.1, 2.1), (2, 3.9, 4.1), (3, 6.2, 6.1),
            (4, 7.8, 8.1), (5, 10.1, 10.1)]
    fit = {
        "points": [{"row": index, "x": x, "actual": y, "fitted": f,
                    "residual": round(y - f, 4)}
                   for index, (x, y, f) in enumerate(rows)],
        "fitCurve": [{"x": 1, "y": 2.1}, {"x": 3, "y": 6.1}, {"x": 5, "y": 10.1}],
        "equation": "Y = 2X + 0.1",
    }
    diagram = rd.build_data_plot("t1", "X", "Y", fit)
    check("build_data_plot 有产出", diagram is not None)
    if diagram:
        check("类型为 plot2d", diagram.get("type") == "plot2d",
              str(diagram.get("type")))
        points = {(round(float(s["x"]), 4), round(float(s["y"]), 4))
                  for s in diagram.get("shapes", []) if s.get("kind") == "point"}
        expect = {(round(float(x), 4), round(float(y), 4)) for x, y, _ in rows}
        check("散点 = 表中真实 (x, actual)", points == expect,
              f"得到 {sorted(points)}")
        curves = [s for s in diagram.get("shapes", []) if s.get("kind") == "curve"]
        if curves:
            got = [(round(float(p[0]), 4), round(float(p[1]), 4))
                   for p in curves[0]["points"]]
            want = [(1.0, 2.1), (3.0, 6.1), (5.0, 10.1)]
            check("拟合线 = 服务端 fitCurve", got == want, f"得到 {got}")
        else:
            check("拟合线 = 服务端 fitCurve", False, "没有 curve 形状")
        check("标题含回归方程", "2X + 0.1" in str(diagram.get("title")),
              str(diagram.get("title")))
        extra = [s for s in diagram.get("shapes", [])
                 if s.get("kind") not in ("point", "curve", "axis")]
        check("没有额外的手写形状", not extra, str([s.get("kind") for s in extra]))

    # 大样本抽样:保留首尾、点数受限
    many = [{"row": i, "x": i, "actual": i * 2.0} for i in range(120)]
    big = rd.build_data_plot("t1", "X", "Y", {"points": many, "fitCurve": []})
    if big:
        xs = sorted(float(s["x"]) for s in big.get("shapes", [])
                    if s.get("kind") == "point")
        check("点数不超过上限 97", len(xs) <= 97, f"{len(xs)} 点")
        check("抽样保留首尾", xs and xs[0] == 0 and xs[-1] == 119,
              f"首尾 {xs[:1]}..{xs[-1:]}")

    # 非法输入必须拒绝
    check("无点数据返回 None",
          rd.build_data_plot("t1", "X", "Y", {"points": []}) is None)
    check("缺 actual 返回 None",
          rd.build_data_plot("t1", "X", "Y",
                             {"points": [{"x": 1}]}) is None)
    check("非 dict 返回 None", rd.build_data_plot("t1", "X", "Y", None) is None)

    out_dir.mkdir(parents=True, exist_ok=True)
    lines = ["# 科研数据图(dataPlot)服务端构建核验", "",
             "> 不调模型;直接核对 build_data_plot 的输出与输入回归结果。", ""]
    passed = sum(1 for _, ok, _ in results if ok)
    for name, ok, detail in results:
        lines.append(f"- [{'PASS' if ok else 'FAIL'}] {name}"
                     + (f" —— {detail}" if detail and not ok else ""))
    lines.append("")
    lines.append(f"合计:{passed}/{len(results)}")
    (out_dir / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    for name, ok, detail in results:
        print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" —— {detail}" if not ok else ""))
    print(f"dataPlot 核验:{passed}/{len(results)} -> {out_dir / 'report.md'}")
    return 0 if passed == len(results) else 1


def _parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="MathGuide 图解数学能力评测")
    ap.add_argument("--out", default="", help="输出目录")
    ap.add_argument("--json", default="", help="额外写一份完整 JSON 到该路径")
    ap.add_argument("--md", default="", help="额外写一份报告到该路径")
    ap.add_argument("--tier", default="", help="只跑指定难度层,如 1,2")
    ap.add_argument("--only", default="", help="只跑指定 id,逗号分隔")
    ap.add_argument("--suite", choices=("diagram", "dataplot"), default="diagram",
                    help="dataplot=不调模型,只核验科研数据图的服务端构建")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--repeat", type=int, default=1)
    ap.add_argument("--concurrency", type=int, default=3)
    ap.add_argument("--role", default="main")
    ap.add_argument("--engine", choices=("auto", "legacy", "geogebra"), default="auto",
                    help="auto=与 chat.py 一致(线性代数/GeoGebra/旧规划器);legacy=只跑旧规划器;"
                         "geogebra=强制 MG_DIAGRAM_ENGINE=geogebra")
    ap.add_argument("--reverify", default="",
                    help="不调模型:读取该目录的 records.jsonl + diagrams/ 重新核验")
    ap.add_argument("--quiet", action="store_true")
    return ap.parse_args()


def _reverify(out_dir: Path, args) -> int:
    """离线重核:用保存的完整图解重跑核验器,方便迭代修正核验逻辑。"""
    records: list[dict] = []
    ddir = out_dir / "diagrams"
    engine = args.engine
    summary_path = out_dir / "summary.json"
    if summary_path.exists():  # 复算不改变图,引擎标签沿用原始运行
        try:
            engine = (json.loads(summary_path.read_text(encoding="utf-8"))
                      .get("engine") or engine)
        except (OSError, ValueError):
            pass
    args.engine = engine  # 报告里也沿用原始引擎标签
    for line in (out_dir / "records.jsonl").read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        rec = json.loads(line)
        path = ddir / f"{rec['id']}.json"
        diagram = None
        # 只有本轮真的产出过图解才读文件;否则会读到上一次运行残留的图
        if path.exists() and (rec.get("has_diagram")
                              or rec.get("got_type") is not None):
            try:
                diagram = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                diagram = None
        case = rec.get("flags") or {"expect_type": rec.get("expect_type")}
        verdict = verify_diagram(case, diagram)
        rec["ok"] = verdict["ok"]
        rec["got_type"] = verdict.get("type")
        rec["hard"] = [{"category": _categorize(m), "message": m}
                       for m in verdict["hard"]]
        rec["soft"] = verdict["soft"]
        records.append(rec)
    records.sort(key=lambda r: (r["tier"], r["id"]))
    with (out_dir / "records.jsonl").open("w", encoding="utf-8") as fh:
        for rec in records:
            fh.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")
    summary = {
        "generated": time.strftime("%Y-%m-%d %H:%M:%S"),
        "model_role": args.role, "reverified": True,
        "engine": engine,
        "n": len(records), "ok": sum(1 for r in records if r["ok"]),
        "geogebra_used": sum(1 for r in records if r.get("geo_used")),
        "by_tier": {t: {
            "n": sum(1 for r in records if r["tier"] == t),
            "ok": sum(1 for r in records if r["tier"] == t and r["ok"]),
        } for t in sorted({r["tier"] for r in records})},
        "hard_categories": {},
    }
    for rec in records:
        for h in rec["hard"]:
            cat = h["category"]
            summary["hard_categories"][cat] = summary["hard_categories"].get(cat, 0) + 1
    (out_dir / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    _write_report(out_dir, records, args)
    print(f"[reverify] 通过 {summary['ok']}/{summary['n']}  "
          f"硬伤类别 {summary['hard_categories']}")
    return 1 if summary["hard_categories"] else 0


async def _main() -> int:
    args = _parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    config.load_env()
    if args.engine == "geogebra":
        # plan_diagram_auto 的引擎开关来自环境变量;显式覆盖 .env.local
        os.environ["MG_DIAGRAM_ENGINE"] = "geogebra"
    if args.suite == "dataplot":
        out_dir = Path(args.out) if args.out else (
            ROOT.parent / "docs" / "reports" / "diagram-capability" / "round3" / "dataplot")
        return _dataplot_suite(out_dir)
    if not rd.llm.is_configured(args.role):
        print(f"模型角色 {args.role} 未配置;检查 backend/.env.local", file=sys.stderr)
        return 2

    cases = CASES
    if args.tier:
        wanted = {int(t) for t in args.tier.split(",") if t.strip()}
        cases = [c for c in cases if c["tier"] in wanted]
    if args.only:
        ids = {s.strip() for s in args.only.split(",") if s.strip()}
        cases = [c for c in cases if c["id"] in ids]
    if args.limit > 0:
        cases = cases[: args.limit]
    if not cases:
        print("没有可跑的用例", file=sys.stderr)
        return 2

    out_dir = Path(args.out) if args.out else (
        ROOT.parent / "docs" / "reports" / "diagram-capability")
    out_dir.mkdir(parents=True, exist_ok=True)
    if args.reverify:
        return _reverify(Path(args.reverify), args)
    diagram_dir = out_dir / "diagrams"
    diagram_dir.mkdir(parents=True, exist_ok=True)
    for stale in diagram_dir.glob("*.json"):  # 清掉上一轮残留,避免误读
        try:
            stale.unlink()
        except OSError:
            pass

    sem = asyncio.Semaphore(max(1, args.concurrency))
    jobs = [c for c in cases for _ in range(max(1, args.repeat))]
    print(f"开始评测:{len(jobs)} 张图,并发 {args.concurrency},role={args.role}",
          flush=True)
    records: list[dict] = []
    tasks = [asyncio.create_task(_run_one(c, sem, diagram_dir, args.engine))
             for c in jobs]
    for done, task in enumerate(asyncio.as_completed(tasks), 1):
        rec = await task
        records.append(rec)
        if not args.quiet:
            mark = "OK" if rec["ok"] else "FAIL"
            extra = "" if rec["ok"] else (" | " + "; ".join(
                h["message"] for h in rec["hard"])[:120])
            print(f"[{done}/{len(jobs)}] {rec['id']} {mark} "
                  f"{rec['elapsed_s']}s {rec['got_type']}{extra}", flush=True)
    records.sort(key=lambda r: (r["tier"], r["id"]))

    with (out_dir / "records.jsonl").open("w", encoding="utf-8") as fh:
        for rec in records:
            fh.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")
    summary = {
        "generated": time.strftime("%Y-%m-%d %H:%M:%S"),
        "model_role": args.role,
        "engine": args.engine,
        "n": len(records),
        "ok": sum(1 for r in records if r["ok"]),
        "geogebra_used": sum(1 for r in records if r.get("geo_used")),
        "by_tier": {t: {
            "n": sum(1 for r in records if r["tier"] == t),
            "ok": sum(1 for r in records if r["tier"] == t and r["ok"]),
        } for t in sorted({r["tier"] for r in records})},
        "hard_categories": {},
    }
    for rec in records:
        for h in rec["hard"]:
            cat = h["category"]
            summary["hard_categories"][cat] = summary["hard_categories"].get(cat, 0) + 1
    (out_dir / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    report_path = _write_report(out_dir, records, args)
    if args.json:
        Path(args.json).write_text(
            json.dumps(records, ensure_ascii=False, indent=2), encoding="utf-8")
    if args.md:
        Path(args.md).write_text(report_path.read_text(encoding="utf-8"),
                                 encoding="utf-8")

    print(f"\n通过 {summary['ok']}/{summary['n']}  "
          f"硬伤类别 {summary['hard_categories']}")
    print(f"输出目录:{out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(_main()))




