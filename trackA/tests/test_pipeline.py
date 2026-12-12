import json
import os
import time
from pathlib import Path

import pytest

from trackA.engine import generate_pack, load_niches
from trackA.handoff import handoff, render_available
from trackA.ingest import ingest
from trackA.pack import load_pack, write_pack, parse_markdown, pack_to_markdown
from trackA.paths import clips_dir, prompts_dir

DOC = load_niches()


@pytest.fixture
def env(tmp_path):
    ws = tmp_path / "ws"
    dl = tmp_path / "dl"
    dl.mkdir()
    pack = generate_pack(DOC, "cozy_pets", 3, 11, "b1", shots=3)
    write_pack(pack, prompts_dir(ws) / "b1.md")
    return ws, dl


def touch(p: Path, t: float | None = None):
    p.write_bytes(b"")
    if t:
        os.utime(p, (t, t))
    return p


def test_markdown_roundtrip_equals_json():
    pack = generate_pack(DOC, "mix", 6, 9, "rt")
    parsed = parse_markdown(pack_to_markdown(pack))
    assert parsed["batch"] == "rt" and len(parsed["ideas"]) == 6
    for a, b in zip(pack["ideas"], parsed["ideas"]):
        assert a["id"] == b["id"] and a["title_zh"] == b["title_zh"] and a["tags_en"] == b["tags_en"]
        assert [s["prompt"] for s in a["shots"]] == [s["prompt"] for s in b["shots"]]


def test_load_pack_falls_back_to_md(env):
    ws, _ = env
    (prompts_dir(ws) / "b1.json").unlink()
    assert len(load_pack("b1", ws)["ideas"]) == 3


def test_ingest_by_name_variants(env):
    ws, dl = env
    for n in ("idea_01_shot_1.mp4", "Idea-02-Shot-3 (1).mp4", "idea3_s2.MP4"):
        touch(dl / n)
    r = ingest("b1", dl, ws, fallback=False)
    got = {(a["idea"], a["shot"]) for a in r["actions"]}
    assert got == {("idea_01", 1), ("idea_02", 3), ("idea_03", 2)}
    assert (clips_dir(ws) / "b1" / "idea_02" / "idea_02_shot_3.mp4").exists()
    assert (dl / "idea_01_shot_1.mp4").exists(), "默认复制，不动原文件"


def test_ingest_mtime_fallback_order(env):
    ws, dl = env
    now = time.time()
    # 文件名字典序与时间序相反，验证确实按修改时间排序
    touch(dl / "z_first.mp4", now)
    touch(dl / "a_second.mp4", now + 5)
    r = ingest("b1", dl, ws)
    m = {(a["idea"], a["shot"]): Path(a["src"]).name for a in r["actions"]}
    assert m[("idea_01", 1)] == "z_first.mp4" and m[("idea_01", 2)] == "a_second.mp4"
    assert all(a["method"] == "mtime" for a in r["actions"])


def test_ingest_named_takes_priority_over_fallback(env):
    ws, dl = env
    now = time.time()
    touch(dl / "idea_01_shot_1.mp4", now + 10)
    touch(dl / "random.mp4", now)
    r = ingest("b1", dl, ws)
    m = {(a["idea"], a["shot"]): (Path(a["src"]).name, a["method"]) for a in r["actions"]}
    assert m[("idea_01", 1)] == ("idea_01_shot_1.mp4", "name")
    assert m[("idea_01", 2)] == ("random.mp4", "mtime")  # shot_1 已被命名占用，兜底从下一个空位开始


def test_ingest_duplicates_keep_latest(env):
    ws, dl = env
    now = time.time()
    touch(dl / "idea_01_shot_1.mp4", now)
    touch(dl / "idea_01_shot_1 (1).mp4", now + 3)
    r = ingest("b1", dl, ws, fallback=False)
    assert len(r["actions"]) == 1 and "(1)" in r["actions"][0]["src"]
    assert len(r["duplicates"]) == 1


