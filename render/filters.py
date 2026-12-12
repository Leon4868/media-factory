"""去重/二创滤镜链构建（纯函数，便于测试）：参数随机化可由 seed 复现。"""
from __future__ import annotations

import random
from pathlib import Path


def sample_params(rng: random.Random, dcfg: dict) -> dict:
    """按配置区间随机采样去重参数。dedupe.enabled=false 时返回中性参数。"""
    if not dcfg.get("enabled", True):
        return {"zoom": 1.0, "rx": 0.5, "ry": 0.5, "speed": 1.0, "brightness": 0.0,
                "contrast": 1.0, "saturation": 1.0, "hue": 0.0, "mirror": False}
    u = lambda key: rng.uniform(*dcfg[key])  # noqa: E731
    mirror_mode = dcfg.get("mirror", "never")
    mirror = mirror_mode == "always" or (mirror_mode == "random" and rng.random() < 0.5)
    return {
        "zoom": round(u("zoom"), 4),
        "rx": round(rng.uniform(0.2, 0.8), 3),   # 裁切窗口随机偏移
        "ry": round(rng.uniform(0.2, 0.8), 3),
        "speed": round(u("speed"), 4),
        "brightness": round(u("brightness"), 4),
        "contrast": round(u("contrast"), 4),
        "saturation": round(u("saturation"), 4),
        "hue": round(u("hue"), 3),
        "mirror": mirror,
    }


def watermark_chain(label_in: str, label_out: str, regions: list[dict], sw: int, sh: int) -> list[str]:
    """对源画面的若干区域做 模糊/遮盖/delogo。坐标为比例，这里换算为像素。"""
    parts: list[str] = []
    cur = label_in
    for i, r in enumerate(regions):
        x = max(1, int(sw * float(r["x"])))
        y = max(1, int(sh * float(r["y"])))
        w = max(2, min(int(sw * float(r["w"])), sw - x - 1))
        h = max(2, min(int(sh * float(r["h"])), sh - y - 1))
        mode = r.get("mode", "blur")
        nxt = f"wm{i}"
        if mode == "cover":
            parts.append(f"[{cur}]drawbox=x={x}:y={y}:w={w}:h={h}:color=black@0.9:t=fill[{nxt}]")
        elif mode == "delogo":
            parts.append(f"[{cur}]delogo=x={x}:y={y}:w={w}:h={h}[{nxt}]")
        else:  # blur
            parts.append(
                f"[{cur}]split[wa{i}][wb{i}];"
                f"[wb{i}]crop={w}:{h}:{x}:{y},gblur=sigma=18[wc{i}];"
                f"[wa{i}][wc{i}]overlay={x}:{y}[{nxt}]")
        cur = nxt
    if not parts:
        return [f"[{label_in}]null[{label_out}]"]
    parts[-1] = parts[-1][: parts[-1].rfind("[")] + f"[{label_out}]"
    return parts


