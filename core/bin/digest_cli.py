#!/usr/bin/env python3
"""core CLI 启动器。

用法（任意平台）：
    python core/bin/digest_cli.py --home <数据目录> view
DSH 适配器就是这样调用 core 的；Hermes 适配器直接 import digest_core，不经过 CLI。
"""

import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from digest_core.cli import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
