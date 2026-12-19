# -*- coding: utf-8 -*-
"""轻量插件系统（一切皆插件，但不推翻现有结构）。

每个插件是 astock/plugins/<目录>/ 下的一个文件夹：
    plugin.json   清单：id/name/version/description/author/license/icon/entry/enabled
    plugin.py     入口：def register(ctx): ...
    ...           插件自己的资产（提示词、配置、数据等）

插件通过 ctx.register_chat_skill(...) 注册 AI 导师技能；
以后要加数据源、因子、页面、任务，只需在 PluginContext / 宿主里扩展对应的 register_* 钩子，
现有模块（providers/rules/llm/paper/knowledge）无需重写。

开关状态存 data/plugins_state.json（本地，不入 Git）。
"""
from __future__ import annotations

import importlib.util
import json
import threading
from pathlib import Path
from typing import Any, Callable, Optional

from .config import ROOT_DIR, get_data_dir

PLUGINS_DIR = ROOT_DIR / "plugins"


class PluginContext:
    def __init__(self, plugin_id: str, plugin_dir: Path):
        self.plugin_id = plugin_id
        self.plugin_dir = plugin_dir
        self.chat_skills: list[dict] = []

    def register_chat_skill(self, *, id: str, name: str, description: str, icon: str = "🤖",
                            tags: Optional[list[str]] = None, system_prompt: str = "",
                            prompt_builder: Optional[Callable[[dict], str]] = None,
                            starter_questions: Optional[list[str]] = None,
                            max_tokens: int = 1600) -> None:
        self.chat_skills.append({
            "id": id, "plugin_id": self.plugin_id, "name": name, "description": description,
            "icon": icon, "tags": tags or [], "system_prompt": system_prompt,
            "prompt_builder": prompt_builder, "starter_questions": starter_questions or [],
            "max_tokens": max_tokens,
        })


class PluginManager:
    def __init__(self):
        self._lock = threading.RLock()
        self._plugins: list[dict] = []
        self._skills: dict[str, dict] = {}
        self._loaded = False

    # ---------- state ----------
    def _state_path(self) -> Path:
        return Path(get_data_dir()) / "plugins_state.json"

    def _read_state(self) -> dict:
        p = self._state_path()
        try:
            return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
        except Exception:
            return {}

    def _write_state(self, state: dict) -> None:
        p = self._state_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")

    # ---------- load ----------
    def load(self, force: bool = False) -> None:
        with self._lock:
            if self._loaded and not force:
                return
            plugins: list[dict] = []
            skills: dict[str, dict] = {}
            state = self._read_state()
            if PLUGINS_DIR.exists():
                for d in sorted(PLUGINS_DIR.iterdir()):
                    mf = d / "plugin.json"
                    if not d.is_dir() or not mf.exists():
                        continue
                    try:
                        manifest = json.loads(mf.read_text(encoding="utf-8"))
                    except Exception as exc:
                        plugins.append({"id": d.name, "name": d.name, "version": "", "description": "",
                                        "enabled": False, "error": f"plugin.json 解析失败: {exc}", "skills": []})
                        continue
                    pid = str(manifest.get("id") or d.name)
                    enabled = bool(state.get(pid, manifest.get("enabled", True)))
                    info = {
                        "id": pid, "name": manifest.get("name", pid), "version": manifest.get("version", ""),
                        "description": manifest.get("description", ""), "author": manifest.get("author", ""),
                        "license": manifest.get("license", ""), "icon": manifest.get("icon", "🧩"),
                        "type": manifest.get("type", "chat_skill"), "source": manifest.get("source", ""),
                        "enabled": enabled, "error": "", "skills": [],
                    }
                    if enabled:
                        entry = d / str(manifest.get("entry", "plugin.py"))
                        try:
                            spec = importlib.util.spec_from_file_location(
                                "astock_plugin_" + "".join(ch if ch.isalnum() else "_" for ch in pid), str(entry))
                            if spec is None or spec.loader is None:
                                raise RuntimeError(f"无法加载入口 {entry.name}")
                            mod = importlib.util.module_from_spec(spec)
                            spec.loader.exec_module(mod)
                            ctx = PluginContext(pid, d)
                            if hasattr(mod, "register"):
                                mod.register(ctx)
                            else:
                                raise RuntimeError("plugin.py 缺少 register(ctx)")
                            for sk in ctx.chat_skills:
                                if sk["id"] in skills:
                                    raise RuntimeError(f"技能 id 冲突: {sk['id']}")
                                skills[sk["id"]] = sk
                                info["skills"].append({k: sk[k] for k in ("id", "name", "description", "icon", "tags", "starter_questions")})
                        except Exception as exc:
                            info["error"] = f"加载失败: {type(exc).__name__}: {exc}"
                    plugins.append(info)
            self._plugins = plugins
            self._skills = skills
            self._loaded = True

    # ---------- queries ----------
    def list_plugins(self) -> list[dict]:
        self.load()
        with self._lock:
            return [{k: v for k, v in p.items()} for p in self._plugins]

    def list_skills(self) -> list[dict]:
        self.load()
        with self._lock:
            return [{k: sk[k] for k in ("id", "plugin_id", "name", "description", "icon", "tags", "starter_questions")}
                    for sk in self._skills.values()]

    def get_skill(self, skill_id: str) -> Optional[dict]:
        self.load()
        with self._lock:
            return self._skills.get(skill_id)

    def set_enabled(self, plugin_id: str, enabled: bool) -> list[dict]:
        with self._lock:
            self.load()
            ids = {p["id"] for p in self._plugins}
            if plugin_id not in ids:
                raise KeyError(plugin_id)
            state = self._read_state()
            state[plugin_id] = bool(enabled)
            self._write_state(state)
            self.load(force=True)
            return self.list_plugins()


manager = PluginManager()