def vertical_chain(label_in: str, label_out: str, W: int, H: int, sw: int, sh: int) -> list[str]:
    """转 W×H 竖屏：接近 9:16 直接填充裁切；否则 前景居中 + 背景放大高斯模糊。"""
    target = W / H
    ar = sw / sh if sh else target
    if abs(ar - target) < 0.02:
        return [f"[{label_in}]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},setsar=1[{label_out}]"]
    bw, bh = max(2, W // 4), max(2, H // 4)  # 背景先缩小再模糊再放大，速度快
    return [
        f"[{label_in}]split[bgs][fgs]",
        f"[bgs]scale={bw}:{bh}:force_original_aspect_ratio=increase,crop={bw}:{bh},"
        f"gblur=sigma=10:steps=2,scale={W}:{H},eq=brightness=-0.08[bgv]",
        f"[fgs]scale={W}:{H}:force_original_aspect_ratio=decrease[fgv]",
        f"[bgv][fgv]overlay=(W-w)/2:(H-h)/2,setsar=1[{label_out}]",
    ]


def esc_filter_path(p: str) -> str:
    """滤镜参数里的路径转义（Windows 盘符冒号）。"""
    return p.replace("\\", "/").replace(":", "\\:").replace("'", "\\'")


def build_filtergraph(*, src_w: int, src_h: int, params: dict, cfg: dict, ass_name: str | None,
                      has_audio: bool, tts_idx: int | None, bgm_idx: int | None,
                      silent_idx: int | None) -> str:
    """生成完整 filter_complex。输入编号约定：0=源视频；tts_idx/bgm_idx/silent_idx 为额外输入编号。
    输出标签 [vout] [aout]。"""
    v = cfg["video"]
    W, H, fps = v["width"], v["height"], v["fps"]
    p = params
    g: list[str] = []

    # 1. 去/改水印（在源坐标系）
    regions = cfg["dedupe"].get("watermark_regions") or []
    g += watermark_chain("0:v", "v1", regions, src_w, src_h)
    cur = "v1"
    # 2. 镜像
    if p["mirror"]:
        g.append(f"[{cur}]hflip[v2]")
        cur = "v2"
    # 3. 微缩放裁切（随机偏移），取偶数尺寸
    if p["zoom"] < 0.9999:
        g.append(f"[{cur}]crop=w=trunc(iw*{p['zoom']}/2)*2:h=trunc(ih*{p['zoom']}/2)*2:"
                 f"x=(iw-ow)*{p['rx']}:y=(ih-oh)*{p['ry']}[v3]")
        cur = "v3"
        cw, ch = int(src_w * p["zoom"]), int(src_h * p["zoom"])
    else:
        cw, ch = src_w, src_h
    # 4. 变速 + 统一帧率
    g.append(f"[{cur}]setpts=PTS/{p['speed']},fps={fps}[v4]")
    # 5. 竖屏
    g += vertical_chain("v4", "v5", W, H, cw, ch)
    # 6. 色彩微调
    g.append(f"[v5]eq=brightness={p['brightness']}:contrast={p['contrast']}:saturation={p['saturation']},"
             f"hue=h={p['hue']}[v6]")
    # 7. 字幕烧录（ASS：Hook + 字幕）
    if ass_name:
        fd = cfg["fonts"].get("dir")
        fontsdir = f":fontsdir='{esc_filter_path(fd)}'" if fd and Path(fd).exists() else ""
        g.append(f"[v6]ass={ass_name}{fontsdir}[v7]")
        g.append("[v7]format=yuv420p[vout]")
    else:
        g.append("[v6]format=yuv420p[vout]")

    # 音频
    sr = "aformat=sample_rates=44100:channel_layouts=stereo"
    mix = cfg["mix"]
    ov = mix["orig_volume_with_tts"] if tts_idx is not None else mix["orig_volume"]
    if has_audio:
        g.append(f"[0:a]atempo={p['speed']},{sr},volume={ov},apad[orig]")
    else:
        g.append(f"[{silent_idx}:a]{sr}[orig]")
    bed = "orig"
    if bgm_idx is not None:
        g.append(f"[{bgm_idx}:a]{sr},volume={mix['bgm_volume']}[bgm]")
        g.append("[orig][bgm]amix=inputs=2:duration=longest:normalize=0[bed]")
        bed = "bed"
    if tts_idx is not None:
        g.append(f"[{tts_idx}:a]{sr},volume={mix['tts_volume']},apad,asplit=2[ttsm][ttss]")
        # ducking：配音出现时压低原声/BGM
        g.append(f"[{bed}][ttss]sidechaincompress=threshold=0.03:ratio=8:attack=20:release=400[duck]")
        g.append("[duck][ttsm]amix=inputs=2:duration=longest:normalize=0,alimiter=limit=0.95[aout]")
    else:
        g.append(f"[{bed}]alimiter=limit=0.95[aout]")
    return ";".join(g)
