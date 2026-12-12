import json
import re
import time
import os
from pathlib import Path

import pytest

from trackA.engine import generate_pack, load_niches, render, build_idea, ROLES_BY_COUNT
import random

DOC = load_niches()
CJK = re.compile(r"[\u4e00-\u9fff]")


def test_niche_count_and_required_fields():
    assert 8 <= len(DOC["niches"]) <= 12
    need = ["name_zh", "name_en", "hook_formulas", "visual_elements", "camera_language", "prompt_template",
            "consistency_tips", "title_templates", "risks", "bgm", "tags_en", "tags_zh", "lexicon", "prefix",
            "cameras", "beats", "sfx", "desc_templates", "unique_on"]
    for nid, n in DOC["niches"].items():
        for k in need:
            assert n.get(k), f"{nid} 缺少 {k}"
        assert len(n["title_templates"]["en"]) >= 3 and len(n["title_templates"]["zh"]) >= 3
        for role in ROLES_BY_COUNT[5]:
            assert n["cameras"][role] and n["beats"][role], f"{nid} 缺少角色 {role}"
        assert "9:16" in n["prompt_template"]
        for k in n["unique_on"]:
            assert len(n["lexicon"][k]) >= 4


def test_all_combinations_render_cleanly():
    """遍历每个 niche 的每个主体×场景组合与每个镜头数，确保无未解析占位符、无异常。"""
    for nid, n in DOC["niches"].items():
        keys = n["unique_on"]
        import itertools
        for combo in itertools.product(*[range(len(n["lexicon"][k])) for k in keys]):
            for shots in (3, 4, 5):
                rng = random.Random(f"{nid}{combo}{shots}")
                used = set()
                # 通过限定 used 之外的唯一组合来强制命中该 combo
                all_c = set(itertools.product(*[range(len(n["lexicon"][k])) for k in keys]))
                used |= all_c - {combo}
                idea = build_idea(n, DOC["defaults"], 1, shots, rng, used)
                assert len(idea["shots"]) == shots
                texts = [s["prompt"] for s in idea["shots"]] + [idea["title_en"], idea["title_zh"], idea["desc_en"], idea["desc_zh"]]
                for t in texts:
                    assert "{" not in t and "}" not in t, (nid, t)
                for s in idea["shots"]:
                    p = s["prompt"]
                    assert "9:16" in p and "Audio:" in p and "8 seconds" in p
                    assert not CJK.search(p), "prompt 必须是纯英文"
                    assert p.startswith(p[0].upper())
                assert CJK.search(idea["title_zh"]) and not CJK.search(idea["title_en"])
                for t in (idea["title_en"], idea["title_zh"]):
                    assert "$" not in t and "`" not in t


def test_prefix_consistent_within_idea():
    pack = generate_pack(DOC, "mix", 12, 5, "t")
    for idea in pack["ideas"]:
        assert len(idea["shots"]) in (3, 4, 5)
        for s in idea["shots"]:
            assert idea["prefix"] in s["prompt"], "每个镜头必须含完全相同的一致性前缀"


def test_seed_reproducible_and_different():
    a = generate_pack(DOC, "mix", 8, 42, "t")
    b = generate_pack(DOC, "mix", 8, 42, "t")
    c = generate_pack(DOC, "mix", 8, 43, "t")
    strip = lambda p: [(i["niche"], [s["prompt"] for s in i["shots"]], i["title_en"], i["title_zh"]) for i in p["ideas"]]
    assert strip(a) == strip(b)
    assert strip(a) != strip(c)


def test_single_niche_unique_subjects():
    pack = generate_pack(DOC, "cozy_pets", 20, 1, "t", shots=4)
    keys = {(i["prefix"]) for i in pack["ideas"]}
    assert len(keys) == 20, "组合数足够时，同批次 idea 的前缀不应重复"
    assert all(len(i["shots"]) == 4 for i in pack["ideas"])
    assert not pack["warnings"]


def test_niche_resolution_by_zh_and_prefix():
    assert generate_pack(DOC, "治愈猫狗", 1, 1, "t")["ideas"][0]["niche"] == "cozy_pets"
    assert generate_pack(DOC, "deep", 1, 1, "t")["ideas"][0]["niche"] == "deep_sea_giants"
    with pytest.raises(KeyError):
        generate_pack(DOC, "nonexistent", 1, 1, "t")


def test_seed_bias_picks_matching_subject():
    seeds = [{"id": "x", "title": "giant jellyfish", "text": "giant jellyfish drifting", "url": "", "source": "reddit"}]
    pack = generate_pack(DOC, "deep_sea_giants", 1, 3, "t", seeds=seeds)
    assert "jellyfish" in pack["ideas"][0]["prefix"].lower()
    assert pack["ideas"][0]["inspiration"]["title"] == "giant jellyfish"


def test_auto_niche_with_seed():
    seeds = [{"id": "x", "title": "cute capybara barista", "text": "cute capybara barista pours coffee", "url": "", "source": "reddit"}]
    pack = generate_pack(DOC, "auto", 1, 3, "t", seeds=seeds)
    assert pack["ideas"][0]["niche"] == "animal_workers"


def test_gemini_fallback_on_failure():
    def boom(niche, n, n_shots, seeds):
        raise RuntimeError("429 quota")
    pack = generate_pack(DOC, "cozy_pets", 3, 1, "t", llm=boom)
    assert pack["mode"] == "template" and len(pack["ideas"]) == 3
    assert any("降级" in w for w in pack["warnings"])


def test_gemini_success_and_partial():
    from trackA.llm import make_gemini_llm

    def fake_generate(prompt):
        item = {"title_en": "A", "title_zh": "甲", "desc_en": "d", "desc_zh": "述", "tags_en": ["#x"], "tags_zh": ["y"],
                "bgm": "piano", "prefix": "P",
                "shots": [{"role": "hook", "prompt": "P. " + "x" * 60},
                          {"role": "twist", "prompt": "P. " + "y" * 60},
                          {"role": "payoff", "prompt": "P. " + "z" * 60}]}
        return json.dumps([item, item])  # 只回 2 个，请求 3 个 -> 第 3 个用模板补齐

    llm = make_gemini_llm("k", generate=fake_generate, sleep=0)
    pack = generate_pack(DOC, "cozy_pets", 3, 1, "t", llm=llm)
    assert pack["mode"] == "mixed"
    assert [i["source"] for i in pack["ideas"]] == ["gemini", "gemini", "template"]
    g = pack["ideas"][0]
    assert g["tags_en"] == ["x"] and all("9:16" in s["prompt"] for s in g["shots"])
    assert g["shots"][0]["file"] == "idea_01_shot_1.mp4"


def test_render_errors_on_missing_slot():
    with pytest.raises(KeyError):
        render("{nope}", {})
    with pytest.raises(KeyError):
        render("{a.b}", {"a": {"en": "x"}})
