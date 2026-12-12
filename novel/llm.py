"""轻量 Gemini 文本调用器：自动复用 render/config.yaml 里的免费 key，支持离线降级。"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

import requests
import yaml

REPO_DIR = Path(__file__).resolve().parent.parent


def load_gemini_settings() -> tuple[str | None, str, int]:
    """依次从环境变量 GEMINI_API_KEY、render/config.yaml、trackA/config.yaml 读取 key 与模型。"""
    key = os.environ.get("GEMINI_API_KEY") or None
    model = "gemini-flash-lite-latest"
    timeout = 60
    render_cfg = REPO_DIR / "render" / "config.yaml"
    if render_cfg.is_file():
        data = yaml.safe_load(render_cfg.read_text(encoding="utf-8")) or {}
        g = (data.get("copywriter") or {}).get("gemini") or {}
        key = key or g.get("api_key")
        if g.get("model"):
            model = str(g["model"])
        if g.get("timeout_sec"):
            timeout = int(g["timeout_sec"])
    if not key:
        ta_cfg = REPO_DIR / "trackA" / "config.yaml"
        if ta_cfg.is_file():
            data = yaml.safe_load(ta_cfg.read_text(encoding="utf-8")) or {}
            key = data.get("GEMINI_API_KEY") or None
            if data.get("gemini_model"):
                model = str(data["gemini_model"])
    return key, model, timeout


def call_gemini(prompt: str, *, json_mode: bool = False, api_key: str | None = None,
                model: str | None = None, timeout: int | None = None,
                min_chars: int = 0) -> str | None:
    """调用 Gemini REST API；未配置 key 或失败返回 None，由调用方降级。"""
    k, m, t = load_gemini_settings()
    api_key = api_key or k
    model = model or m
    timeout = timeout or t
    if not api_key:
        return None
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    gen_cfg: dict[str, Any] = {"temperature": 0.8}
    if json_mode:
        gen_cfg["responseMimeType"] = "application/json"
    body = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": gen_cfg,
    }
    last_err: Exception | None = None
    for attempt in range(3):
        try:
            r = requests.post(url, headers={"x-goog-api-key": api_key}, json=body, timeout=timeout)
            if r.status_code in (429, 500, 502, 503, 504) and attempt < 2:
                import time
                time.sleep(2 * (attempt + 1))
                continue
            r.raise_for_status()
            data = r.json()
            cand = (data.get("candidates") or [{}])[0]
            parts = (cand.get("content") or {}).get("parts") or []
            text = "".join(
                p.get("text", "") for p in parts
                if isinstance(p, dict) and not p.get("thought")
            ).strip()
            finish = cand.get("finishReason")
            if not text or (finish and finish != "STOP") or (min_chars > 0 and len(text) < min_chars):
                raise ValueError(f"Gemini 输出不完整 (finishReason={finish}, len={len(text)})")
            return text
        except Exception as e:  # noqa: BLE001
            last_err = e
            if attempt < 2:
                import time
                time.sleep(2 * (attempt + 1))
    print(f"[novel.llm] Gemini 调用失败，已降级为离线模板: {last_err}")
    return None


def parse_json_loose(text: str | None) -> Any | None:
    """容错解析大模型返回的 JSON（兼容 ```json 代码块包裹）。"""
    if not text:
        return None
    s = text.strip()
    m = re.search(r"```(?:json)?\s*(.*?)```", s, flags=re.S | re.I)
    if m:
        s = m.group(1).strip()
    try:
        return json.loads(s)
    except json.JSONDecodeError:
        return None
