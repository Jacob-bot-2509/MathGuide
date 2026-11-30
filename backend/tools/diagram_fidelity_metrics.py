"""图解保真度量:点数 / 网格顶点 / 包体,用于"抬上限到底有没有让图更细"的前后对比。

用法(在 backend 下):
  ..\\.venv\\Scripts\\python.exe tools\\diagram_fidelity_metrics.py --dir ..\\docs\\reports\\diagram-capability\\round3\\full
  ..\\.venv\\Scripts\\python.exe tools\\diagram_fidelity_metrics.py --dir <新> --compare <旧>
"""
from __future__ import annotations

import argparse
import json
import os
from collections import defaultdict
from pathlib import Path


def scan(directory: Path, names: set[str] | None = None) -> dict:
    """按形状类型汇总:数量、点数、网格顶点、最大 JSON 字节。

    names 非空时只统计这些文件名——前后对比必须同题,否则"每类型最大值"
    会把旧集里的其它题拉进来,得出错误的结论。
    """
    per_kind: dict[str, dict] = defaultdict(
        lambda: {"n": 0, "max_points": 0, "max_verts": 0, "max_segments": 0,
                 "max_kb": 0.0})
    per_file: list[tuple[float, str, int, int]] = []
    total_files = 0
    for path in sorted(directory.glob("diagrams/*.json")):
        if names is not None and path.name not in names:
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        total_files += 1
        size_kb = os.path.getsize(path) / 1024
        file_points = 0
        file_verts = 0
        for shape in data.get("shapes") or []:
            if not isinstance(shape, dict):
                continue
            kind = str(shape.get("kind") or "?")
            points = len(shape["points"]) if isinstance(shape.get("points"), list) else 0
            segments = (len(shape["segments"])
                        if isinstance(shape.get("segments"), list) else 0)
            verts = int(shape.get("vertexCount") or 0)
            info = per_kind[kind]
            info["n"] += 1
            info["max_points"] = max(info["max_points"], points)
            info["max_verts"] = max(info["max_verts"], verts)
            info["max_segments"] = max(info["max_segments"], segments)
            file_points += points + 2 * segments
            file_verts += verts
        per_file.append((size_kb, path.name, file_points, file_verts))
    per_file.sort(reverse=True)
    return {"dir": str(directory), "files": total_files, "per_kind": dict(per_kind),
            "biggest": per_file[:8]}


def render(current: dict, previous: dict | None) -> None:
    print(f"目录 {current['dir']}  ({current['files']} 张图)")
    print("每行是该类型形状的最大值;KB 是文件级(一个文件含多个形状),见下表。")
    print(f"{'kind':22} {'数量':>4} {'最大点数':>8} {'最大段数':>8} {'最大顶点':>8}"
          + ("   旧→新" if previous else ""))
    kinds = sorted(set(current["per_kind"]) | set(previous["per_kind"] if previous else {}))
    for kind in kinds:
        now = current["per_kind"].get(kind)
        was = (previous or {}).get("per_kind", {}).get(kind)
        if now is None:
            continue
        line = (f"{kind:22} {now['n']:>4} {now['max_points']:>8} "
                f"{now['max_segments']:>8} {now['max_verts']:>8}")
        if was:
            line += (f"   {was['max_points']}→{now['max_points']} 点 / "
                     f"{was['max_verts']}→{now['max_verts']} 顶点")
        print(line)
    print("\n最大 5 张图(旧→新 只在 --compare 时给):")
    old_by_name = {name: (kb, pts, verts)
                   for kb, name, pts, verts in (previous or {}).get("biggest", [])}
    for kb, name, points, verts in current["biggest"][:5]:
        extra = ""
        if name in old_by_name:
            old_kb, old_points, old_verts = old_by_name[name]
            extra = (f"   {old_points}→{points} 点 / {old_verts}→{verts} 顶点 / "
                     f"{old_kb:.0f}→{kb:.0f}KB")
        print(f"  {kb:7.1f}KB {points:6d}点 {verts:6d}顶点  {name}{extra}")


def main() -> int:
    parser = argparse.ArgumentParser(description="图解保真度量")
    parser.add_argument("--dir", required=True, help="含 diagrams/ 的目录")
    parser.add_argument("--compare", default="", help="旧目录,用于前后对比")
    args = parser.parse_args()
    current_dir = Path(args.dir)
    if args.compare:
        previous_dir = Path(args.compare)
        shared = {path.name for path in current_dir.glob("diagrams/*.json")} & {
            path.name for path in previous_dir.glob("diagrams/*.json")}
        print(f"对比同题 {len(shared)} 张(只统计两边都有的文件名)\n")
        current = scan(current_dir, shared)
        previous = scan(previous_dir, shared)
    else:
        current = scan(current_dir)
        previous = None
    if not current["files"]:
        print("没有找到 diagrams/*.json", flush=True)
        return 1
    render(current, previous)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
