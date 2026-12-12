"""数据契约校验、路径安全沙箱、round-trip 保真及真实工作区只读契约检查测试。"""
from __future__ import annotations

import copy
import json
import math
from pathlib import Path

import pytest

from console.config import ConsoleConfig
from console.services import ConsoleService
from console.validators import (
    PathSecurityError,
    ValidationError,
    is_sensitive_path,
    safe_resolve_under,
    strip_ansi,
    validate_candidates,
    validate_inbox_content,
    validate_meta_dict,
    validate_safe_id,
)
from publish.config import load_config as load_publish_config
from publish.models import load_job as load_publish_job
from publish.models import validate_job as publish_validate_job


# ----------------------------------------------------------------------
# 1. 路径沙箱与敏感文件黑名单
# ----------------------------------------------------------------------
@pytest.mark.parametrize(
    "bad_path",
    [
        "",
        "   ",
        "../secret.txt",
        "01_inbox/../../secret.txt",
        "C:foo.mp4",
        "D:sub/bar.mp4",
        "C:\\abs\\video.mp4",
        "/etc/passwd",
        "\\windows\\system32\\cmd.exe",
        "\\\\unc\\share\\video.mp4",
        "video.mp4:stream",
        "03_ready/job/video.mp4:Zone.Identifier",
        "video\x00.mp4",
        "line\nbreak.mp4",
    ],
)
def test_safe_resolve_under_blocks_traversal_and_windows_edge_cases(
    tmp_path: Path, bad_path: str
) -> None:
    """验证路径沙箱拦截 '..'、驱动器相对路径、绝对路径、UNC、NTFS ADS 与控制字符。"""
    base = tmp_path / "sandbox"
    base.mkdir()
    with pytest.raises(PathSecurityError):
        safe_resolve_under(base, bad_path)


def test_safe_resolve_under_allows_valid_relative_path(tmp_path: Path) -> None:
    """验证合法相对路径可以正常解析到沙箱目录内部。"""
    base = tmp_path / "sandbox"
    sub = base / "03_ready" / "job_1"
    sub.mkdir(parents=True)
    target = sub / "video.mp4"
    target.write_bytes(b"mp4")

    resolved = safe_resolve_under(base, "03_ready/job_1/video.mp4")
    assert resolved == target.resolve()


@pytest.mark.parametrize(
    "sensitive",
    [
        "config.yaml",
        "radar/config.yml",
        "cookies/youtube/token_main.json",
        "01_inbox/cookies/main.json",
        "client_secret.json",
        "01_inbox/client_secret_123.json",
        "token.json",
        "youtube/token_main.json",
        ".env",
        ".env.production",
        "_logs/task_01.log",
        ".git/config",
    ],
)
def test_is_sensitive_path_blocks_credentials_and_configs(sensitive: str) -> None:
    """验证敏感凭据、YAML 配置、cookies、secret/token 与 .env 全部被识别拦截。"""
    assert is_sensitive_path(sensitive) is True


@pytest.mark.parametrize(
    "normal_rel",
    [
        "01_inbox/candidates.json",
        "03_ready/A_wl_b01_idea_02/video.mp4",
        "brand/dreamlet_verse/avatar_dreamlet_2.png",
    ],
)
def test_is_sensitive_path_allows_normal_media(normal_rel: str) -> None:
    """验证正常媒体与业务文件不会被误拦截。"""
    assert is_sensitive_path(normal_rel) is False


@pytest.mark.parametrize("bad_id", ["", "../a", "a/b", "-flag", "id\x00x", "a:b"])
def test_validate_safe_id_rejects_unsafe_ids(bad_id: str) -> None:
    """验证 ID 校验器拦截空串、路径分隔符与选项前缀 '-'。"""
    with pytest.raises(ValidationError):
        validate_safe_id(bad_id, "job_id")


def test_strip_ansi_removes_escape_sequences() -> None:
    """验证 ANSI 颜色控制序列清洗功能保留可读中文文本。"""
    raw = "\u001b[38;2;220;173;90mWARNING\u001b[0m: 检测到验证码弹窗"
    assert strip_ansi(raw) == "WARNING: 检测到验证码弹窗"


