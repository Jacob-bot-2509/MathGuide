"""浏览器侧图解核验:GeoGebra 离屏 Applet 的真实构造 + 3D WebGL 像素。

这是评测工具,不进产品链路。需要:
  - frontend dev server(vite)已在 --port 上运行;
  - agent-browser(CDP 驱动 Chrome)可用;
  - WebGL 截图的交叉核对用 Pillow。

用法(在 backend 下):
  ..\\.venv\\Scripts\\python.exe tools\\browser_diagram_checks.py --check ggb
  ..\\.venv\\Scripts\\python.exe tools\\browser_diagram_checks.py --check webgl
  ..\\.venv\\Scripts\\python.exe tools\\browser_diagram_checks.py --check all
"""
from __future__ import annotations

import argparse
import base64
import json
import math
import os
import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT.parent
DEFAULT_OUT = REPO / "docs" / "reports" / "diagram-capability" / "round4"
ARTIFACTS = REPO / "docs" / "reports" / "diagram-capability"

# ---------------------------------------------------------------- GeoGebra 用例
# 每一组都走真实链路:deployggb.js → 离屏 Applet → evalCommand → getXML → DiagramSpec。
GGB_CASES: list[dict] = [
    {"id": "perp-real", "commands": ["A=(1,1)", "B=(-2,-2)", "l:y=2x",
                                     "p=PerpendicularLine(A,l)"],
     "expect_kinds": ["line"]},
    {"id": "perp-alias", "commands": ["A=(1,1)", "B=(-2,-2)", "l:y=2x",
                                      "p=Perpendicular(A,l)"],
     "same_shapes_as": "perp-real"},
    {"id": "par-real", "commands": ["A=(1,1)", "B=(-2,-2)", "l:y=2x",
                                    "q=ParallelLine(A,l)"],
     "expect_kinds": ["line"]},
    {"id": "par-alias", "commands": ["A=(1,1)", "B=(-2,-2)", "l:y=2x",
                                     "q=Parallel(A,l)"],
     "same_shapes_as": "par-alt-line"},
    # 白名单大小写不敏感:GeoGebra 命令名也大小写不敏感吗?
    {"id": "midpoint-ref", "commands": ["A=(-2,1)", "B=(4,5)", "M=Midpoint(A,B)"],
     "expect_kinds": ["point"]},
    # 小写命令现在由**前端**归一化成 Midpoint(此前会被丢弃)——期望与官方写法一致。
    {"id": "midpoint-lower", "commands": ["A=(-2,1)", "B=(4,5)", "M=midpoint(A,B)"],
     "same_shapes_as": "midpoint-ref"},
    {"id": "intersect-ref", "commands": ["l1:y=2x+1", "l2:y=-x+4",
                                         "P=Intersect(l1,l2)"],
     "expect_kinds": ["point", "line"]},
    # 小写命令现在由**前端**归一化成 Intersect(此前会被丢弃)——期望与官方写法一致。
    {"id": "intersect-lower", "commands": ["l1:y=2x+1", "l2:y=-x+4",
                                           "P=intersect(l1,l2)"],
     "same_shapes_as": "intersect-ref"},
    {"id": "tangent-circle", "commands": ["O=(0,0)", "c:Circle(O,5)", "P=(3,4)",
                                          "t=Tangent(P,c)"],
     "expect_kinds": ["segment", "line"]},
    {"id": "two-circles", "commands": ["c1:Circle((0,0),2)", "c2:Circle((3,0),2)",
                                       "i=Intersect(c1,c2)"],
     "expect_kinds": ["point"]},
    {"id": "midpoint-distance", "commands": ["A=(-2,1)", "B=(4,5)", "M=Midpoint(A,B)",
                                             "d=Distance(A,B)"],
     "expect_kinds": ["point"]},
    {"id": "polygon-triangle", "commands": ["A=(0,0)", "B=(4,0)", "C=(0,3)",
                                            "t=Polygon(A,B,C)"],
     "expect_kinds": ["polygon", "segment"]},
    {"id": "root-parabola", "commands": ["f(x)=x^2-3x+2", "r1=Root(f,0,1.5)",
                                         "r2=Root(f,1.5,3)"]},
    {"id": "cube3d", "commands": ["A=(0,0,0)", "B=(1,0,0)", "c=Cube(A,B)"],
     "mode": "3d"},
    {"id": "sphere3d", "commands": ["O=(0,0,0)", "s=Sphere(O,3)"], "mode": "3d"},
    {"id": "sphere-plane3d", "commands": ["O=(0,0,0)", "s=Sphere(O,3)", "p:z=1",
                                          "i=Intersect(s,p)"], "mode": "3d"},
    # G1:后端现在会拒绝上一条;这里让 Applet 直接构造,看自引用到底能不能成立。
    {"id": "g1-selfref", "commands": ["A=(0,0)", "B=(2,2)", "l=Line(A,B)",
                                      "P=(0,3)",
                                      "M=Intersect(l,PerpendicularLine(M,l))"]},
    {"id": "g1-fixed", "commands": ["A=(0,0)", "B=(2,2)", "l=Line(A,B)", "P=(0,3)",
                                    "M=Intersect(l,PerpendicularLine(P,l))"],
     "more_shapes_than": "g1-selfref", "expect_kinds": ["point"]},
    {"id": "nested-unknown", "commands": ["A=(0,0)", "B=(1,1)", "l=Line(A,B)",
                                          "i=Intersect(UnknownCmd(A),l)"]},
    # PerpendicularBisector 是新加进白名单的真实命令名,顺便验证名字对不对。
    {"id": "nested-valid", "normalize": True,
     "commands": ["A=(0,0)", "B=(1,1)", "l=Line(A,B)",
                  "i=Intersect(PerpendicularBisector(A,B),l)"],
     # 后端已把嵌套命令展开成命名中间对象,形状数应与"先命名再引用"一致。
     "same_shapes_as": "nest-named-bisector"},
    # 嵌套构造到底行不行:把中间对象先命名,再求交。
    {"id": "nest-named-bisector", "commands": ["A=(0,0)", "B=(1,1)", "l=Line(A,B)",
                                               "b=PerpendicularBisector(A,B)",
                                               "i=Intersect(b,l)"],
     "more_shapes_than": "nested-unknown", "expect_kinds": ["point"]},
    # ParallelLine/PerpendicularLine 的参数顺序:(Point, Line) 还是 (Line, Point)?
    {"id": "par-reversed", "commands": ["A=(1,1)", "l:y=2x", "q=ParallelLine(l,A)"]},
    {"id": "perp-reversed", "commands": ["A=(1,1)", "l:y=2x",
                                         "p=PerpendicularLine(l,A)"]},
    # 决定性实验:上面 par-real/par-alias 的差异很可能不是命令名,而是"坐标范围退化"。
    # 加一个远处的点让视口非退化,再看直线会不会出现。
    {"id": "int-eq-two-points", "commands": ["l1:y=2x+1", "l2:y=-x+4",
                                             "P=Intersect(l1,l2)", "Q=(-4,-7)"],
     "more_shapes_than": "intersect-ref", "expect_kinds": ["line"]},
    {"id": "par-with-two-points", "commands": ["A=(1,1)", "B=(-2,-2)", "l:y=2x",
                                               "q=ParallelLine(A,l)"],
     "expect_kinds": ["line"]},
    {"id": "perp-with-two-points", "commands": ["A=(1,1)", "B=(-2,-2)", "l:y=2x",
                                                "p=PerpendicularLine(A,l)"],
     "expect_kinds": ["line"]},
    # 备选:GeoGebra 的"过点作平行线"也可能是 Line(Point, Line)。
    {"id": "par-alt-line", "commands": ["A=(1,1)", "B=(-2,-2)", "l:y=2x",
                                        "q=Line(A,l)"]},
    # 端到端验证后端的命令名规范化:同一组"简写/小写"命令,过一次后端再喂给 Applet,
    # 结果应与真实命令名的用例完全一致。
    {"id": "perp-alias-normalized", "normalize": True,
     "commands": ["A=(1,1)", "B=(-2,-2)", "l:y=2x", "p=Perpendicular(A,l)"],
     "same_shapes_as": "perp-real"},
    {"id": "par-alias-normalized", "normalize": True,
     "commands": ["A=(1,1)", "B=(-2,-2)", "l:y=2x", "q=Parallel(A,l)"],
     "same_shapes_as": "par-alt-line"},
    {"id": "midpoint-lower-normalized", "normalize": True,
     "commands": ["A=(-2,1)", "B=(4,5)", "M=midpoint(A,B)"],
     "same_shapes_as": "midpoint-ref"},
    {"id": "intersect-lower-normalized", "normalize": True,
     "commands": ["l1:y=2x+1", "l2:y=-x+4", "P=intersect(l1,l2)"],
     "same_shapes_as": "intersect-ref"},
    # 标签 i 在 GeoGebra 里是虚数单位常量:用它当点名会不会导致对象丢失?
    {"id": "bisector-int-x", "commands": ["A=(0,0)", "B=(1,1)", "l=Line(A,B)",
                                          "b=PerpendicularBisector(A,B)",
                                          "X=Intersect(b,l)"],
     "more_shapes_than": "nested-unknown", "expect_kinds": ["point"]},
    {"id": "bisector-int-i", "commands": ["A=(0,0)", "B=(1,1)", "l=Line(A,B)",
                                          "b=PerpendicularBisector(A,B)",
                                          "i=Intersect(b,l)"],
     "same_shapes_as": "bisector-int-x", "expect_kinds": ["point"]},
    # 换参数顺序 / 换成方程直线,定位"垂直平分线求交丢点"到底取决于什么
    {"id": "bisector-int-swap", "commands": ["A=(0,0)", "B=(1,1)", "l=Line(A,B)",
                                             "b=PerpendicularBisector(A,B)",
                                             "X=Intersect(l,b)"],
     "same_shapes_as": "bisector-int-x", "expect_kinds": ["point"]},
    # ---- 前端白名单拦阻 + 命令名存在性审计(都走真实前端内核) ----
    # 前端 whitelist 必须拦住禁用词与未知嵌套命令:结果应与"只有定义"的基线一致。
    {"id": "wl-baseline", "commands": ["A=(0,0)", "B=(1,1)"]},
    {"id": "wl-execute", "commands": ["A=(0,0)", "B=(1,1)",
                                      "i=Intersect(Execute(\"x\"),B)"],
     "same_shapes_as": "wl-baseline"},
    {"id": "wl-baseline-line", "commands": ["A=(0,0)", "B=(1,1)", "l=Line(A,B)"]},
    {"id": "wl-nested-unknown", "commands": ["A=(0,0)", "B=(1,1)", "l=Line(A,B)",
                                             "i=Intersect(Bogus(A),l)"],
     "same_shapes_as": "wl-baseline-line"},
    {"id": "wl-script", "commands": ["A=(0,0)", "B=(1,1)", "s=Script(A)"],
     "same_shapes_as": "wl-baseline"},
    # 命令名存在性:每个探针都应比"只有点"多出几何;名字若不存在会少形状 → FAIL。
    {"id": "probe-ray", "commands": ["A=(0,0)", "B=(1,1)", "r=Ray(A,B)"],
     "expect_kinds": ["segment", "line"]},
    # GeoGebra 签名:PerpendicularVector/ParallelVector 只吃一条直线(不是点+线)。
    # PerpendicularVector 现在能出自由向量(本轮补上);ParallelVector 是**假命令名**
    # —— 实测 Applet 对它什么都不造,已从前后端白名单移除。
    {"id": "probe-perpvector", "commands": ["A=(1,1)", "B=(-2,-2)", "l:y=2x",
                                            "v=PerpendicularVector(l)"],
     "expect_kinds": ["vector"]},
    {"id": "probe-parvector", "commands": ["A=(1,1)", "B=(-2,-2)", "l:y=2x",
                                           "v=ParallelVector(l)"],
     "expect_kinds": ["line"]},
    {"id": "probe-extremum", "commands": ["f(x)=x^2-3x+2", "e=Extremum(f,0,3)"],
     "expect_kinds": ["point"]},
    {"id": "probe-derivative", "commands": ["f(x)=x^2", "d=Derivative(f)"],
     "expect_kinds": ["curve", "point"]},
    # Normal 的合法形式是 (点, 直线):(点, 函数) 不成立。
    {"id": "probe-normal-line", "commands": ["A=(1,1)", "l:y=2x",
                                             "n=Normal(A,l)"],
     "expect_kinds": ["line", "segment"]},
    # 已知限制(既不是名字错、也不是白名单漏):见 report 的“能力缺口”一节。
    # 1) 圆锥曲线里的椭圆(本轮已支持):核对中心与半轴,不只数形状。
    #    GeoGebra 的 Ellipse(A(0,0), B(2,0), C(0,1)):中心 (1,0)、a=(1+√5)/2、b=√(a²-1)。
    {"id": "probe-ellipse", "commands": ["A=(0,0)", "B=(2,0)", "C=(0,1)",
                                         "e=Ellipse(A,B,C)"],
     "expect_kinds": ["ellipse"],
     "expect_ellipse": {"x": 1.0, "y": 0.0, "rx": 1.618034, "ry": 1.2720196,
                        "tol": 0.02}},
    # 2) 3D 曲面类:Cylinder/Cone 现在从 <command> 的"两点+半径"还原成实体(本轮补上)。
    {"id": "probe-cylinder", "mode": "3d",
     "commands": ["A=(0,0,0)", "B=(0,0,2)", "c=Cylinder(A,B,1)"],
     "expect_kinds": ["cylinder"],
     "expect_solid": {"kind": "cylinder", "x": 0, "y": 0, "z": 1, "r": 1,
                      "height": 2, "axis": [0, 0, 1], "tol": 0.01}},
    {"id": "probe-cylinder-rot", "mode": "3d",
     "commands": ["A=(0,0,0)", "B=(1,1,1)", "c=Cylinder(A,B,0.5)"],
     "expect_kinds": ["cylinder"],
     "expect_solid": {"kind": "cylinder", "r": 0.5, "height": 1.7320508,
                      "axis": [0.5773503, 0.5773503, 0.5773503], "tol": 0.01}},
    {"id": "probe-cone", "mode": "3d",
     "commands": ["A=(0,0,0)", "B=(0,0,2)", "c=Cone(A,B,1)"],
     "expect_kinds": ["cone"],
     "expect_solid": {"kind": "cone", "x": 0, "y": 0, "z": 1, "r": 1,
                      "height": 2, "axis": [0, 0, -1], "tol": 0.01}},
    {"id": "probe-octahedron", "mode": "3d",
     "commands": ["A=(0,0,0)", "B=(1,0,0)", "o=Octahedron(A,B)"],
     "expect_kinds": ["polygon", "segment"]},
    {"id": "probe-icosahedron", "mode": "3d",
     "commands": ["A=(0,0,0)", "B=(1,0,0)", "o=Icosahedron(A,B)"],
     "expect_kinds": ["polygon", "segment"]},
    {"id": "probe-dodecahedron", "mode": "3d",
     "commands": ["A=(0,0,0)", "B=(1,0,0)", "o=Dodecahedron(A,B)"],
     "expect_kinds": ["polygon", "segment"]},
    {"id": "probe-prism", "mode": "3d",
     "commands": ["A=(0,0,0)", "B=(1,0,0)", "C=(0,1,0)", "p=Polygon(A,B,C)",
                  "q=(0,0,2)", "pr=Prism(p,q)"],
     "expect_kinds": ["polygon", "segment"]},
    {"id": "probe-pyramid", "mode": "3d",
     "commands": ["A=(0,0,0)", "B=(1,0,0)", "C=(0,1,0)", "p=Polygon(A,B,C)",
                  "q=(0,0,2)", "py=Pyramid(p,q)"],
     "expect_kinds": ["polygon", "segment"]},
    # ---- 诊断用例:只看 Applet 的真实 XML(不判形状),用来定位转换器缺口 ----
    {"id": "dump-perpvector", "dump_xml": True,
     "commands": ["A=(1,1)", "B=(-2,-2)", "l:y=2x", "v=PerpendicularVector(l)"]},
    {"id": "dump-parvector", "dump_xml": True,
     "commands": ["A=(1,1)", "B=(-2,-2)", "l:y=2x", "v=ParallelVector(l)"]},
    {"id": "dump-cylinder", "mode": "3d", "dump_xml": True,
     "commands": ["A=(0,0,0)", "B=(0,0,2)", "c=Cylinder(A,B,1)"]},
    {"id": "dump-cylinder-rot", "mode": "3d", "dump_xml": True,
     "commands": ["A=(0,0,0)", "B=(1,1,1)", "c=Cylinder(A,B,0.5)"]},
    {"id": "dump-cone", "mode": "3d", "dump_xml": True,
     "commands": ["A=(0,0,0)", "B=(0,0,2)", "c=Cone(A,B,1)"]},
    # 用 GeoGebra 自己回答"Cone(A,B,r) 里谁是顶点":顶点在曲面上,底面圆心在内部。
    {"id": "dump-cone-apex-a", "mode": "3d", "dump_xml": True,
     "commands": ["A=(0,0,0)", "B=(0,0,3)", "c=Cone(A,B,2)", "chk=IsOnPath(A,c)"]},
    # 判决:Cone(A(0,0,0), B(0,0,3), 2) 的顶点是 A 还是 B?
    # 用平面在两端附近切开,读交线矩阵 A2=-r²:靠近顶点的那一侧半径趋近 0。
    {"id": "dump-cone-apex2", "mode": "3d", "dump_xml": True,
     "commands": ["A=(0,0,0)", "B=(0,0,3)", "c=Cone(A,B,2)",
                  "p01:z=0.1", "p29:z=2.9",
                  "i1=Intersect(c,p01)", "i2=Intersect(c,p29)"]},
]

