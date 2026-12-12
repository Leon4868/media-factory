"""可选 Gemini 构思（google-genai，免费层）。任何失败都由调用方降级为本地模板。"""
from __future__ import annotations

import json
import re
import time
from typing import Any, Callable

from .engine import ROLES_BY_COUNT

CHUNK = 5  # 每次请求的 idea 数，避免超出免费层单次输出/限速


def build_prompt(niche: dict, n: int, n_shots: int | None, seeds: list[dict]) -> str:
    seed_txt = ""
    if seeds:
        seed_txt = "Inspiration seeds (adapt the concept, do NOT copy; avoid any brands/IP/celebrities):\n" + "\n".join(
            f"- {s['title']} {s['text'][:200]}" for s in seeds[:n]) + "\n"
    shots_txt = f"exactly {n_shots}" if n_shots else "between 3 and 5"
    roles = ", ".join(ROLES_BY_COUNT[n_shots or 4])
    return f"""You are a short-video creative director producing prompts for Google Veo (vertical 9:16, 8 seconds, native audio).
Niche: {niche['name_en']} / {niche['name_zh']}
Hook formulas: {json.dumps(niche['hook_formulas'], ensure_ascii=False)}
Visual elements: {json.dumps(niche['visual_elements'], ensure_ascii=False)}
Camera language: {json.dumps(niche['camera_language'], ensure_ascii=False)}
Prompt template example: {niche['prompt_template']}
Consistency tips: {json.dumps(niche['consistency_tips'], ensure_ascii=False)}
{seed_txt}
Create {n} DIFFERENT ideas. Each idea has {shots_txt} shots (suggested roles in order: {roles}).
Rules: every shot prompt in an idea MUST start with the identical character/scene description prefix (put it in "prefix" and
repeat it verbatim at the start of each shot prompt). Each shot prompt is English, one paragraph, includes camera move, lighting,
material and an "Audio:" description, ends with "Vertical 9:16, 8 seconds, one continuous shot, no on-screen text, no watermark."
No faces of real people, no brands, no copyrighted characters, no dialogue.
Return ONLY a JSON array. Each item: {{"title_en": str, "title_zh": str, "desc_en": str, "desc_zh": str,
"tags_en": [str], "tags_zh": [str], "bgm": str, "prefix": str, "shots": [{{"role": str, "prompt": str}}]}}"""


def _parse(text: str) -> list[dict]:
    text = text.strip()
    m = re.search(r"\[.*\]", text, re.S)
    data = json.loads(m.group(0) if m else text)
    if not isinstance(data, list):
        raise ValueError("Gemini 返回不是 JSON 数组")
    return data


def _validate(idea: dict, n_shots: int | None) -> dict:
    shots = idea.get("shots")
    if not isinstance(shots, list) or not 3 <= len(shots) <= 5:
        raise ValueError("镜头数需为 3~5")
    if n_shots and len(shots) != n_shots:
        raise ValueError(f"镜头数应为 {n_shots}")
    for s in shots:
        if not isinstance(s, dict) or len(str(s.get("prompt", ""))) < 40:
            raise ValueError("镜头 prompt 缺失或过短")
    for k in ("title_en", "title_zh"):
        if not idea.get(k):
            raise ValueError(f"缺少 {k}")
    return idea


def make_gemini_llm(api_key: str, model: str = "gemini-2.5-flash",
                    generate: Callable[[str], str] | None = None,
                    sleep: float = 4.0) -> Callable[..., list[dict[str, Any]]]:
    """返回 llm(niche, n, n_shots, seeds) 回调。generate 可注入（测试用）；默认调用 google-genai。"""
    if generate is None:
        from google import genai  # 未安装会抛 ImportError，由调用方降级

        client = genai.Client(api_key=api_key)

        def generate(prompt: str) -> str:  # type: ignore[misc]
            resp = client.models.generate_content(
                model=model, contents=prompt,
                config={"response_mime_type": "application/json", "temperature": 1.0})
            return resp.text

    def llm(niche: dict, n: int, n_shots: int | None, seeds: list[dict]) -> list[dict]:
        out: list[dict] = []
        for start in range(0, n, CHUNK):
            m = min(CHUNK, n - start)
            if start:
                time.sleep(sleep)  # 免费层有每分钟请求限制，主动放慢
            raw = generate(build_prompt(niche, m, n_shots, seeds[start:start + m]))
            items = _parse(raw)
            good = []
            for it in items[:m]:
                try:
                    good.append(_validate(it, n_shots))
                except ValueError:
                    break  # 剩余位置由模板补齐
            out.extend(good)
            if len(good) < m:
                break
        if not out:
            raise ValueError("Gemini 未返回可用 idea")
        return out

    return llm
