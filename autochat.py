# -*- coding: utf-8 -*-
"""万象阁 入口。

    python autochat.py

实际逻辑都在 wanxiangge\\ 包里，这里只是个薄壳。
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from wanxiangge.runner import main

if __name__ == '__main__':
    sys.exit(main())
