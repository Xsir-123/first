# -*- coding: utf-8 -*-
import os
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(ROOT / "backend"))

import pytest

import time as _time

_COUNTER = {"n": 0}
_BASE = {"path": None}


def _fresh_base():
    if _BASE["path"] is None or not _BASE["path"].exists():
        # 注意：必须由 Python 自己创建父目录，预建目录在本机 ACL 下可能拒绝子目录创建
        base = ROOT / "data" / f"pt_{os.getpid()}_{int(_time.time() * 1000)}"
        base.mkdir(parents=True, exist_ok=True)
        _BASE["path"] = base
    return _BASE["path"]


@pytest.fixture()
def tmp_path():
    """本机系统 Temp 不可写、内置 tmp_path 又受 ACL 影响；改用工作区内由 Python 新建的目录。"""
    base = _fresh_base()
    _COUNTER["n"] += 1
    d = base / f"t_{os.getpid()}_{_COUNTER['n']}"
    if d.exists():
        shutil.rmtree(d, ignore_errors=True)
    d.mkdir()
    try:
        yield d
    finally:
        shutil.rmtree(d, ignore_errors=True)


@pytest.fixture()
def tmp_db(tmp_path, monkeypatch):
    monkeypatch.setenv("ASTOCK_DB_PATH", str(tmp_path / "test.db"))
    monkeypatch.setenv("ASTOCK_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.delenv("LLM_BASE_URL", raising=False)
    monkeypatch.delenv("LLM_MODEL", raising=False)
    from app.db import init_db
    init_db()
    return tmp_path