# WebGL:用评测产出的真实图解(含 base64 网格)。
WEBGL_CASES: list[dict] = [
    {"id": "torus", "spec": ("round3/full", "t4-torus.json"),
     "expect": {"no_hole": False}},
    {"id": "sphere", "spec": ("round3/full", "t3-implicit-surface.json"),
     "expect": {"no_hole": True, "roundish": True}},
    {"id": "cylinder-slice", "spec": ("round3/full", "t3-cylinder-slice.json"),
     "expect": {}},
    {"id": "ellipsoid", "spec": ("round3/full", "t6-ellipsoid.json"),
     "expect": {"no_hole": True}},
]


def _ab(cmd: str, session: str, timeout: int = 240,
        stdin_text: str | None = None) -> tuple[int, str]:
    env = dict(os.environ)
    env["AGENT_BROWSER_SESSION"] = session
    env.setdefault("PYTHONIOENCODING", "utf-8")
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=timeout, env=env, shell=True,
                              input=stdin_text)
    except subprocess.TimeoutExpired:
        return 1, "agent-browser timeout"
    return proc.returncode, (proc.stdout or "") + (proc.stderr or "")


def _eval(js: str, session: str, timeout: int = 240):
    """在页面里执行 JS,返回解析后的结果(--json 的 data.result)。

    走 --stdin 而不是命令行参数:注入整份图解规格时会超过 Windows 命令行长度上限。
    """
    _code, out = _ab("agent-browser eval --json --stdin", session, timeout,
                     stdin_text=js)
    start = out.find("{")
    if start < 0:
        return None, out
    try:
        outer = json.loads(out[start:])
    except ValueError:
        return None, out
    data = outer.get("data") or {}
    return data.get("result"), out


