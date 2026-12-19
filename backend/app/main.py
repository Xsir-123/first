# -*- coding: utf-8 -*-
"""FastAPI 入口：挂载 API 与 Vue 构建产物（frontend/dist）。"""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import JSONResponse

from .config import APP_NAME, ROOT_DIR, VERSION, get_data_dir
from .db import init_db

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")


@asynccontextmanager
async def lifespan(app: FastAPI):
    get_data_dir()
    init_db()
    yield


app = FastAPI(title=APP_NAME, version=VERSION, lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173", "http://localhost:8000", "http://127.0.0.1:8000"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

@app.middleware("http")
async def no_cache_app_shell(request: Request, call_next):
    """前端入口/脚本/样式不缓存，避免更新后浏览器继续用旧 app.js。"""
    response = await call_next(request)
    path = request.url.path
    if not path.startswith("/api") and not path.startswith("/vendor/"):
        if path == "/" or path.endswith((".html", ".js", ".css")):
            response.headers["Cache-Control"] = "no-store, max-age=0"
    return response


from .api import router  # noqa: E402

app.include_router(router, prefix="/api")

DIST = ROOT_DIR / "frontend" / "dist"
if DIST.exists() and (DIST / "index.html").exists():
    app.mount("/", StaticFiles(directory=str(DIST), html=True), name="frontend")
else:
    @app.get("/")
    def root():
        return JSONResponse({
            "name": APP_NAME, "version": VERSION,
            "message": "前端尚未构建：cd frontend && npm install && npm run build；API 文档见 /docs",
        })