# ----------------------------------------------------------------------
# 2. candidates.json 契约校验与 round-trip 写回保真
# ----------------------------------------------------------------------
def test_candidates_patch_and_put_roundtrip_fidelity(isolated_cfg: ConsoleConfig) -> None:
    """验证 PATCH/PUT 写回严格遵守 CONTRACT.md，且 100% 保留未知与扩展字段。"""
    svc = ConsoleService(isolated_cfg)
    cpath = isolated_cfg.inbox_dir / "candidates.json"
    before = json.loads(cpath.read_text(encoding="utf-8"))
    assert len(before) == 3

    # 使用 PATCH 更新第 2 条勾选状态与第 3 条路由
    res = svc.patch_candidates(
        [
            {"id": "youtube_demo02", "selected": True},
            {"id": "reddit_demo03", "route": "overseas_to_cn"},
        ]
    )
    assert res["ok"] is True
    assert res["updated"] == 2
    assert res["selected_count"] == 2

    after = json.loads(cpath.read_text(encoding="utf-8"))
    assert validate_candidates(after) == []

    # 校验扩展字段与自定义未知字段 100% 保真
    by_id = {item["id"]: item for item in after}
    assert by_id["bilibili_BV1demo01"]["thumbnail"] == "https://example.invalid/thumb1.jpg"
    assert by_id["bilibili_BV1demo01"]["tags"] == ["微缩景观", "手工", "治愈"]
    assert by_id["bilibili_BV1demo01"]["ratio_basis"] == "followers"
    assert by_id["bilibili_BV1demo01"]["metrics"]["comments"] == 812
    assert by_id["bilibili_BV1demo01"]["custom_preserve"] == {
        "origin_rank": 1,
        "note": "保留未知扩展字段",
    }
    assert by_id["youtube_demo02"]["selected"] is True
    assert by_id["youtube_demo02"]["thumbnail"] == "https://example.invalid/thumb2.jpg"
    assert by_id["reddit_demo03"]["route"] == "overseas_to_cn"

    # 使用 PUT 全量写回并验证未知字段继续保留
    put_items = copy.deepcopy(after)
    put_items[0]["selected"] = False
    put_res = svc.put_candidates(put_items)
    assert put_res == {"ok": True, "count": 3, "selected_count": 1}
    after_put = json.loads(cpath.read_text(encoding="utf-8"))
    assert after_put[0]["custom_preserve"] == {"origin_rank": 1, "note": "保留未知扩展字段"}


def test_candidates_rejects_bool_as_int_and_nan_inf(isolated_cfg: ConsoleConfig) -> None:
    """验证 bool 伪装整数（True/False）及 NaN/Inf 均被硬拦截。"""
    svc = ConsoleService(isolated_cfg)
    base = json.loads((isolated_cfg.inbox_dir / "candidates.json").read_text(encoding="utf-8"))

    # 1) bool 伪装 int（views=True）
    bad_bool_views = copy.deepcopy(base)
    bad_bool_views[0]["metrics"]["views"] = True
    assert validate_candidates(bad_bool_views), "views=True 必须被拦截"

    # 2) bool 伪装 comments / duration_sec / score
    bad_bool_score = copy.deepcopy(base)
    bad_bool_score[0]["score"] = False
    assert validate_candidates(bad_bool_score), "score=False 必须被拦截"

    bad_bool_comments = copy.deepcopy(base)
    bad_bool_comments[0]["metrics"]["comments"] = True
    assert validate_candidates(bad_bool_comments), "metrics.comments=True 必须被拦截"

    # 3) NaN / Inf 拦截
    for bad_float in (float("nan"), float("inf"), float("-inf")):
        bad_nan = copy.deepcopy(base)
        bad_nan[0]["score"] = bad_float
        assert validate_candidates(bad_nan), f"score={bad_float} 必须被拦截"

        bad_ratio = copy.deepcopy(base)
        bad_ratio[0]["metrics"]["ratio"] = bad_float
        assert validate_candidates(bad_ratio), f"metrics.ratio={bad_float} 必须被拦截"

    # 4) PUT 提交非法数据时抛出 ValidationError 且磁盘原文件不被破坏
    with pytest.raises(ValidationError):
        svc.put_candidates(bad_bool_views)
    disk_after = json.loads((isolated_cfg.inbox_dir / "candidates.json").read_text(encoding="utf-8"))
    assert disk_after == base

    # 5) PATCH 传入不存在的 id 报错
    with pytest.raises(ValidationError):
        svc.patch_candidates([{"id": "nonexistent_id", "selected": True}])