def _open(url: str, session: str) -> str:
    _code, out = _ab(f'agent-browser open "{url}"', session)
    return out


def _wait_for(js_condition: str, session: str, timeout_s: int = 60) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        result, _out = _eval(js_condition, session)
        if result is True or result == "true":
            return True
        time.sleep(1)
    return False


def _backend_normalize(commands: list[str], mode: str) -> list[str] | None:
    """把用例先过后端 validate_geogebra(与产品同一条命令规范化路径)。"""
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    try:
        import config  # noqa: PLC0415
        config.load_env()
        import research_diagrams as rd  # noqa: PLC0415
    except Exception as exc:  # noqa: BLE001
        print(f"无法加载后端校验器: {exc!r}", file=sys.stderr)
        return None
    kind = "geogebra3d" if mode == "3d" else "geogebra2d"
    result = rd.validate_geogebra({"type": kind, "commands": commands})
    return list(result["commands"]) if result else None


def _server_alive(port: int) -> bool:
    """dev server 是否在监听。要同时试 IPv4/IPv6:
    vite 在 Windows 上常只绑 ::1,只探 127.0.0.1 会误报“没启动”。"""
    import socket
    hosts: list[tuple[int, str]] = []
    try:
        for info in socket.getaddrinfo("localhost", port, type=socket.SOCK_STREAM):
            hosts.append((info[0], info[4][0]))
    except OSError:
        pass
    hosts.extend([(socket.AF_INET, "127.0.0.1"), (socket.AF_INET6, "::1")])
    for family, host in hosts:
        try:
            with socket.socket(family, socket.SOCK_STREAM) as sock:
                sock.settimeout(2.0)
                if sock.connect_ex((host, port)) == 0:
                    return True
        except OSError:
            continue
    return False


