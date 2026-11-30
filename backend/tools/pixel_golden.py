"""WebGL 截图像素金标准:同尺寸、逐像素比较,超过容差即失败。

用途:固定 CI/本机渲染器后,防止 3D 渲染链路被无意改坏。
不同 GPU/驱动会有细微波纹;默认用"通道差 <= 16 且变化像素 <= 2%"的容差,
不做跨机器的绝对逐像素比较。

用法(backend 下):
  ..\\.venv\\Scripts\\python.exe tools\\pixel_golden.py --update
  ..\\.venv\\Scripts\\python.exe tools\\pixel_golden.py
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

from browser_diagram_checks import _png_pixels

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_BASELINE = ROOT.parent / "docs" / "reports" / "diagram-capability" / "golden" / "webgl"
DEFAULT_CURRENT = ROOT.parent / "docs" / "reports" / "diagram-capability" / "round4" / "shots"


def compare_png(first: Path, second: Path, channel_threshold: int) -> dict:
    width_a, height_a, rows_a, channels = _png_pixels(first)
    width_b, height_b, rows_b, channels_b = _png_pixels(second)
    if (width_a, height_a) != (width_b, height_b):
        return {"ok": False, "reason": "尺寸不同",
                "size": [width_a, height_a, width_b, height_b]}
    if channels != channels_b:
        return {"ok": False, "reason": "通道数不同"}
    changed = 0
    worst = 0
    for row_a, row_b in zip(rows_a, rows_b):
        for index in range(0, len(row_a), channels):
            diff = max(abs(row_a[index + offset] - row_b[index + offset])
                       for offset in range(3))
            worst = max(worst, diff)
            if diff > channel_threshold:
                changed += 1
    total = width_a * height_a
    return {"ok": True, "changed": changed, "total": total,
            "ratio": changed / total if total else 0.0, "worst": worst}


def main() -> int:
    parser = argparse.ArgumentParser(description="WebGL 截图像素金标准")
    parser.add_argument("--baseline", default=str(DEFAULT_BASELINE))
    parser.add_argument("--current", default=str(DEFAULT_CURRENT))
    parser.add_argument("--update", action="store_true",
                        help="把 current 复制为 baseline")
    parser.add_argument("--channel-threshold", type=int, default=16)
    parser.add_argument("--max-changed-ratio", type=float, default=0.02)
    parser.add_argument("--out", default="")
    args = parser.parse_args()
    baseline = Path(args.baseline)
    current = Path(args.current)
    baseline.mkdir(parents=True, exist_ok=True)
    files = sorted(current.glob("*.png"))
    if not files:
        print(f"没有截图:{current}", file=sys.stderr)
        return 2
    if args.update:
        for path in files:
            shutil.copy2(path, baseline / path.name)
        print(f"已更新 {len(files)} 张 baseline -> {baseline}")
        return 0

    results: list[dict] = []
    failures = 0
    for path in files:
        golden = baseline / path.name
        item = {"name": path.name}
        if not golden.exists():
            item.update({"ok": False, "reason": "缺 baseline"})
        else:
            try:
                item.update(compare_png(golden, path, args.channel_threshold))
                if item.get("ok") and item["ratio"] > args.max_changed_ratio:
                    item["ok"] = False
                    item["reason"] = (
                        f"变化像素 {item['ratio']:.3%} > "
                        f"{args.max_changed_ratio:.2%}")
            except Exception as exc:  # noqa: BLE001
                item.update({"ok": False, "reason": repr(exc)})
        if not item.get("ok"):
            failures += 1
        results.append(item)
        mark = "PASS" if item.get("ok") else "FAIL"
        detail = item.get("reason") or (
            f"changed={item.get('ratio', 0):.4%} worst={item.get('worst')}")
        print(f"[{mark}] {path.name:24s} {detail}")
    summary = {
        "baseline": str(baseline), "current": str(current),
        "channel_threshold": args.channel_threshold,
        "max_changed_ratio": args.max_changed_ratio,
        "failures": failures, "results": results,
    }
    if args.out:
        Path(args.out).write_text(
            json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"失败 {failures}/{len(files)}")
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
