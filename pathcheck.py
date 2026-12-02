#!/usr/bin/env python3
"""根目录便捷入口：``python3 pathcheck.py drill examples``。

功能与 ``python3 -m pathlang`` 完全一致；从任意工作目录运行时会把本文件
所在目录加入 ``sys.path``，保证能导入同仓库的 ``pathlang`` 包。
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from pathlang.cli import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
