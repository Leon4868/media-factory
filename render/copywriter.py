"""可插拔文案生成器：默认规则模板（0 成本）；config/环境变量有 Gemini key 时可选用，失败自动降级。

接口：
    cw.generate(ctx) -> dict(title_en,title_zh,desc_en,desc_zh,tags_en,tags_zh,hook_en,hook_zh,
                             narration_en,narration_zh)
    cw.translate(texts, target_lang, src_lang=None) -> list[str] | None   (None = 无法翻译，调用方不翻译)
ctx: dict(title, author, source_url, route, track, target_lang, duration, ai_generated, transcript)
"""
from __future__ import annotations

import json
import logging
import os
import random
import re

from .subtitles import is_cjk

log = logging.getLogger("render.copywriter")

KEYS = ["title_en", "title_zh", "desc_en", "desc_zh", "tags_en", "tags_zh",
        "hook_en", "hook_zh", "narration_en", "narration_zh"]

HOOKS_EN = ["Wait for the ending!", "You won't believe this", "99% of people never saw this",
            "This changes everything", "Watch until the end", "Nobody expected this"]
HOOKS_ZH = ["看到最后你会惊了", "这一幕太离谱了！", "99%的人都没见过", "千万别划走！", "太震撼了！", "结局反转了"]
BASE_TAGS_EN = ["shorts", "viral", "trending", "mustwatch", "amazing"]
BASE_TAGS_ZH = ["热门", "爆款", "必看", "涨知识", "震撼"]


def _clean_tag(s: str) -> str:
    return re.sub(r"[^\w\u3400-\u9fff]", "", s)


class Copywriter:
    name = "base"

    def generate(self, ctx: dict, rng: random.Random) -> dict:  # pragma: no cover
        raise NotImplementedError

    def translate(self, texts: list[str], target_lang: str, src_lang: str | None = None) -> list[str] | None:
        return None


class RuleCopywriter(Copywriter):
    """规则模板降级：无需网络。无法真正翻译，另一语言侧使用通用模板文案。"""
    name = "rule"

    def generate(self, ctx: dict, rng: random.Random) -> dict:
        title = (ctx.get("title") or "").strip()
        author = (ctx.get("author") or "").strip()
        ai = bool(ctx.get("ai_generated"))
        src_zh = is_cjk(title)
        hook_en, hook_zh = rng.choice(HOOKS_EN), rng.choice(HOOKS_ZH)

        if title and src_zh and len(title) <= 16:
            hook_zh = title
        if title and not src_zh and len(title) <= 30:
            hook_en = title
        if ai and not title:
            hook_en, hook_zh = "AI made this?!", "这是AI做的？！"

        title_zh = title[:40] if (title and src_zh) else f"【必看】{hook_zh}"
        title_en = title[:95] if (title and not src_zh) else hook_en
        if ai:
            title_en = (title_en if title else "Jaw-dropping AI spectacle") + " | AI"
            title_zh = (title_zh if title and src_zh else "AI生成的视觉奇观，太震撼了") + "｜AI"

        words = [w for w in re.findall(r"[A-Za-z]{4,}", title)][:4]
        zh_parts = [p for p in re.split(r"[\s，。！？、,.!?：:｜|【】\[\]]+", title) if is_cjk(p) and 2 <= len(p) <= 8][:3]
        tags_en = list(dict.fromkeys([_clean_tag(w).lower() for w in words] + BASE_TAGS_EN + (["aiart", "veo"] if ai else [])))[:8]
        tags_zh = list(dict.fromkeys([_clean_tag(w) for w in zh_parts] + BASE_TAGS_ZH + (["AI生成", "AI视频"] if ai else [])))[:8]

        credit_en = f"\nSource: {author}" if author and not ai else ""
        credit_zh = f"\n来源：{author}" if author and not ai else ""
        ai_en = "\n(AI-generated content)" if ai else ""
        ai_zh = "\n（本视频由AI生成）" if ai else ""
        desc_en = (f"{title_en}\n\nFollow for more!{credit_en}{ai_en}\n"
                   + " ".join("#" + t for t in tags_en))
        desc_zh = (f"{title_zh}\n\n关注我，每天更新！{credit_zh}{ai_zh}\n"
                   + " ".join("#" + t for t in tags_zh))
        return {
            "title_en": title_en, "title_zh": title_zh, "desc_en": desc_en, "desc_zh": desc_zh,
            "tags_en": tags_en, "tags_zh": tags_zh, "hook_en": hook_en, "hook_zh": hook_zh,
            "narration_en": [hook_en, "Stay with me, it gets better.", "Follow for more!"],
            "narration_zh": [hook_zh, "后面更精彩，别走开。", "关注我看更多！"],
        }


