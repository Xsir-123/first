# -*- coding: utf-8 -*-
"""初始化数据库。"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.config import get_db_path  # noqa: E402
from app.db import init_db  # noqa: E402

if __name__ == "__main__":
    init_db()
    print("数据库已初始化:", get_db_path())
