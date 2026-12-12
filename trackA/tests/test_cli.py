import json
import shutil
import subprocess
from pathlib import Path

import pytest

from trackA import cli
from trackA.paths import PKG_DIR
from trackA.seeds import load_seeds


def test_selftest_passes(capsys):
    assert cli.main(["selftest"]) == 0
    assert "自测全部通过" in capsys.readouterr().out


def test_cli_gen_end_to_end(tmp_path, capsys):
    ws = tmp_path / "ws"
    out = tmp_path / "out" / "demo.md"
    rc = cli.main(["--workspace", str(ws), "gen", "--niche", "micro_asmr", "--count", "5", "--seed", "3",
                   "--out", str(out), "--llm", "off"])
    assert rc == 0
    assert out.exists() and out.with_suffix(".json").exists() and (tmp_path / "out" / "demo_helper.html").exists()
    pack = json.loads(out.with_suffix(".json").read_text(encoding="utf-8"))
    assert pack["batch"] == "demo" and len(pack["ideas"]) == 5 and pack["seed"] == 3
    html = (tmp_path / "out" / "demo_helper.html").read_text(encoding="utf-8")
    assert "/*__EMBEDDED_PACK__*/" not in html and pack["ideas"][0]["title_en"] in html


def test_cli_unknown_niche_returns_error(tmp_path, capsys):
    rc = cli.main(["--workspace", str(tmp_path), "gen", "--niche", "zzz", "--out", str(tmp_path / "a.md")])
    assert rc == 2


def test_from_candidates(tmp_path):
    ws = tmp_path / "ws"
    cands = ws / "01_inbox" / "candidates.json"
    cands.parent.mkdir(parents=True)
    cands.write_text(json.dumps([
        {"id": "r1", "source": "reddit", "url": "https://reddit.com/r/aivideo/x", "title": "Tiny capybara chef", "selected": True, "route": "overseas_to_cn", "score": 1},
        {"id": "r2", "source": "reddit", "url": "https://reddit.com/r/funny/x", "title": "meme", "selected": True, "route": "overseas_to_cn"},
        {"id": "r3", "source": "youtube", "url": "u", "title": "deep sea giant squid", "route": "track_a_inspiration", "score": 9, "description": "huge"},
        {"id": "r4", "source": "reddit", "url": "https://reddit.com/r/aivideo/y", "title": "unselected", "selected": False, "route": "cn_to_overseas"},
    ]), encoding="utf-8")
    seeds = load_seeds(cands)
    assert [s["id"] for s in seeds] == ["r1", "r3"]  # 已勾选优先；r2 非 aivideo，r4 未勾选
    out = tmp_path / "c.md"
    assert cli.main(["--workspace", str(ws), "gen", "--niche", "auto", "--count", "3", "--seed", "2",
                     "--out", str(out), "--from-candidates", "--llm", "off"]) == 0
    pack = json.loads(out.with_suffix(".json").read_text(encoding="utf-8"))
    assert pack["ideas"][0]["niche"] == "animal_workers" and pack["ideas"][0]["inspiration"]["id"] == "r1"
    assert pack["ideas"][1]["niche"] == "deep_sea_giants"
    assert pack["ideas"][2]["inspiration"] is None


@pytest.mark.skipif(shutil.which("node") is None, reason="需要 node 校验 HTML 内 JS 解析器")
def test_html_js_markdown_parser_matches_python(tmp_path):
    """用 node 执行 helper 页面里的 parseMarkdown，与 Python 解析结果对比，保证两端格式一致。"""
    from trackA.engine import generate_pack, load_niches
    from trackA.pack import pack_to_markdown

    pack = generate_pack(load_niches(), "mix", 5, 4, "jsparse")
    md = tmp_path / "p.md"
    md.write_text(pack_to_markdown(pack), encoding="utf-8")
    html = (PKG_DIR / "flow_batch_helper.html").read_text(encoding="utf-8")
    start = html.index("function parseMarkdown")
    end = html.index("function parseAny")
    js = html[start:end] + "\nconst t=require('fs').readFileSync(process.argv[2],'utf8');console.log(JSON.stringify(parseMarkdown(t)));"
    f = tmp_path / "t.js"
    f.write_text(js, encoding="utf-8")
    out = subprocess.run(["node", str(f), str(md)], capture_output=True, text=True, encoding="utf-8", check=True).stdout
    got = json.loads(out)
    assert got["batch"] == "jsparse" and len(got["ideas"]) == 5
    for a, b in zip(pack["ideas"], got["ideas"]):
        assert a["id"] == b["id"] and a["title_zh"] == b["title_zh"]
        assert [s["prompt"] for s in a["shots"]] == [s["prompt"] for s in b["shots"]]
        assert [s["file"] for s in a["shots"]] == [s["file"] for s in b["shots"]]