def run_ggb(port: int, out_dir: Path, ggb_url: str = "",
            _retry: bool = True) -> tuple[int, list[dict]]:
    """GeoGebra:走真实内核(离屏 Applet)构造每一组命令,再看转出的 DiagramSpec。"""
    session = f"mg-ggb-eval-{os.getpid()}"
    url = f"http://localhost:{port}/harness/ggb.html"
    _open(url, session)
    if ggb_url:
        _eval(f"window.__MG_GGB_URL = {json.dumps(ggb_url)}", session)
        print(f"Applet 脚本:{ggb_url}", flush=True)
    injected = []
    effective: dict[str, list[str]] = {}
    for case in GGB_CASES:
        commands = list(case["commands"])
        if case.get("normalize"):
            normalized = _backend_normalize(commands, case.get("mode", "2d"))
            if normalized is None:
                print(f"规范化失败,跳过 {case['id']}", file=sys.stderr)
                continue
            commands = normalized
        effective[case["id"]] = commands
        injected.append({"id": case["id"], "commands": commands,
                         "mode": case.get("mode", "2d"),
                         "withXml": case["id"].startswith("bisector-int")
                         or bool(case.get("dump_xml"))})
    payload = json.dumps(injected, ensure_ascii=False)
    result, raw = _eval(f"window.__cases = {payload}; 'injected'", session)
    if result != "injected":
        print("用例注入失败:", str(raw)[:400], file=sys.stderr)
        return 1, []
    if not _wait_for("window.__ggbReport && window.__ggbReport.done === true",
                     session, 180):
        print("等待 GeoGebra 报告超时(Applet 可能没加载起来)", file=sys.stderr)
        return 1, []
    report_raw, _raw = _eval("JSON.stringify(window.__ggbReport)", session)
    try:
        report = json.loads(report_raw or "{}")
    except ValueError:
        print("报告解析失败:", str(report_raw)[:400], file=sys.stderr)
        return 1, []
    by_id = {item.get("id"): item for item in report.get("results", [])}
    checks: list[dict] = []
    for case in GGB_CASES:
        item = by_id.get(case["id"]) or {}
        kinds = item.get("shapeKinds") or []
        shapes = int(item.get("shapeCount") or 0)
        problems: list[str] = []
        if not item:
            problems.append("没有结果")
        else:
            if not item.get("ok"):
                problems.append(item.get("error") or "没有可渲染形状")
            wanted = case.get("expect_kinds")
            if wanted and not any(kind in kinds for kind in wanted):
                problems.append(f"缺少 {wanted} 形状(实际 {kinds})")
            solid = case.get("expect_solid")
            if solid:
                wanted_kind = str(solid.get("kind") or "")
                found = [shape for shape in (item.get("shapeDetail") or [])
                         if shape.get("kind") == wanted_kind]
                if not found:
                    problems.append(f"没有转换出 {wanted_kind} 形状")
                else:
                    first = found[0]
                    tolerance = float(solid.get("tol") or 0.02)
                    for key in ("x", "y", "z", "r", "height"):
                        want = solid.get(key)
                        got = first.get(key)
                        if want is None:
                            continue
                        if got is None or abs(float(got) - float(want)) > tolerance:
                            problems.append(f"{wanted_kind}.{key} 期望 {want} 实际 {got}")
                    want_axis = solid.get("axis")
                    if want_axis:
                        got_axis = first.get("axis") or []
                        if len(got_axis) < 3:
                            problems.append(f"{wanted_kind} 缺 axis(实际 {got_axis})")
                        elif any(abs(float(got_axis[index]) - float(want_axis[index]))
                                 > tolerance for index in range(3)):
                            problems.append(
                                f"{wanted_kind}.axis 期望 {want_axis} 实际 {got_axis}")
            ellipse = case.get("expect_ellipse")
            if ellipse:
                found = [shape for shape in (item.get("shapeDetail") or [])
                         if shape.get("kind") == "ellipse"]
                if not found:
                    problems.append("没有转换出 ellipse 形状")
                else:
                    first = found[0]
                    tolerance = float(ellipse.get("tol") or 0.05)
                    for key in ("x", "y", "rx", "ry"):
                        want = ellipse.get(key)
                        got = first.get(key)
                        if want is None:
                            continue
                        if got is None or abs(float(got) - float(want)) > tolerance:
                            problems.append(
                                f"ellipse.{key} 期望 {want} 实际 {got}")
            reference = case.get("fewer_shapes_than")
            if reference:
                other = by_id.get(reference) or {}
                if shapes >= int(other.get("shapeCount") or 0):
                    problems.append(
                        f"应少于 {reference}({other.get('shapeCount')}),实际 {shapes}")
            reference = case.get("more_shapes_than")
            if reference:
                other = by_id.get(reference) or {}
                if shapes <= int(other.get("shapeCount") or 0):
                    problems.append(
                        f"应多于 {reference}({other.get('shapeCount')}),实际 {shapes}")
            reference = case.get("same_shapes_as")
            if reference:
                other = by_id.get(reference) or {}
                if sorted(kinds) != sorted(other.get("shapeKinds") or []):
                    problems.append(
                        f"应与 {reference} 形状一致:{kinds} vs {other.get('shapeKinds')}")
        checks.append({
            "id": case["id"], "ok": not problems, "problems": problems,
            "shapeCount": shapes, "shapeKinds": kinds,
            "shapeDetail": item.get("shapeDetail"),
            "type": item.get("type"), "error": item.get("error"),
            "xml": item.get("xml"),
            "commands": effective.get(case["id"]) or case["commands"],
        })
        mark = "PASS" if not problems else "FAIL"
        print(f"[{mark}] {case['id']:22s} {item.get('type')} shapes={shapes} {kinds}"
              + (f"  ← {'; '.join(problems)}" if problems else ""), flush=True)
    # Applet 偶发加载失败(某例 0 形状 + "conversion failed")会连累依赖它的用例。
    # 这类失败是环境抖动、不是代码回归:整批重跑一次(只重试一次,避免掩盖真问题)。
    environmental = [
        entry for entry in checks
        if not entry["ok"] and not entry["shapeCount"]
        and "conversion failed" in (
            str(entry.get("error") or "") + " " + " ".join(entry["problems"])).lower()
    ]
    if _retry and environmental:
        names = ", ".join(entry["id"] for entry in environmental[:4])
        print(f"检测到 Applet 加载失败({names}),整批重跑一次 ...", flush=True)
        return run_ggb(port, out_dir, ggb_url, _retry=False)
    # 诊断:把标注了 dump_xml 的用例的真实 XML 结构打出来(定位"白名单有、转换器不产图")。
    dump_ids = {case["id"] for case in GGB_CASES if case.get("dump_xml")}
    for entry in checks:
        if entry["id"] in dump_ids and entry.get("xml"):
            for block in re.findall(r"<element[^>]*>", str(entry["xml"]))[:9]:
                print(f"      [XML] {entry['id']}: {block[:190]}", flush=True)

    return (0 if all(item["ok"] for item in checks) else 1), checks