# ----------------------------------------------------------------------
# 3. inbox.txt 新建、注释保留与精确行号报错
# ----------------------------------------------------------------------
def test_inbox_create_preserve_comments_and_exact_line_errors(isolated_cfg: ConsoleConfig) -> None:
    """验证 inbox.txt 从无到有新建、注释原样保留，以及非法 URL 精确行号报错。"""
    svc = ConsoleService(isolated_cfg)
    radar_init = svc.get_radar_data()
    assert radar_init["inbox"]["exists"] is False
    assert radar_init["inbox"]["url_count"] == 0

    content = (
        "# 手动补充待搬运链接\n"
        "\n"
        "https://www.youtube.com/shorts/demo001\n"
        "# 下面是 B站 链接\n"
        "https://www.bilibili.com/video/BV1demo999\n"
    )
    res = svc.put_inbox(content)
    assert res["ok"] is True
    assert res["url_count"] == 2
    assert res["urls"] == [
        "https://www.youtube.com/shorts/demo001",
        "https://www.bilibili.com/video/BV1demo999",
    ]

    disk_text = (isolated_cfg.inbox_dir / "inbox.txt").read_text(encoding="utf-8")
    assert "# 手动补充待搬运链接" in disk_text
    assert "# 下面是 B站 链接" in disk_text

    # 非法 URL 精确报出第 3 行
    bad_content = "# 注释第一行\nhttps://ok.example.com/1\nftp://invalid-scheme.example.com/v\n"
    errors, _ = validate_inbox_content(bad_content)
    assert len(errors) == 1
    assert "第 3 行" in errors[0]

    with pytest.raises(ValidationError) as exc_info:
        svc.put_inbox(bad_content)
    assert any("第 3 行" in d for d in exc_info.value.details)


# ----------------------------------------------------------------------
# 4. meta.json 编辑写回 + publish.models.validate_job 交叉契约校验
# ----------------------------------------------------------------------
def test_meta_edit_roundtrip_and_publish_validate_job_cross_check(
    isolated_cfg: ConsoleConfig,
) -> None:
    """验证 meta.json 写回保真（含 targets 未知扩展字段）并通过 publish.models.validate_job 校验。"""
    svc = ConsoleService(isolated_cfg)
    job_id = "A_wl_b01_idea_02"
    job_dir = isolated_cfg.ready_dir / job_id
    original_meta = json.loads((job_dir / "meta.json").read_text(encoding="utf-8"))

    # 故意构造不包含顶层 extra_top_field 与 target.custom_target_ext 的编辑载荷，验证服务端 round-trip 保真
    edited_payload = copy.deepcopy(original_meta)
    edited_payload.pop("extra_top_field", None)
    edited_payload["title_zh"] = "更新后的微缩雪山露营标题"
    edited_payload["tags_zh"] = ["微缩景观", "手工", "测试更新"]
    for tgt in edited_payload["targets"]:
        tgt.pop("custom_target_ext", None)

    res = svc.update_ready_meta(job_id, edited_payload)
    assert res["ok"] is True

    saved_meta = json.loads((job_dir / "meta.json").read_text(encoding="utf-8"))
    assert saved_meta["title_zh"] == "更新后的微缩雪山露营标题"
    assert saved_meta["extra_top_field"] == "preserve_me_top"
    assert saved_meta["targets"][0]["custom_target_ext"] == {"priority": 10}
    assert saved_meta["targets"][1]["custom_target_ext"] == {"cover_crop": "vertical"}

    # 直接调用 publish.models.load_job + validate_job 执行权威交叉契约校验
    pub_cfg = load_publish_config()
    pub_job = load_publish_job(job_dir)
    report = publish_validate_job(pub_job, pub_cfg)
    assert report.ok is True, f"publish.models.validate_job 存在错误: {report.all_errors()}"


