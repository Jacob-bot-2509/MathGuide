"""前后端 GeoGebra 白名单一致性。

P1-8 要的是"白名单不许漂移":前端 geogebraWhitelist.ts 只做过滤、不做归一化,
一旦后端能下发某个命令而前端名单里没有,那个命令会被**静默丢掉**(图少一块),
用户看不到任何报错。这里直接解析 TS 源文件比对两边的集合。
"""
import re
from pathlib import Path

import research_diagrams as rd

TS = (Path(__file__).resolve().parents[2]
      / "frontend" / "src" / "services" / "geogebraWhitelist.ts")


def _ts_names(text: str, block: str) -> set[str]:
    """取出 TS 里某个 Set 块里的字符串字面量。"""
    match = re.search(rf"const {block}[^=]*=\s*(?:new Set\()?\[(.*?)\]",
                      text, re.S)
    assert match, f"没找到 {block}"
    return set(re.findall(r"'([A-Za-z]\w*)'", match.group(1)))


def test_frontend_whitelist_covers_everything_backend_can_emit():
    text = TS.read_text(encoding="utf-8")
    front_2d = _ts_names(text, "COMMANDS_2D")
    front_3d = front_2d | _ts_names(text, "COMMANDS_3D")

    # 后端每允许一个名字,最终下发的名字:命中别名表就走别名目标,否则只统一官方大小写。
    def emitted(names: set[str]) -> set[str]:
        out: set[str] = set()
        for name in names:
            if name in rd._GEO_ALIASES:
                out.add(rd._GEO_ALIASES[name])
            else:
                out.add(rd._GEO_CANONICAL.get(name, name))
        return out

    missing_2d = sorted(emitted(rd._GEO_COMMANDS_2D) - front_2d)
    missing_3d = sorted(emitted(rd._GEO_COMMANDS_3D) - front_3d)
    assert not missing_2d, f"后端会下发但前端 2D 名单没有:{missing_2d}"
    assert not missing_3d, f"后端会下发但前端 3D 名单没有:{missing_3d}"


def test_forbidden_token_lists_agree():
    text = TS.read_text(encoding="utf-8")
    front = {token.lower() for token in
             re.findall(r"'([^']+)'", re.search(r"const FORBIDDEN = \[(.*?)\]",
                                                text, re.S).group(1))}
    back = {token.lower() for token in rd._GEO_FORBIDDEN}
    assert not back - front, f"后端禁用词前端没拦:{sorted(back - front)}"


def test_alias_targets_are_real_commands_not_placeholders():
    """别名只能指向真实命令名:Perpendicular/Parallel/ParallelLine 都是错的。"""
    bad = {"Perpendicular", "Parallel", "ParallelLine"}
    assert not (set(rd._GEO_ALIASES.values()) & bad)
    assert not (set(rd._GEO_CANONICAL.values()) & bad)


def test_frontend_list_does_not_promise_more_than_backend_allows():
    """反方向漂移也要拦:前端名单里的名字,后端必须认得(命令/别名/canonical 目标之一)。

    否则前端会放行一条后端永远不会下发的命令——这种"多出来的名字"往往是假命令。
    """
    text = TS.read_text(encoding="utf-8")
    allowed = ({name for name in rd._GEO_COMMANDS_2D}
               | {name.lower() for name in rd._GEO_CANONICAL.values()}
               | {name for name in rd._GEO_ALIASES}
               | {name.lower() for name in rd._GEO_ALIASES.values()})
    extras = sorted(name for name in _ts_names(text, "COMMANDS_2D")
                    if name.lower() not in allowed)
    assert not extras, f"前端 2D 名单里的名字后端不认:{extras}"


def test_parallel_vector_is_not_a_real_command():
    """实测:Applet 对 `ParallelVector(l)` 什么都不造(只有 PerpendicularVector 有)。

    所以它不该留在白名单里——留着只会让模型写出被静默丢掉的命令。
    """
    assert "parallelvector" not in rd._GEO_COMMANDS_2D
    assert rd.validate_geogebra(
        {"type": "geogebra2d", "commands": ["l:y=2x", "v=ParallelVector(l)"]}) is None
    assert rd.validate_geogebra(
        {"type": "geogebra2d", "commands": ["l:y=2x", "v=PerpendicularVector(l)"]}
    ) is not None