class GeminiCopywriter(Copywriter):
    """Gemini REST（无需额外 SDK）。任何失败都回退到规则模板，不抛异常。"""
    name = "gemini"

    def __init__(self, api_key: str, model: str = "gemini-2.0-flash", timeout: int = 30,
                 fallback: Copywriter | None = None):
        self.api_key, self.model, self.timeout = api_key, model, timeout
        self.fallback = fallback or RuleCopywriter()

    def _call(self, prompt: str) -> str:
        import requests
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{self.model}:generateContent"
        r = requests.post(url, params={"key": self.api_key}, timeout=self.timeout, json={
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"responseMimeType": "application/json", "temperature": 0.8},
        })
        r.raise_for_status()
        return r.json()["candidates"][0]["content"]["parts"][0]["text"]

    def generate(self, ctx: dict, rng: random.Random) -> dict:
        base = self.fallback.generate(ctx, rng)
        try:
            prompt = (
                "你是短视频爆款文案专家。根据下面的视频信息，输出 JSON（只输出 JSON），键为："
                f"{', '.join(KEYS)}。其中 hook_* 为不超过 18 字/ 8 个英文词的开头大字报；"
                "title_* 为平台标题（英文<=90字符，中文<=30字）；desc_* 为简介（含话题标签）；"
                "tags_* 为 5-8 个不带#的标签数组；narration_* 为 3 句以内的口播解说数组。"
                "英文面向 YouTube Shorts 观众，中文面向抖音/小红书观众，语气自然，不夸大不虚假。\n"
                f"视频信息：{json.dumps({k: ctx.get(k) for k in ('title', 'author', 'route', 'track', 'ai_generated', 'transcript')}, ensure_ascii=False)[:3000]}")
            data = json.loads(self._call(prompt))
            if isinstance(data, list) and data:
                data = data[0]
            out = dict(base)
            for k in KEYS:
                v = data.get(k)
                if v and type(v) is type(base[k]):
                    out[k] = v
            return out
        except Exception as e:  # noqa: BLE001
            log.warning("Gemini 文案失败，降级为规则模板: %s", e)
            return base

    def translate(self, texts: list[str], target_lang: str, src_lang: str | None = None) -> list[str] | None:
        if not texts:
            return []
        try:
            lang = {"en": "English", "zh": "简体中文"}.get(target_lang, target_lang)
            prompt = (f"把下面 JSON 数组中的每句话翻译成{lang}，口语化、简短，保持顺序与条数一致，"
                      f"只输出同样长度的 JSON 字符串数组。\n{json.dumps(texts, ensure_ascii=False)}")
            data = json.loads(self._call(prompt))
            if isinstance(data, list) and len(data) == len(texts):
                return [str(x) for x in data]
        except Exception as e:  # noqa: BLE001
            log.warning("Gemini 翻译失败，降级为不翻译: %s", e)
        return None


def get_copywriter(cfg: dict) -> Copywriter:
    c = cfg.get("copywriter", {})
    provider = c.get("provider", "auto")
    g = c.get("gemini", {}) or {}
    key = g.get("api_key") or os.environ.get("GEMINI_API_KEY")
    if provider in ("auto", "gemini") and key:
        return GeminiCopywriter(key, g.get("model", "gemini-2.0-flash"), int(g.get("timeout_sec", 30)))
    if provider == "gemini" and not key:
        log.warning("copywriter.provider=gemini 但未配置 api_key，降级为规则模板")
    return RuleCopywriter()
