"""本地模板组合引擎：词库 + 随机组合 + seed 可复现（0 成本）。"""
from __future__ import annotations

import itertools
import random
import re
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

from .paths import NICHES_FILE

ROLES_BY_COUNT = {
    3: ["hook", "twist", "payoff"],
    4: ["hook", "build", "twist", "payoff"],
    5: ["hook", "build", "escalate", "twist", "payoff"],
}

_TOKEN = re.compile(r"\{(\w+)(?:\.(\w+))?\}")
_STOP = {"the", "and", "with", "for", "this", "that", "from", "into", "your", "you", "are", "was",
         "his", "her", "its", "has", "have", "but", "not", "all", "one", "who"}


# ----------------------------------------------------------------- 词库加载
def load_niches(path: Path | None = None) -> dict[str, Any]:
    """返回 {"defaults": {...}, "niches": {id: niche}}。"""
    doc = yaml.safe_load(Path(path or NICHES_FILE).read_text(encoding="utf-8"))
    return {"defaults": doc.get("defaults", {}), "niches": {n["id"]: n for n in doc["niches"]}}


def resolve_niche_id(niches: dict[str, Any], name: str) -> str:
    """支持 id / 英文名 / 中文名 / 前缀的宽松匹配。"""
    key = name.strip().lower()
    for nid, n in niches.items():
        if key in (nid.lower(), n.get("name_en", "").lower(), n.get("name_zh", "")):
            return nid
    cands = [nid for nid in niches if nid.lower().startswith(key)]
    if len(cands) == 1:
        return cands[0]
    raise KeyError(f"未知 niche: {name}（可用: {', '.join(niches)}，或 mix / auto）")


# ----------------------------------------------------------------- 模板渲染
def render(tpl: str, slots: dict[str, Any], lang: str = "en") -> str:
    """{slot} 取当前语言值；{slot.key} 取词条附加字段。缺失即抛 KeyError（测试会捕获）。"""

    def rep(m: re.Match) -> str:
        key, attr = m.group(1), m.group(2)
        val = slots[key]
        if isinstance(val, dict):
            if attr is None:
                return str(val.get(lang) or val["en"])
            if attr in val:
                return str(val[attr])
            if attr == "name" and lang == "zh":
                return str(val.get("zh") or val["en"])
            raise KeyError(f"槽位 {key} 没有字段 {attr}")
        if attr is not None:
            raise KeyError(f"槽位 {key} 不是词条，不能取 .{attr}")
        return str(val)

    return _TOKEN.sub(rep, tpl)


def _cap(s: str) -> str:
    s = s.strip()
    return s[:1].upper() + s[1:] if s else s


def _clean(s: str) -> str:
    return s.strip().rstrip(".,;: ")


# ----------------------------------------------------------------- 关键词打分（灵感种子偏置）
def tokens(text: str) -> set[str]:
    t = text.lower()
    out = {w for w in re.findall(r"[a-z]{3,}", t) if w not in _STOP}
    for seg in re.findall(r"[\u4e00-\u9fff]+", t):
        out.update(seg[i:i + 2] for i in range(len(seg) - 1))
    return out


def _entry_text(v: Any) -> str:
    if isinstance(v, dict):
        return " ".join(str(x) for x in v.values())
    return str(v)


def niche_score(niche: dict, seed_text: str) -> int:
    st = tokens(seed_text)
    if not st:
        return 0
    pool = " ".join(niche.get("keywords", [])) + " " + niche.get("name_en", "") + " " + niche.get("name_zh", "")
    for key in ("subject", "setting"):
        pool += " " + " ".join(_entry_text(e) for e in niche["lexicon"].get(key, []))
    return len(st & tokens(pool))


# ----------------------------------------------------------------- 单个 idea
def _pick_combo(niche: dict, used: set, rng: random.Random, seed_text: str = "") -> dict[str, int]:
    lex = niche["lexicon"]
    keys = niche.get("unique_on") or list(lex)[:2]
    combos = list(itertools.product(*[range(len(lex[k])) for k in keys]))
    avail = [c for c in combos if c not in used]
    if not avail:  # 词库组合耗尽：重新开始（此时同一批次会出现重复主体，调用方可从 warnings 看到）
        used.clear()
        avail = combos
    rng.shuffle(avail)
    if seed_text:
        st = tokens(seed_text)

        def score(c):
            txt = " ".join(_entry_text(lex[k][i]) for k, i in zip(keys, c))
            return len(st & tokens(txt))

        best = max(avail, key=score)
    else:
        best = avail[0]
    used.add(best)
    return dict(zip(keys, best))


