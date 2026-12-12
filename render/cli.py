"""命令行入口：python -m render {run,from-candidates,concat,selftest}"""
from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

from . import __version__
from . import config as C
from .concat import collect_clips, concat_clips
from .ffutil import RenderError, find_ffmpeg, find_ffprobe
from .pipeline import Job, render_job, safe_id


def _common(p: argparse.ArgumentParser) -> None:
    p.add_argument("--config", help="配置文件路径（默认 render/config.yaml，可无）")
    p.add_argument("--workspace", help="覆盖 workspace 目录")
    p.add_argument("--seed", type=int, help="固定随机种子（去重参数可复现）")
    p.add_argument("--tts", action="store_true", help="启用 edge-tts 配音（需联网，失败自动降级）")
    p.add_argument("--whisper", action="store_true", help="启用 faster-whisper 转写原音频")
    p.add_argument("--mirror", action="store_true", help="启用镜像翻转")
    p.add_argument("--no-dedupe", action="store_true", help="关闭去重滤镜链")
    p.add_argument("--copywriter", choices=["auto", "rule", "gemini"], help="文案生成器")
    p.add_argument("-v", "--verbose", action="store_true")


def _cfg(a: argparse.Namespace) -> dict:
    ov: dict = {}
    if a.workspace:
        ov["workspace_dir"] = a.workspace
    if a.seed is not None:
        ov["seed"] = a.seed
    if a.tts:
        ov["tts"] = {"enabled": True}
    if a.whisper:
        ov["whisper"] = {"enabled": True}
    if a.mirror:
        ov["dedupe"] = {"mirror": "always"}
    if a.no_dedupe:
        ov.setdefault("dedupe", {})["enabled"] = False
    if a.copywriter:
        ov["copywriter"] = {"provider": a.copywriter}
    return C.load_config(a.config, ov)


def _job_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--track", choices=["A", "E"], default="E")
    p.add_argument("--route", choices=["overseas_to_cn", "cn_to_overseas", "ai_original"])
    p.add_argument("--job-id")
    p.add_argument("--title", default="", help="原标题（用于文案生成）")
    p.add_argument("--author", default="")
    p.add_argument("--lang", choices=["en", "zh"], help="成片语言（默认由 route 决定）")
    p.add_argument("--hook", help="手动指定 Hook 大字报文案")
    p.add_argument("--account", help="targets 中的账号别名")


def cmd_run(a, cfg) -> int:
    from .pipeline import is_url
    import hashlib
    jid = a.job_id or ("job_" + hashlib.md5(a.input.encode("utf-8")).hexdigest()[:8])
    route = a.route or ("ai_original" if a.track == "A" else "cn_to_overseas")
    job = Job(job_id=jid, input=a.input, track=a.track, route=route, title=a.title, author=a.author,
              lang=a.lang, hook=a.hook, account=a.account, source_url=a.input if is_url(a.input) else "")
    res = render_job(job, cfg)
    print(json.dumps({k: res[k] for k in ("job_id", "video", "cover", "probe", "notes", "tts")},
                     ensure_ascii=False, indent=2))
    return 0


def cmd_candidates(a, cfg) -> int:
    ws = C.workspace_dir(cfg)
    path = Path(a.candidates) if a.candidates else ws / "01_inbox" / "candidates.json"
    items = json.loads(path.read_text(encoding="utf-8"))
    sel = [c for c in items if c.get("selected")]
    print(f"candidates: 共 {len(items)} 条，selected=true {len(sel)} 条")
    ok = fail = skip = 0
    for c in sel[: a.limit or None]:
        jid = safe_id(c["id"])
        route = c.get("route", "")
        if route == "track_a_inspiration":
            print(f"[skip] {jid}: track_a_inspiration 需 Veo 片段，请用 `render concat` 处理")
            skip += 1
            continue
        if not a.force and (C.workspace_dir(cfg) / "03_ready" / jid / "meta.json").exists():
            print(f"[skip] {jid}: 已存在成品（--force 可重做）")
            skip += 1
            continue
        try:
            job = Job(job_id=jid, input=c["url"], track="E", route=route, title=c.get("title", ""),
                      author=c.get("author", ""), source_url=c["url"], account=a.account)
            r = render_job(job, cfg)
            print(f"[ok] {jid} -> {r['video']}")
            ok += 1
        except Exception as e:  # noqa: BLE001  单条失败不影响批量
            print(f"[fail] {jid}: {e}", file=sys.stderr)
            fail += 1
    print(f"完成: ok={ok} fail={fail} skip={skip}")
    return 1 if fail else 0


def cmd_concat(a, cfg) -> int:
    jid = a.job_id or "trackA_concat"
    jid = safe_id(jid)
    clips = collect_clips(a.clips)
    work = C.workspace_dir(cfg) / "02_processing" / jid / "concat"
    merged = concat_clips(cfg, clips, work, xfade=a.xfade)
    print(f"已拼接 {len(clips)} 段 -> {merged}")
    job = Job(job_id=jid, track="A", route="ai_original", title=a.title, lang=a.lang, hook=a.hook,
              account=a.account, ai_generated=True)
    res = render_job(job, cfg, source=merged)
    # 轨道 A 国内外通发：未指定 --lang 时额外渲染另一语言版本（烧录的 Hook/字幕语言不同）
    if not a.lang:
        res["variants"] = add_lang_variants(cfg, job, merged, res)
    print(json.dumps({k: res[k] for k in ("job_id", "video", "cover", "probe", "notes", "tts", "variants")
                      if k in res}, ensure_ascii=False, indent=2))
    return 0