def test_ingest_incremental_and_skip_existing(env):
    ws, dl = env
    now = time.time()
    touch(dl / "idea_01_shot_1.mp4", now)
    ingest("b1", dl, ws)
    # 第二天又下载了新片段（乱名），应填入下一个空位而不是覆盖 idea_01_shot_1
    touch(dl / "new.mp4", now + 100)
    (dl / "idea_01_shot_1.mp4").unlink()
    r = ingest("b1", dl, ws)
    assert [(a["idea"], a["shot"]) for a in r["actions"]] == [("idea_01", 2)]
    plan = json.loads((clips_dir(ws) / "b1" / "plan.json").read_text(encoding="utf-8"))
    assert len(plan["ideas"][0]["clips"]) == 2


def test_ingest_dry_run_writes_nothing(env):
    ws, dl = env
    touch(dl / "idea_01_shot_1.mp4")
    r = ingest("b1", dl, ws, dry_run=True)
    assert r["actions"] and not (clips_dir(ws) / "b1").exists()


def test_ingest_move_and_extras(env):
    ws, dl = env
    for i in range(1, 12):  # 3 个 idea * 3 镜头 = 9 个槽位，多出 2 个
        touch(dl / f"f{i:02d}.mp4", time.time() + i)
    (dl / "note.txt").write_text("x")
    r = ingest("b1", dl, ws, move=True)
    assert len(r["actions"]) == 9 and len(r["unmatched_extra"]) == 2
    assert not (dl / "f01.mp4").exists() and (dl / "f10.mp4").exists()
    assert all(i["status"] == "complete" for i in r["plan"]["ideas"])
    assert (clips_dir(ws) / "b1" / "idea_01" / "meta_hint.json").exists()


def test_plan_content(env):
    ws, dl = env
    for n in (1, 2, 3):
        touch(dl / f"idea_02_shot_{n}.mp4")
    ingest("b1", dl, ws)
    plan = json.loads((clips_dir(ws) / "b1" / "plan.json").read_text(encoding="utf-8"))
    i2 = plan["ideas"][1]
    assert i2["status"] == "complete" and i2["job_id"] == "A_b1_idea_02"
    assert [c["shot"] for c in i2["clips"]] == [1, 2, 3]
    assert i2["title_en"] and i2["title_zh"] and i2["tags_en"] and i2["tags_zh"] and i2["bgm"]
    assert plan["ideas"][0]["status"] == "empty"


def test_handoff_dry_run_and_partial(env):
    ws, dl = env
    for n in (1, 2, 3):
        touch(dl / f"idea_01_shot_{n}.mp4")
    touch(dl / "idea_02_shot_1.mp4")
    ingest("b1", dl, ws, fallback=False)
    lines = []
    h = handoff("b1", ws, out=lines.append)
    assert len(h["commands"]) == 1 and not h["executed"]
    c = h["commands"][0]
    assert c[1:4] == ["-m", "render", "concat"]
    assert c[c.index("--track") + 1] == "A" and c[c.index("--route") + 1] == "ai_original"
    assert c[c.index("--job-id") + 1] == "A_b1_idea_01"
    clips = c[c.index("--clips") + 1:c.index("--job-id")]
    assert [Path(x).name for x in clips] == ["idea_01_shot_1.mp4", "idea_01_shot_2.mp4", "idea_01_shot_3.mp4"]
    assert any("跳过" in l and "idea_02" in l for l in lines)
    assert Path(h["script"]).exists()
    h2 = handoff("b1", ws, allow_partial=True, out=lambda *_: None)
    assert len(h2["commands"]) == 2


def test_handoff_execute_degrades_when_render_missing(env, monkeypatch):
    ws, dl = env
    for n in (1, 2, 3):
        touch(dl / f"idea_01_shot_{n}.mp4")
    ingest("b1", dl, ws, fallback=False)
    monkeypatch.setattr("trackA.handoff.render_available", lambda: False)
    lines = []
    h = handoff("b1", ws, execute=True, out=lines.append)
    assert not h["executed"] and any("render 模块尚不可用" in l for l in lines)


def test_handoff_without_plan_errors(env):
    ws, _ = env
    with pytest.raises(FileNotFoundError):
        handoff("b1", ws, out=lambda *_: None)