def build_idea(niche: dict, defaults: dict, idx: int, n_shots: int, rng: random.Random,
               used: set, seed: dict | None = None, width: int = 2) -> dict[str, Any]:
    lex = niche["lexicon"]
    seed_text = (seed or {}).get("text", "")
    fixed = _pick_combo(niche, used, rng, seed_text)
    slots: dict[str, Any] = {}
    for k, pool in lex.items():
        slots[k] = pool[fixed[k]] if k in fixed else rng.choice(pool)

    prefix = _cap(_clean(render(niche["prefix"], slots, "en")))
    light = _clean(slots.get("light", "soft cinematic light"))
    suffix = niche.get("suffix") or defaults.get("suffix", "")
    roles = ROLES_BY_COUNT[n_shots]
    idea_id = f"idea_{idx:0{width}d}"

    shots = []
    for n, role in enumerate(roles, 1):
        camera = _clean(rng.choice(niche["cameras"][role]))
        beat = _cap(_clean(render(rng.choice(niche["beats"][role]), slots, "en")))
        sfx = _clean(rng.choice(niche["sfx"]))
        prompt = f"{camera}. {prefix}. {beat}. Lighting: {light}. Audio: {sfx}. {suffix}".strip()
        shots.append({"n": n, "role": role, "file": f"{idea_id}_shot_{n}.mp4", "prompt": prompt})

    title_en = _cap(render(rng.choice(niche["title_templates"]["en"]), slots, "en"))
    title_zh = render(rng.choice(niche["title_templates"]["zh"]), slots, "zh")
    desc_en = render(rng.choice(niche["desc_templates"]["en"]), slots, "en") + " " + defaults.get("desc_en_suffix", "")
    desc_zh = render(rng.choice(niche["desc_templates"]["zh"]), slots, "zh") + defaults.get("desc_zh_suffix", "")
    tags_en = _dedupe(niche.get("tags_en", []) + defaults.get("generic_tags_en", []))
    tags_zh = _dedupe(niche.get("tags_zh", []) + defaults.get("generic_tags_zh", []))

    return {
        "id": idea_id,
        "niche": niche["id"],
        "source": "template",
        "title_en": title_en,
        "title_zh": title_zh,
        "desc_en": desc_en.strip(),
        "desc_zh": desc_zh.strip(),
        "tags_en": tags_en,
        "tags_zh": tags_zh,
        "bgm": rng.choice(niche["bgm"]),
        "prefix": prefix,
        "inspiration": ({k: seed.get(k) for k in ("id", "title", "url", "source")} if seed else None),
        "shots": shots,
    }


def _dedupe(items: list[str]) -> list[str]:
    seen, out = set(), []
    for i in items:
        if i.lower() not in seen:
            seen.add(i.lower())
            out.append(i)
    return out


# ----------------------------------------------------------------- 批量
def pick_niche_ids(doc: dict, niche_arg: str, count: int, rng: random.Random,
                   seeds: list[dict]) -> list[str]:
    niches = doc["niches"]
    arg = niche_arg.strip().lower()
    ids = list(niches)
    if arg == "mix":
        order: list[str] = []
        while len(order) < count:
            block = ids[:]
            rng.shuffle(block)
            order.extend(block)
        return order[:count]
    if arg == "auto":
        out = []
        for i in range(count):
            if i < len(seeds):
                scored = sorted(ids, key=lambda n: -niche_score(niches[n], seeds[i]["text"]))
                top = scored[0]
                out.append(top if niche_score(niches[top], seeds[i]["text"]) > 0 else rng.choice(ids))
            else:
                out.append(rng.choice(ids))
        return out
    nid = resolve_niche_id(niches, niche_arg)
    return [nid] * count