def add_lang_variants(cfg, job, source, res) -> dict:
    """为已渲染的 job 补出其他语言版本：video_<lang>.mp4 / cover_<lang>.jpg，并写入 meta 的
    video_path_<lang> / cover_path_<lang>（publish 按 target.lang 自动选用）。"""
    import shutil
    from dataclasses import replace

    out_dir = C.workspace_dir(cfg) / "03_ready" / job.job_id
    meta_p = out_dir / "meta.json"
    meta = json.loads(meta_p.read_text(encoding="utf-8"))
    from .meta import normalize_route, target_lang_for
    base_lang = job.lang or target_lang_for(normalize_route(job.route))
    # 轨道 A 无字纯净模式下，视频本身不含任何语言文字，中英文平台直接共用同一份成品
    pure_visual = (
        job.track == "A"
        and not job.hook
        and not cfg["hook"].get("track_a_enabled", False)
        and not cfg["tts"].get("enabled", False)
    )
    if pure_visual:
        for lang in ("en", "zh"):
            meta[f"video_path_{lang}"] = meta.get("video_path", "video.mp4")
            if meta.get("cover_path"):
                meta[f"cover_path_{lang}"] = meta["cover_path"]
        meta_p.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        return {"shared": str(out_dir / meta.get("video_path", "video.mp4"))}

    done = {}
    for lang in ("en", "zh"):
        if lang == base_lang:
            meta[f"video_path_{lang}"] = meta.get("video_path", "video.mp4")
            if meta.get("cover_path"):
                meta[f"cover_path_{lang}"] = meta["cover_path"]
            continue
        tmp_id = f"{job.job_id}__{lang}"
        r = render_job(replace(job, job_id=tmp_id, lang=lang, hook=None), cfg, source=source)
        tmp_dir = C.workspace_dir(cfg) / "03_ready" / tmp_id
        shutil.move(str(tmp_dir / "video.mp4"), str(out_dir / f"video_{lang}.mp4"))
        if (tmp_dir / "cover.jpg").is_file():
            shutil.move(str(tmp_dir / "cover.jpg"), str(out_dir / f"cover_{lang}.jpg"))
            meta[f"cover_path_{lang}"] = f"cover_{lang}.jpg"
        meta[f"video_path_{lang}"] = f"video_{lang}.mp4"
        shutil.rmtree(tmp_dir, ignore_errors=True)
        done[lang] = str(out_dir / f"video_{lang}.mp4")
    meta_p.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return done


def cmd_selftest(a, cfg) -> int:
    from .selftest import run_selftest
    ff = find_ffmpeg(cfg.get("ffmpeg_path"))
    print(f"ffmpeg : {ff}\nffprobe: {find_ffprobe(cfg.get('ffprobe_path'), ff) or '(无，使用 ffmpeg -i 解析)'}")
    r = run_selftest(cfg, keep=a.keep, with_tts=a.tts)
    for k in ("track_e", "track_a"):
        p = r[k]["probe"]
        print(f"[{k}] {p['width']}x{p['height']} {p['duration']:.2f}s audio={p['has_audio']} "
              f"tts={r[k]['tts']} notes={r[k]['notes']}")
    print("SELFTEST PASSED" + (f"  (产物保留在 {r['tmp']})" if a.keep else ""))
    return 0


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="python -m render", description="Media Factory 成片渲染引擎")
    ap.add_argument("--version", action="version", version=__version__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("run", help="处理单个视频（本地文件或 URL）")
    p.add_argument("--input", required=True, help="本地文件路径或视频 URL（yt-dlp 下载）")
    _job_args(p)
    _common(p)
    p.set_defaults(fn=cmd_run)

    p = sub.add_parser("from-candidates", help="批量处理 candidates.json 中 selected=true 的项")
    p.add_argument("--candidates", help="默认 workspace/01_inbox/candidates.json")
    p.add_argument("--limit", type=int)
    p.add_argument("--force", action="store_true", help="已有成品也重做")
    p.add_argument("--account")
    _common(p)
    p.set_defaults(fn=cmd_candidates)

    p = sub.add_parser("concat", help="轨道 A：拼接多段 Veo 片段后走同样的流程")
    p.add_argument("--clips", nargs="+", required=True, help="目录或文件（目录内按自然序）")
    p.add_argument("--xfade", type=float, default=0.0, help="转场秒数，0=硬切")
    _job_args(p)
    _common(p)
    p.set_defaults(fn=cmd_concat)

    p = sub.add_parser("selftest", help="lavfi 生成测试视频，端到端自测（不依赖网络）")
    p.add_argument("--keep", action="store_true", help="保留临时产物")
    _common(p)
    p.set_defaults(fn=cmd_selftest)
    return ap


def main(argv: list[str] | None = None) -> int:
    a = build_parser().parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if a.verbose else logging.INFO,
                        format="%(levelname)s %(name)s: %(message)s")
    try:
        return a.fn(a, _cfg(a))
    except (RenderError, FileNotFoundError, ValueError) as e:
        print(f"错误: {e}", file=sys.stderr)
        return 2