def test_meta_blocks_empty_title_for_target_lang_and_path_escape(
    isolated_cfg: ConsoleConfig,
) -> None:
    """验证 lang 对应 title_<lang> 为空、顶层媒体路径逃逸、targets[].video_path 逃逸均被硬拦截。"""
    svc = ConsoleService(isolated_cfg)
    job_id = "A_wl_b01_idea_02"
    job_dir = isolated_cfg.ready_dir / job_id
    base_meta = json.loads((job_dir / "meta.json").read_text(encoding="utf-8"))

    # 1) lang=zh 但 title_zh 为空（仅空白）
    bad_title_zh = copy.deepcopy(base_meta)
    bad_title_zh["title_zh"] = "   "
    errs, _ = validate_meta_dict(bad_title_zh, job_dir=job_dir)
    assert any("title_zh" in e for e in errs)
    with pytest.raises(ValidationError):
        svc.update_ready_meta(job_id, bad_title_zh)

    # 2) lang=en 但 title_en 为空
    bad_title_en = copy.deepcopy(base_meta)
    bad_title_en["title_en"] = ""
    errs_en, _ = validate_meta_dict(bad_title_en, job_dir=job_dir)
    assert any("title_en" in e for e in errs_en)

    # 3) 顶层 video_path / cover_path_zh 路径逃逸
    for escape_path in ("../outside.mp4", "C:drive_rel.mp4", "video.mp4:ads", "\\\\unc\\share\\v.mp4"):
        bad_top = copy.deepcopy(base_meta)
        bad_top["video_path"] = escape_path
        errs_top, _ = validate_meta_dict(bad_top, job_dir=job_dir)
        assert errs_top, f"顶层 video_path={escape_path!r} 必须被拦截"
        with pytest.raises(ValidationError):
            svc.update_ready_meta(job_id, bad_top)

    # 4) targets[].video_path 路径逃逸
    bad_tgt = copy.deepcopy(base_meta)
    bad_tgt["targets"][0]["video_path"] = "../../evil.mp4"
    errs_tgt, _ = validate_meta_dict(bad_tgt, job_dir=job_dir)
    assert any("targets[0]" in e and "video_path" in e for e in errs_tgt)
    with pytest.raises(ValidationError):
        svc.update_ready_meta(job_id, bad_tgt)


# ----------------------------------------------------------------------
# 5. 真实 E:\media-factory\workspace 纯只读契约校验（绝不写入任何字节）
# ----------------------------------------------------------------------
def test_real_workspace_readonly_contract_validation() -> None:
    """对真实 E:\\media-factory\\workspace 执行纯只读契约检查，并验证零写入。"""
    repo_root = Path(__file__).resolve().parents[2]
    real_ws = repo_root / "workspace"
    if not real_ws.is_dir():
        pytest.skip("真实 workspace 目录不存在，跳过只读校验")

    cand_path = real_ws / "01_inbox" / "candidates.json"
    ready_dir = real_ws / "03_ready"
    assert cand_path.is_file(), "真实 workspace/01_inbox/candidates.json 应存在"

    # 记录校验前文件 mtime 与大小，确保只读不改写
    cand_stat_before = (cand_path.stat().st_mtime_ns, cand_path.stat().st_size)
    ready_meta_stats_before: dict[Path, tuple[int, int]] = {}
    ready_meta_files = sorted(ready_dir.glob("*/meta.json")) if ready_dir.is_dir() else []
    for mp in ready_meta_files:
        st = mp.stat()
        ready_meta_stats_before[mp] = (st.st_mtime_ns, st.st_size)

    # 校验真实 60 条 candidates.json
    candidates = json.loads(cand_path.read_text(encoding="utf-8-sig"))
    assert len(candidates) == 60, f"真实 candidates.json 预期 60 条，实际 {len(candidates)} 条"
    cand_errors = validate_candidates(candidates)
    assert cand_errors == [], f"真实 candidates.json 契约校验失败: {cand_errors}"

    # 校验全部真实 03_ready/*/meta.json
    assert len(ready_meta_files) >= 1, "真实 03_ready 下应至少存在 1 个 meta.json"
    for mp in ready_meta_files:
        meta_obj = json.loads(mp.read_text(encoding="utf-8-sig"))
        errs, _warns = validate_meta_dict(meta_obj, job_dir=mp.parent)
        assert errs == [], f"真实 {mp} 契约校验失败: {errs}"

    # 验证真实文件 mtime 与 size 完全未变
    cand_stat_after = (cand_path.stat().st_mtime_ns, cand_path.stat().st_size)
    assert cand_stat_after == cand_stat_before
    for mp, before_stat in ready_meta_stats_before.items():
        st_after = mp.stat()
        assert (st_after.st_mtime_ns, st_after.st_size) == before_stat
