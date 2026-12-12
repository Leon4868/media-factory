"""novel 模块 CLI：init / outline / write / storyboard / assemble / selftest。"""
from __future__ import annotations

import argparse
import json
import tempfile
from pathlib import Path

from render import config as RCFG
from render.ffutil import run_ffmpeg

from .assemble import assemble_episode
from .studio import build_storyboard, generate_outline, init_series, write_chapter


def cmd_init(a) -> int:
    rules = [r.strip() for r in a.rules.split("|") if r.strip()]
    p = init_series(
        series_id=a.series,
        title_zh=a.title_zh,
        title_en=a.title_en,
        premise=a.premise,
        surface_rules=rules,
        hidden_truth=a.truth,
        episodes=a.episodes,
        workspace=Path(a.workspace) if a.workspace else None,
    )
    print(f"[OK] 系列设定集已创建: {p}")
    return 0


def cmd_outline(a) -> int:
    p = generate_outline(a.series, episodes=a.episodes, offline=a.offline,
                         workspace=Path(a.workspace) if a.workspace else None)
    print(f"[OK] 分集大纲已生成: {p}")
    return 0


def cmd_write(a) -> int:
    p = write_chapter(a.series, a.ep, offline=a.offline,
                      workspace=Path(a.workspace) if a.workspace else None)
    print(f"[OK] 第 {a.ep} 集小说正文已生成: {p}")
    return 0


def cmd_storyboard(a) -> int:
    js, ht = build_storyboard(a.series, a.ep, shots=a.shots, offline=a.offline,
                              workspace=Path(a.workspace) if a.workspace else None)
    print(f"[OK] 分镜 JSON: {js}\n[OK] Flow 辅助页: {ht}")
    return 0


def cmd_assemble(a) -> int:
    res = assemble_episode(
        a.series, a.ep,
        clips_dir=Path(a.clips_dir) if a.clips_dir else None,
        xfade=a.xfade,
        use_tts=not a.no_tts,
        workspace=Path(a.workspace) if a.workspace else None,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


def cmd_selftest(_a) -> int:
    cfg = RCFG.load_config()
    with tempfile.TemporaryDirectory(prefix="novel_selftest_") as td:
        ws = Path(td)
        init_series(
            series_id="demo_rules",
            title_zh="午夜地铁4号线守则",
            title_en="Midnight Subway Line 4 Rules",
            premise="误入末班车后必须遵守车厢规则活到终点站",
            surface_rules=["不要和穿红雨衣的乘客对视", "广播报出不存在的站名时立刻闭眼"],
            hidden_truth="列车本身是一个循环状态机，只有主动触发第3条悖论才能跳出循环",
            episodes=3,
            workspace=ws,
        )
        generate_outline("demo_rules", episodes=3, offline=True, workspace=ws)
        write_chapter("demo_rules", 1, offline=True, workspace=ws)
        build_storyboard("demo_rules", 1, shots=2, offline=True, workspace=ws)
        cdir = ws / "novels" / "demo_rules" / "clips" / "ep01"
        cdir.mkdir(parents=True, exist_ok=True)
        for i in (1, 2):
            run_ffmpeg(cfg, [
                "-f", "lavfi", "-i", "testsrc2=size=720x1280:rate=30:duration=3",
                "-f", "lavfi", "-i", "sine=frequency=220:duration=3",
                "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
                str(cdir / f"ep01_shot_{i}.mp4"),
            ])
        res = assemble_episode("demo_rules", 1, clips_dir=cdir, use_tts=False, workspace=ws)
        ready = Path(res["ready_dir"])
        assert (ready / "video.mp4").is_file()
        assert (ready / "video_zh.mp4").is_file()
        assert (ready / "meta.json").is_file()
        print("NOVEL SELFTEST PASSED:", res["job_id"], f"{res['duration']:.2f}s")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m novel", description="规则怪谈小说 + 高配 AI 漫剧工厂")
    p.add_argument("--workspace", help="可选：覆盖 workspace 目录")
    sub = p.add_subparsers(dest="cmd", required=True)

    sp = sub.add_parser("init", help="初始化系列世界观与规则表")
    sp.add_argument("--series", required=True, help="系列英文 ID，如 midnight_mart")
    sp.add_argument("--title-zh", required=True)
    sp.add_argument("--title-en", required=True)
    sp.add_argument("--premise", required=True, help="核心设定")
    sp.add_argument("--rules", required=True, help="表面规则，用 | 分隔")
    sp.add_argument("--truth", required=True, help="隐藏真相/系统 Bug")
    sp.add_argument("--episodes", type=int, default=10)
    sp.set_defaults(func=cmd_init)

    sp = sub.add_parser("outline", help="生成分集大纲")
    sp.add_argument("--series", required=True)
    sp.add_argument("--episodes", type=int)
    sp.add_argument("--offline", action="store_true")
    sp.set_defaults(func=cmd_outline)

    sp = sub.add_parser("write", help="撰写单集小说正文（去 AI 味）")
    sp.add_argument("--series", required=True)
    sp.add_argument("--ep", type=int, required=True)
    sp.add_argument("--offline", action="store_true")
    sp.set_defaults(func=cmd_write)

    sp = sub.add_parser("storyboard", help="把小说正文拆成 Veo 分镜 + Flow 辅助页")
    sp.add_argument("--series", required=True)
    sp.add_argument("--ep", type=int, required=True)
    sp.add_argument("--shots", type=int, default=6)
    sp.add_argument("--offline", action="store_true")
    sp.set_defaults(func=cmd_storyboard)

    sp = sub.add_parser("assemble", help="把 Flow 下载的 Veo 片段合成为双语 AI 漫剧并入库 03_ready")
    sp.add_argument("--series", required=True)
    sp.add_argument("--ep", type=int, required=True)
    sp.add_argument("--clips-dir", help="默认 workspace/novels/<series>/clips/epXX")
    sp.add_argument("--xfade", type=float, default=0.25)
    sp.add_argument("--no-tts", action="store_true")
    sp.set_defaults(func=cmd_assemble)

    sp = sub.add_parser("selftest", help="离线端到端自测（不联网）")
    sp.set_defaults(func=cmd_selftest)

    args = p.parse_args(argv)
    return int(args.func(args) or 0)
