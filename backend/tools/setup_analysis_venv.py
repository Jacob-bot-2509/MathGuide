"""创建 B 方案的分析 worker 专用 venv:backend/.venv-analysis。

用法(backend 下):
  ..\\.venv\\Scripts\\python.exe tools\\setup_analysis_venv.py
  ..\\.venv\\Scripts\\python.exe tools\\setup_analysis_venv.py --python D:\\Python\\python.exe

固定版本是为了避免 scipy 1.18 移除 statsmodels 0.14.4 依赖的 `_lazywhere`:
  numpy 2.2.6 / scipy 1.14.1 / pandas 2.2.3 / statsmodels 0.14.4
磁盘约 327 MiB;单次回归 RSS 约 150-250 MiB。
"""
from __future__ import annotations

import argparse
import subprocess
import sys
import venv
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_PATH = ROOT / ".venv-analysis"
PINNED = [
    "numpy==2.2.6",
    "scipy==1.14.1",
    "pandas==2.2.3",
    "patsy==1.0.3",
    "statsmodels==0.14.4",
]


def venv_python(path: Path) -> Path:
    windows = path / "Scripts" / "python.exe"
    posix = path / "bin" / "python"
    return windows if windows.exists() else posix


def main() -> int:
    parser = argparse.ArgumentParser(description="创建 analysis worker venv")
    parser.add_argument("--python", default=sys.executable,
                        help="用于创建 venv 的解释器")
    parser.add_argument("--path", default=str(DEFAULT_PATH))
    parser.add_argument("--skip-install", action="store_true")
    args = parser.parse_args()
    target = Path(args.path)
    python = venv_python(target)
    if not python.exists():
        print(f"创建 venv: {target} (base: {args.python})", flush=True)
        venv.EnvBuilder(with_pip=True).create(str(target))
        python = venv_python(target)
    if not python.exists():
        print(f"venv 创建失败,找不到解释器: {python}", file=sys.stderr)
        return 1
    if args.skip_install:
        print(f"跳过依赖安装: {python}")
        return 0
    print("安装固定依赖:", " ".join(PINNED), flush=True)
    subprocess.run([str(python), "-m", "pip", "install", "--upgrade", "pip"],
                   check=True)
    subprocess.run([str(python), "-m", "pip", "install", "--force-reinstall",
                    *PINNED], check=True)
    check = subprocess.run(
        [str(python), "-c",
         "import numpy, scipy, pandas, statsmodels, analysis_regression;"
         "print('ok', numpy.__version__, scipy.__version__)"],
        cwd=str(ROOT), check=False)
    if check.returncode != 0:
        print("依赖导入失败", file=sys.stderr)
        return check.returncode
    print(f"完成: {python}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