def generate_pack(doc: dict, niche_arg: str, count: int, seed: int, batch: str,
                  shots: int | None = None, seeds: list[dict] | None = None,
                  llm=None) -> dict[str, Any]:
    """生成整个 prompt 包。llm 是可选的回调：llm(niche, n, n_shots, seeds) -> list[idea]，抛异常则降级模板。"""
    if shots is not None and shots not in ROLES_BY_COUNT:
        raise ValueError("--shots 只能是 3/4/5")
    seeds = seeds or []
    master = random.Random(f"{seed}:master")
    niche_ids = pick_niche_ids(doc, niche_arg, count, master, seeds)
    width = max(2, len(str(count)))
    used_by_niche: dict[str, set] = {}
    warnings: list[str] = []

    # 可选 LLM：按 niche 分组、分块请求；失败的 idea 位置留空，之后用模板补齐
    llm_ideas: dict[int, dict] = {}
    if llm is not None:
        by_niche: dict[str, list[int]] = {}
        for i, nid in enumerate(niche_ids):
            by_niche.setdefault(nid, []).append(i)
        for nid, positions in by_niche.items():
            try:
                got = llm(doc["niches"][nid], len(positions), shots, [seeds[p] for p in positions if p < len(seeds)])
                for pos, idea in zip(positions, got):
                    llm_ideas[pos] = idea
            except Exception as e:  # noqa: BLE001 - 任何失败都降级
                warnings.append(f"Gemini 失败，niche={nid} 降级为模板：{type(e).__name__}: {e}")

    ideas = []
    for i, nid in enumerate(niche_ids):
        idx = i + 1
        niche = doc["niches"][nid]
        rng = random.Random(f"{seed}:{i}")
        n_shots = shots or rng.randint(3, 5)
        sd = seeds[i] if i < len(seeds) else None
        used = used_by_niche.setdefault(nid, set())
        templ = build_idea(niche, doc["defaults"], idx, n_shots, rng, used, sd, width)
        if i in llm_ideas:
            templ = _merge_llm(templ, llm_ideas[i], niche, doc["defaults"], sd)
        ideas.append(templ)

    # 词库组合耗尽提示
    for nid, used in used_by_niche.items():
        total = _combo_total(doc["niches"][nid])
        need = niche_ids.count(nid)
        if need > total:
            warnings.append(f"niche={nid} 词库仅 {total} 种主体组合，本批 {need} 条会有重复主体，建议扩充 lexicon 或使用 Gemini。")

    n_llm = sum(1 for x in ideas if x["source"] == "gemini")
    mode = "gemini" if n_llm == len(ideas) and ideas else ("mixed" if n_llm else "template")
    return {
        "version": 1,
        "batch": batch,
        "niche": niche_arg,
        "seed": seed,
        "mode": mode,
        "aspect": doc["defaults"].get("aspect", "9:16"),
        "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "warnings": warnings,
        "ideas": ideas,
    }


def _combo_total(niche: dict) -> int:
    keys = niche.get("unique_on") or list(niche["lexicon"])[:2]
    n = 1
    for k in keys:
        n *= len(niche["lexicon"][k])
    return n


def _merge_llm(templ: dict, g: dict, niche: dict, defaults: dict, seed: dict | None) -> dict:
    """用 Gemini 产出覆盖模板 idea（缺失字段保留模板值）。镜头数以 Gemini 为准（3~5）。"""
    out = dict(templ)
    idea_id = templ["id"]
    for k in ("title_en", "title_zh", "desc_en", "desc_zh", "bgm", "prefix"):
        if g.get(k):
            out[k] = str(g[k]).strip()
    for k in ("tags_en", "tags_zh"):
        if isinstance(g.get(k), list) and g[k]:
            out[k] = _dedupe([str(t).lstrip("#") for t in g[k]])
    suffix = niche.get("suffix") or defaults.get("suffix", "")
    shots = []
    for n, s in enumerate(g["shots"], 1):
        p = str(s["prompt"]).strip()
        if "9:16" not in p:
            p = f"{p.rstrip('. ')}. {suffix}"
        shots.append({"n": n, "role": str(s.get("role", "")) or ROLES_BY_COUNT[len(g["shots"])][n - 1],
                      "file": f"{idea_id}_shot_{n}.mp4", "prompt": p})
    out["shots"] = shots
    out["source"] = "gemini"
    return out
