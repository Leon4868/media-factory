"""novel 模块离线单元测试。"""
from __future__ import annotations

import json
from pathlib import Path

from novel.assemble import match_clips
from novel.llm import parse_json_loose
from novel.studio import build_storyboard, generate_outline, init_series, write_chapter


def test_parse_json_loose():
    assert parse_json_loose('```json\n{"a": 1}\n```') == {"a": 1}
    assert parse_json_loose("[1, 2]") == [1, 2]
    assert parse_json_loose("not json") is None


def test_offline_story_pipeline(tmp_path: Path):
    bp = init_series(
        series_id="test_rules",
        title_zh="测试守则",
        title_en="Test Rules",
        premise="深夜电梯异常",
        surface_rules=["不要按13楼", "镜子里多出人影立刻低头"],
        hidden_truth="电梯井本身是时间循环节点",
        episodes=4,
        workspace=tmp_path,
    )
    assert bp.is_file()

    op = generate_outline("test_rules", episodes=4, offline=True, workspace=tmp_path)
    outline = json.loads(op.read_text(encoding="utf-8"))
    assert len(outline) == 4 and outline[0]["ep"] == 1

    cp = write_chapter("test_rules", 1, offline=True, workspace=tmp_path)
    assert "规则" in cp.read_text(encoding="utf-8")

    sb_json, sb_html = build_storyboard("test_rules", 1, shots=5, offline=True, workspace=tmp_path)
    sb = json.loads(sb_json.read_text(encoding="utf-8"))
    assert len(sb["shots"]) == 5
    assert sb["shots"][0]["filename"] == "ep01_shot_1.mp4"
    html_text = sb_html.read_text(encoding="utf-8")
    assert '"series_id": "test_rules"' in html_text and "novel_flow_" in html_text


def test_match_clips_prefers_shot_index(tmp_path: Path):
    for name in ("ep01_shot_3.mp4", "ep01_shot_1.mp4", "ep01_shot_2.mp4"):
        (tmp_path / name).write_bytes(b"fake")
    matched = match_clips(tmp_path, 3)
    assert [p.name for p in matched] == ["ep01_shot_1.mp4", "ep01_shot_2.mp4", "ep01_shot_3.mp4"]