def _png_pixels(path: Path):
    """极简 PNG 解码(8bit RGB/RGBA,无隔行):返回 (width, height, rows)。

    venv 里的 Pillow 缺编译扩展,干脆不依赖它;截图只有几百 KB,纯 Python 够快。
    """
    import struct
    import zlib

    raw = path.read_bytes()
    if raw[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("不是 PNG")
    pos = 8
    width = height = 0
    color_type = 0
    chunks: list[bytes] = []
    while pos + 8 <= len(raw):
        length = int.from_bytes(raw[pos:pos + 4], "big")
        kind = raw[pos + 4:pos + 8]
        body = raw[pos + 8:pos + 8 + length]
        pos += 12 + length
        if kind == b"IHDR":
            width, height, depth, color_type = struct.unpack(">IIBB", body[:10])
            if depth != 8 or color_type not in (2, 6):
                raise ValueError(f"不支持的 PNG 格式 depth={depth} type={color_type}")
        elif kind == b"IDAT":
            chunks.append(body)
        elif kind == b"IEND":
            break
    channels = 3 if color_type == 2 else 4
    data = zlib.decompress(b"".join(chunks))
    stride = width * channels
    rows: list[bytearray] = []
    previous = bytearray(stride)
    offset = 0
    for _ in range(height):
        filter_type = data[offset]
        line = bytearray(data[offset + 1:offset + 1 + stride])
        offset += 1 + stride
        if filter_type == 1:
            for index in range(channels, stride):
                line[index] = (line[index] + line[index - channels]) & 0xFF
        elif filter_type == 2:
            for index in range(stride):
                line[index] = (line[index] + previous[index]) & 0xFF
        elif filter_type == 3:
            for index in range(stride):
                left = line[index - channels] if index >= channels else 0
                line[index] = (line[index] + ((left + previous[index]) >> 1)) & 0xFF
        elif filter_type == 4:
            for index in range(stride):
                left = line[index - channels] if index >= channels else 0
                up = previous[index]
                upleft = previous[index - channels] if index >= channels else 0
                estimate = left + up - upleft
                pa, pb, pc = abs(estimate - left), abs(estimate - up), abs(estimate - upleft)
                predictor = left if (pa <= pb and pa <= pc) else (up if pb <= pc else upleft)
                line[index] = (line[index] + predictor) & 0xFF
        rows.append(line)
        previous = line
    return width, height, rows, channels


def _rgb_to_hue(red: float, green: float, blue: float) -> float:
    """色相角(0-360);用来做"像素颜色 ≈ 规格颜色"的稳健比较(不受光照影响)。"""
    top = max(red, green, blue)
    bottom = min(red, green, blue)
    if top - bottom < 1e-6:
        return -1.0
    if top == red:
        hue = ((green - blue) / (top - bottom)) % 6
    elif top == green:
        hue = (blue - red) / (top - bottom) + 2
    else:
        hue = (red - green) / (top - bottom) + 4
    return hue * 60


def _hex_to_rgb(value: object) -> tuple[int, int, int] | None:
    text = str(value or "").strip().lstrip("#")
    if len(text) != 6:
        return None
    try:
        return (int(text[0:2], 16), int(text[2:4], 16), int(text[4:6], 16))
    except ValueError:
        return None


def _png_stats(path: Path, rect: dict) -> dict:
    """独立于浏览器复算截图:非白占比、颜色数、色相分布。"""
    try:
        width, height, rows, channels = _png_pixels(path)
    except Exception as exc:  # noqa: BLE001
        return {"error": f"截图解码失败: {exc!r}"}
    x0 = max(0, int(round(rect.get("x", 0))))
    y0 = max(0, int(round(rect.get("y", 0))))
    box_w = int(round(rect.get("width", 0))) or width
    box_h = int(round(rect.get("height", 0))) or height
    x1, y1 = min(width, x0 + box_w), min(height, y0 + box_h)
    if x1 <= x0 or y1 <= y0:
        return {"error": "画布矩形无效"}
    painted = 0
    total = 0
    colors: set[tuple[int, int, int]] = set()
    hues: dict[int, int] = {}
    for y in range(y0, y1):
        line = rows[y]
        for x in range(x0, x1):
            offset = x * channels
            red, green, blue = line[offset], line[offset + 1], line[offset + 2]
            total += 1
            if red > 245 and green > 245 and blue > 245:
                continue
            painted += 1
            colors.add((red >> 4, green >> 4, blue >> 4))
            hue = _rgb_to_hue(red, green, blue)
            if hue >= 0:
                bucket = int(hue // 15) * 15
                hues[bucket] = hues.get(bucket, 0) + 1
    return {
        "imageWidth": width, "imageHeight": height,
        "crop": [x0, y0, x1 - x0, y1 - y0],
        "paintedRatio": painted / max(1, total),
        "distinctColors": len(colors),
        "hueBuckets": dict(sorted(hues.items(), key=lambda item: -item[1])[:4]),
    }


def _spec_hues(spec: dict) -> list[int]:
    """图解规格里出现过的颜色(色相角),用于"像素 ≈ 规格"的核对。"""
    hues: list[int] = []
    for shape in spec.get("shapes") or []:
        if not isinstance(shape, dict):
            continue
        rgb = _hex_to_rgb(shape.get("color"))
        if rgb is None:
            continue
        hue = _rgb_to_hue(*rgb)
        if hue >= 0:
            hues.append(int(hue))
    return sorted(set(hues))


def _hue_matches(buckets: dict, expected: list[int], tolerance: int = 30) -> bool:
    for bucket in buckets:
        for hue in expected:
            gap = abs(int(bucket) - hue) % 360
            if gap <= tolerance or gap >= 360 - tolerance:
                return True
    return False


# 2D SVG:验证"渲染前抽稀"在真实浏览器里生效且保形(首尾点保留)。
SVG_CASES: list[dict] = [
    {"id": "fourier-square", "spec": ("round5/fidelity", "t6-fourier-square.json"),
     "expect": {"simplified": True, "keep_ratio": 0.9}},
    {"id": "sin-extrema", "spec": ("round5/fidelity", "t2-sin-extrema.json"),
     "expect": {"simplified": True, "keep_ratio": 0.9}},
    {"id": "param-circle", "spec": ("round5/fidelity", "t2-param-circle.json"),
     "expect": {"simplified": False}, "under_threshold": True},
    # 判别用例:1400 点落在"固定阈值 1500"与"当前像素阈值(约 1330)"之间。
    # 像素预算生效 → 抽稀;退回固定阈值 1500 → 原样保留(这条就会红)。
    {"id": "pixel-budget-1400", "spec_inline": {
        "schemaVersion": 1, "type": "plot2d", "nodes": [], "edges": [],
        "annotations": [],
        "shapes": [{"kind": "curve", "label": "y=sin(9x)",
                    "points": [[round(index * 6.2832 / 1399, 6),
                                round(math.sin(9 * index * 6.2832 / 1399), 6)]
                               for index in range(1400)]}],
    }, "expect": {"simplified": True, "keep_ratio": 0.9}},
]


def run_svg(port: int, out_dir: Path) -> tuple[int, list[dict]]:
    """SVG 2D:真实 DiagramSvg 渲染,回读抽稀后的折线点数与取值范围。"""
    session = f"mg-svg-eval-{os.getpid()}"
    url = f"http://localhost:{port}/harness/render2d.html"
    checks: list[dict] = []
    for case in SVG_CASES:
        rel_dir, name = case.get("spec") or ("", "")
        path = ARTIFACTS / rel_dir / "diagrams" / name
        problems: list[str] = []
        report: dict = {}
        if "spec_inline" not in case and not path.exists():
            problems.append(f"缺少图解 {path}")
        else:
            spec = case.get("spec_inline") or json.loads(
                path.read_text(encoding="utf-8"))
            # 等 harness 上报的 sourceCounts 与本次注入的 spec 一致,避免读到上一条的旧报告。
            expected = json.dumps([
                len(shape.get("points") or [])
                for shape in (spec.get("shapes") or [])
                if isinstance(shape.get("points"), list) and shape.get("points")
            ], separators=(",", ":"))
            old_token, _raw = _eval("String(window.__harnessToken || '')", session)
            _open(url, session)
            # 等新页面的令牌出现(旧页的令牌一定不同),再注入——否则注入会打在上一页上。
            if not _wait_for(
                    "window.__harnessToken && window.__harnessToken !== "
                    + json.dumps(str(old_token or "")), session, 30):
                checks.append({"id": case["id"], "ok": False,
                               "problems": ["页面未换新(令牌未变)"], "report": {}})
                print(f"[FAIL] {case['id']:16s} 页面未换新", flush=True)
                continue
            # harness 只在页面加载时等一次 __spec(之后不会因 spec 变化重渲染),
            # 所以要等它的脚本就绪再注入,才能在 waitForSpec 窗口内被接住。
            if not _wait_for("typeof window.__buildSvgReport === 'function'",
                             session, 30):
                checks.append({"id": case["id"], "ok": False,
                               "problems": ["harness 未就绪"], "report": {}})
                print(f"[FAIL] {case['id']:16s} harness 未就绪", flush=True)
                continue
            result, _raw = _eval(
                f"window.__spec = {json.dumps(spec, ensure_ascii=False)}; 'ok'",
                session)
            if result != "ok":
                problems.append("规格注入失败")
            elif not _wait_for(
                    "window.__buildSvgReport && JSON.stringify("
                    "window.__buildSvgReport().sourceCounts) === "
                    + json.dumps(expected),
                    session, 60):
                problems.append("渲染未上报(源点数与注入的规格不符)")
            else:
                raw, _raw = _eval("JSON.stringify(window.__buildSvgReport())", session)
                try:
                    report = json.loads(raw or "{}")
                except ValueError:
                    problems.append("SVG 上报解析失败")
        if report:
            drawn = report.get("drawnCounts") or []
            source = report.get("sourceCounts") or []
            largest_drawn = int(drawn[0]) if drawn else 0
            largest_source = max([int(v) for v in source] or [0])
            report["largestDrawn"] = largest_drawn
            report["largestSource"] = largest_source
            if not drawn:
                problems.append("没有画出任何折线")
            expect = case.get("expect") or {}
            if case.get("under_threshold"):
                # 低于抽稀阈值的形状必须原样画出(不被动)
                if largest_drawn != largest_source:
                    problems.append(
                        f"应保持原样,实际 {largest_source} → {largest_drawn}")
            elif expect.get("simplified"):
                if largest_source > 0 and largest_drawn >= largest_source:
                    problems.append(
                        f"抽稀没生效:{largest_source} → {largest_drawn}")
                ratio = float(expect.get("keep_ratio") or 1.0)
                if largest_source and largest_drawn > largest_source * ratio:
                    problems.append(
                        f"抽稀不足:{largest_source} → {largest_drawn}"
                        f"(期望 ≤ {int(largest_source * ratio)})")
            box = report.get("svgBox") or {}
            if box and (not box.get("width") or not box.get("height")):
                problems.append("图形没有尺寸(可能整图没渲染出来)")
            # 证据与不变量:以**组件真正用上的预算**为准(不是事后旁算),
            # 并核对"点数低于阈值就必须原样保留"。
            budget = report.get("simplifyBudget") or {}
            threshold = budget.get("threshold")
            if isinstance(threshold, (int, float)) and threshold > 0:
                report["budgetThreshold"] = int(threshold)
                report["budgetEpsilon"] = round(
                    float(budget.get("epsilon") or 0), 6)
                if largest_source and largest_source <= threshold \
                        and largest_drawn != largest_source:
                    problems.append(
                        f"{largest_source} 点低于像素阈值 {int(threshold)},"
                        f"应原样保留(实际 {largest_drawn})")
        checks.append({"id": case["id"], "ok": not problems,
                       "problems": problems, "report": report})
        mark = "PASS" if not problems else "FAIL"
        print(f"[{mark}] {case['id']:16s} polyline={report.get('polylineCount')} "
              f"源={report.get('largestSource')} → 画={report.get('largestDrawn')}"
              + (f" px/单位={report.get('pxPerUnit')} 阈值={report.get('budgetThreshold')}"
                 f" ε={report.get('budgetEpsilon')}" if report.get("budgetThreshold") else "")
              + (f"  ← {'; '.join(problems)}" if problems else ""), flush=True)
    return (0 if all(item["ok"] for item in checks) else 1), checks


def run_webgl(port: int, out_dir: Path) -> tuple[int, list[dict]]:
    """WebGL:把真实 Diagram3D 渲染出来,回读帧缓冲 + 截图交叉核对。"""
    session = f"mg-webgl-eval-{os.getpid()}"
    url = f"http://localhost:{port}/harness/render3d.html"
    shots = out_dir / "shots"
    shots.mkdir(parents=True, exist_ok=True)
    checks: list[dict] = []
    for case in WEBGL_CASES:
        rel_dir, name = case["spec"]
        path = ARTIFACTS / rel_dir / "diagrams" / name
        problems: list[str] = []
        stats: dict = {}
        if not path.exists():
            problems.append(f"缺少图解 {path}")
        else:
            spec = json.loads(path.read_text(encoding="utf-8"))
            _open(url, session)
            result, _raw = _eval(
                f"window.__spec = {json.dumps(spec, ensure_ascii=False)}; 'ok'",
                session)
            if result != "ok":
                problems.append("规格注入失败")
            elif not _wait_for("window.__renderReady === true", session, 90):
                problems.append("渲染未就绪")
            else:
                time.sleep(2.5)  # 等网格上传并绘制完成
                stats_raw, _raw = _eval(
                    "JSON.stringify(window.__refreshStats(5, 5))", session)
                try:
                    stats = json.loads(stats_raw or "{}")
                except ValueError:
                    problems.append("像素统计解析失败")
        if stats and not stats.get("error"):
            ratio = float(stats.get("paintedRatio") or 0)
            colors = int(stats.get("distinctColors") or 0)
            if not 0.005 <= ratio <= 0.98:
                problems.append(f"绘制占比异常 {ratio:.4f}(空白或糊满)")
            if colors < 3:
                problems.append(f"只有 {colors} 种颜色,像是没上色的色块")
            expect = case.get("expect") or {}
            if expect.get("roundish"):
                box = stats.get("boundingBox") or {}
                if box:
                    width = int(box["maxX"]) - int(box["minX"]) + 1
                    height = int(box["maxY"]) - int(box["minY"]) + 1
                    aspect = width / max(1, height)
                    stats["aspect"] = round(aspect, 3)
                    if not 0.45 <= aspect <= 2.2:
                        problems.append(f"轮廓长宽比 {aspect:.2f} 不像回转体")
                    canvas_w = float(stats.get("width") or 1)
                    canvas_h = float(stats.get("height") or 1)
                    off_x = abs((float(box["minX"]) + float(box["maxX"])) / 2
                                - canvas_w / 2) / canvas_w
                    off_y = abs((float(box["minY"]) + float(box["maxY"])) / 2
                                - canvas_h / 2) / canvas_h
                    stats["offsetRatio"] = [round(off_x, 3), round(off_y, 3)]
                    if max(off_x, off_y) > 0.25:
                        problems.append(f"轮廓明显偏心 {stats['offsetRatio']}")
            shot = shots / f"{case['id']}.png"
            _ab(f'agent-browser screenshot "{shot}"', session)
            if shot.exists():
                cross = _png_stats(shot, stats.get("rect") or {})
                stats["screenshot"] = cross
                if "paintedRatio" not in cross:
                    problems.append(f"截图复核失败:{cross.get('error')}")
                else:
                    if abs(float(cross["paintedRatio"]) - ratio) > 0.3:
                        problems.append(
                            "截图与帧缓冲占比相差 "
                            f"{abs(float(cross['paintedRatio']) - ratio):.3f}"
                            "(两条独立通道不一致)")
                    # 像素颜色要对得上规格里写的颜色(比色相,光照不影响);
                    # 规格没写颜色时退回 Diagram3D 默认配色(青蓝系),仍能抓到串色。
                    expected = _spec_hues(spec)
                    buckets = cross.get("hueBuckets") or {}
                    stats["expectedHues"] = expected or "default"
                    if buckets:
                        if expected:
                            matched = _hue_matches(buckets, expected)
                            wanted = f"{expected}°"
                        else:
                            matched = any(170 <= int(bucket) <= 280
                                          for bucket in buckets)
                            wanted = "默认青蓝系 170-280°"
                        if not matched:
                            problems.append(f"像素色相 {buckets} 与期望 {wanted} 不符")
        checks.append({"id": case["id"], "ok": not problems,
                       "problems": problems, "stats": stats, "spec": str(path)})
        mark = "PASS" if not problems else "FAIL"
        print(f"[{mark}] {case['id']:16s} painted="
              f"{float(stats.get('paintedRatio') or 0):.4f} "
              f"colors={stats.get('distinctColors')} hole={stats.get('hole')} "
              f"aspect={stats.get('aspect')}"
              + (f"  ← {'; '.join(problems)}" if problems else ""), flush=True)
    return (0 if all(item["ok"] for item in checks) else 1), checks


def _write_report(out_dir: Path, ggb: list[dict], webgl: list[dict],
                  ggb_code: int, webgl_code: int,
                  svg: list[dict] | None = None, svg_code: int = 0) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    lines = ["# 浏览器侧图解核验(GeoGebra Applet + WebGL 像素)", "",
             f"- 生成时间 {time.strftime('%Y-%m-%d %H:%M:%S')}",
             "- GeoGebra:deployggb.js → 离屏 Applet → evalCommand → getXML → "
             "diagramFromGeoGebraXml;",
             "- WebGL:真实 Diagram3D 渲染后 readPixels 回读帧缓冲,并用截图独立复核。",
             "- SVG 2D:真实 DiagramSvg 渲染,回读抽稀前后的折线点数(验证渲染前抽稀生效且保形)。",
             ""]
    if ggb:
        passed = sum(1 for item in ggb if item["ok"])
        lines += [f"## 一、GeoGebra 内核({passed}/{len(ggb)})", "",
                  "| 用例 | 类型 | 形状数 | 形状 | 结果 | 备注 |",
                  "| --- | --- | --- | --- | --- | --- |"]
        for item in ggb:
            lines.append(
                f"| {item['id']} | {item['type'] or '—'} | {item['shapeCount']} | "
                f"{', '.join(item['shapeKinds'][:6])} | "
                f"{'PASS' if item['ok'] else 'FAIL'} | "
                f"{'; '.join(item['problems'])[:140]} |")
        lines.append("")
    if webgl:
        passed = sum(1 for item in webgl if item["ok"])
        lines += [f"## 二、WebGL 像素({passed}/{len(webgl)})", "",
                  "| 图解 | 绘制占比 | 颜色数 | 长宽比 | 偏心 | 截图复核 | 像素色相 | 结果 |",
                  "| --- | --- | --- | --- | --- | --- | --- | --- |"]
        for item in webgl:
            stats = item.get("stats") or {}
            shot = stats.get("screenshot") or {}
            ratio = float(stats.get("paintedRatio") or 0)
            shot_ratio = shot.get("paintedRatio")
            shown = "-" if shot_ratio is None else f"{float(shot_ratio):.4f}"
            offset = stats.get("offsetRatio")
            lines.append(
                f"| {item['id']} | {ratio:.4f} | {stats.get('distinctColors')} | "
                f"{stats.get('aspect')} | "
                f"{'-' if not offset else '/'.join(str(v) for v in offset)} | "
                f"{shown} | "
                f"{stats.get('expectedHues') or '-'} vs "
                f"{list((shot.get('hueBuckets') or {}).keys()) or '-'} | "
                f"{'PASS' if item['ok'] else 'FAIL'} |")
        lines.append("")
    if svg:
        passed = sum(1 for item in svg if item["ok"])
        lines += [f"## 三、SVG 2D 抽稀({passed}/{len(svg)})", "",
                  "| 图解 | 折线数 | 源点数 | 画出的点数 | 结果 | 备注 |",
                  "| --- | --- | --- | --- | --- | --- |"]
        for item in svg:
            report = item.get("report") or {}
            lines.append(
                f"| {item['id']} | {report.get('polylineCount')} | "
                f"{report.get('largestSource')} | {report.get('largestDrawn')} | "
                f"{'PASS' if item['ok'] else 'FAIL'} | "
                f"{'; '.join(item['problems'])[:120]} |")
        lines.append("")
    lines.append(f"退出码:ggb={ggb_code} svg={svg_code} webgl={webgl_code}")
    (out_dir / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (out_dir / "results.json").write_text(
        json.dumps({"ggb": ggb, "svg": svg, "webgl": webgl},
                   ensure_ascii=False, indent=2),
        encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description="浏览器侧图解核验")
    parser.add_argument("--check", choices=("ggb", "webgl", "svg", "all"),
                        default="all")
    parser.add_argument("--port", type=int, default=5199,
                        help="frontend dev server 端口")
    parser.add_argument(
        "--ggb-url", default="",
        help="覆盖 deployggb.js 地址(Applet 多版本验证;须在打开页面前注入)")
    parser.add_argument("--out", default=str(DEFAULT_OUT))
    parser.add_argument(
        "--skip-browser", action="store_true",
        help="显式跳过浏览器核验(无网络/未起 dev server),打印原因并以 0 退出")
    args = parser.parse_args()
    if args.skip_browser:
        print(
            "跳过浏览器核验:--skip-browser(未验证 GeoGebra Applet / WebGL 像素;"
            "发布前需在 dev server 可用时补跑 --check all)。",
            flush=True,
        )
        return 0
    if not _server_alive(args.port):
        print(
            f"dev server 未在 127.0.0.1:{args.port} 监听 —— 先运行 "
            f"`cd frontend && npm run dev -- --port {args.port}`,"
            "或用 --skip-browser 明确跳过。",
            file=sys.stderr, flush=True)
        return 1
    out_dir = Path(args.out)
    ggb: list[dict] = []
    webgl: list[dict] = []
    svg: list[dict] = []
    ggb_code = webgl_code = svg_code = 0
    if args.check in ("ggb", "all"):
        print("== GeoGebra 内核(Applet 真实构造)==", flush=True)
        ggb_code, ggb = run_ggb(args.port, out_dir, args.ggb_url)
    if args.check in ("svg", "all"):
        print("== SVG 2D(真实 DiagramSvg + 渲染前抽稀)==", flush=True)
        svg_code, svg = run_svg(args.port, out_dir)
    if args.check in ("webgl", "all"):
        print("== WebGL 像素(真实 Diagram3D)==", flush=True)
        webgl_code, webgl = run_webgl(args.port, out_dir)
    _write_report(out_dir, ggb, webgl, ggb_code, webgl_code, svg, svg_code)
    print(f"报告:{out_dir / 'report.md'}")
    return ggb_code or webgl_code or svg_code


if __name__ == "__main__":
    raise SystemExit(main())

