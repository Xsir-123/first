# -*- coding: utf-8 -*-
"""应用配置：路径、版本号、LLM 配置、模拟交易费率。"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Optional

from dotenv import load_dotenv

APP_NAME = "自选股决策小工具"
VERSION = "1.1.0"
RULE_VERSION = "v1.0"

ROOT_DIR = Path(__file__).resolve().parents[2]

# 先加载 .env（不覆盖已存在的环境变量）
load_dotenv(ROOT_DIR / ".env")

BENCHMARK_CODE = "000300.SH"
BENCHMARK_NAME = "沪深300"

DEFAULT_LLM_BASE_URL = "https://api.deepseek.com/v1"
DEFAULT_LLM_MODEL = "deepseek-chat"
LLM_TIMEOUT = 60.0

# 模拟交易默认费率（可在 .env 覆盖）
COMMISSION_RATE = 0.00025      # 佣金 万2.5
MIN_COMMISSION = 5.0           # 最低佣金 5 元
STAMP_DUTY_RATE = 0.0005       # 印花税 万5，仅卖出
TRANSFER_FEE_RATE = 0.00001    # 过户费 十万分之一，双向


def get_data_dir() -> Path:
    base = os.environ.get("ASTOCK_DATA_DIR")
    d = Path(base) if base else ROOT_DIR / "data"
    d.mkdir(parents=True, exist_ok=True)
    return d


def get_db_path() -> Path:
    env = os.environ.get("ASTOCK_DB_PATH")
    if env:
        p = Path(env)
        p.parent.mkdir(parents=True, exist_ok=True)
        return p
    return get_data_dir() / "astock.db"


def _llm_file() -> Path:
    return get_data_dir() / "llm.json"


def get_llm_config() -> dict:
    """读取 LLM 配置：环境变量为底，data/llm.json 覆盖（页面保存）。"""
    cfg = {
        "api_key": os.environ.get("LLM_API_KEY") or os.environ.get("DEEPSEEK_API_KEY") or "",
        "base_url": os.environ.get("LLM_BASE_URL") or DEFAULT_LLM_BASE_URL,
        "model": os.environ.get("LLM_MODEL") or DEFAULT_LLM_MODEL,
    }
    f = _llm_file()
    if f.exists():
        try:
            saved = json.loads(f.read_text(encoding="utf-8"))
            if isinstance(saved, dict):
                for k in ("api_key", "base_url", "model"):
                    if saved.get(k):
                        cfg[k] = saved[k]
        except Exception:
            pass
    return cfg


def save_llm_config(api_key: Optional[str] = None, base_url: Optional[str] = None, model: Optional[str] = None) -> dict:
    """保存 LLM 配置到 data/llm.json；仅当字段非空时覆盖。"""
    current = get_llm_config()
    if api_key is not None:
        current["api_key"] = api_key.strip()
    if base_url:
        current["base_url"] = base_url.strip()
    if model:
        current["model"] = model.strip()
    f = _llm_file()
    f.write_text(json.dumps(current, ensure_ascii=False, indent=2), encoding="utf-8")
    return get_llm_config()


def clear_llm_api_key() -> None:
    f = _llm_file()
    if f.exists():
        try:
            saved = json.loads(f.read_text(encoding="utf-8"))
            saved["api_key"] = ""
            f.write_text(json.dumps(saved, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            f.unlink(missing_ok=True)


def llm_enabled() -> bool:
    return bool(get_llm_config().get("api_key"))


def llm_public_config() -> dict:
    cfg = get_llm_config()
    key = cfg.get("api_key") or ""
    masked = ""
    if key:
        masked = key[:4] + "…" + key[-4:] if len(key) > 8 else "已配置"
    return {
        "configured": bool(key),
        "api_key_masked": masked,
        "base_url": cfg.get("base_url", ""),
        "model": cfg.get("model", ""),
    }
