"""ASS 字幕生成：顶部 Hook 大字报 + 底部动态字幕（弹出动画）。"""
from __future__ import annotations

import re
import textwrap

_CJK = re.compile(r"[\u3400-\u9fff\u3000-\u303f\uff00-\uffef]")
_SPLIT = re.compile(r"(?<=[。！？!?；;，,、.])\s*")


def is_cjk(text: str) -> bool:
    """CJK 字符占比 >= 30% 视为中文文本。"""
    if not text:
        return False
    return len(_CJK.findall(text)) >= max(1.0, len(text) * 0.3)


def ass_time(t: float) -> str:
    t = max(0.0, t)
    cs = int(round(t * 100))
    h, cs = divmod(cs, 360000)
    m, cs = divmod(cs, 6000)
    s, cs = divmod(cs, 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def wrap_text(text: str, max_zh: int, max_en: int) -> list[str]:
    """按语言折行：中文按字数硬切，英文按单词折行。"""
    text = " ".join(text.split())
    if not text:
        return []
    if is_cjk(text):
        return [text[i:i + max_zh] for i in range(0, len(text), max_zh)]
    return textwrap.wrap(text, width=max_en) or [text]


def _esc(s: str) -> str:
    return s.replace("{", "(").replace("}", ")").replace("\\", "/")


def split_cue(start: float, end: float, text: str, max_zh: int, max_en: int) -> list[tuple[float, float, str]]:
    """把一条长字幕按标点/长度拆成多条，时间按字数比例分配。"""
    cjk = is_cjk(text)
    limit = (max_zh if cjk else max_en) * 2  # 每条最多两行
    pieces = [p for p in _SPLIT.split(text.strip()) if p.strip()]
    merged: list[str] = []
    for p in pieces:
        if merged and len(merged[-1]) + len(p) <= limit * 0.6:
            merged[-1] = merged[-1] + ("" if cjk else " ") + p
        else:
            merged.append(p)
    out: list[str] = []
    for m in merged:  # 过长的再硬切
        while len(m) > limit:
            cut = m.rfind(" ", 0, limit) if not cjk else -1
            cut = cut if cut > 0 else limit
            out.append(m[:cut].strip())
            m = m[cut:].strip()
        if m:
            out.append(m)
    if not out:
        return []
    total = sum(len(x) for x in out) or 1
    dur = max(0.2, end - start)
    res, t = [], start
    for x in out:
        d = dur * len(x) / total
        res.append((t, t + d, x))
        t += d
    return res


def build_ass(*, width: int, height: int, font: str, hook_text: str | None, hook_cfg: dict,
              hook_end: float, cues: list[tuple[float, float, str]], sub_cfg: dict) -> str:
    """cues: 输出时间轴上的 (start, end, text) 列表。hook_end: Hook 显示结束时间（秒）。"""
    style = hook_cfg.get("style", "minimal")
    if style == "bold":
        # 传统醒目风（黄字粗黑边）
        hook_style = (
            f"Style: Hook,{font},{hook_cfg['font_size']},&H0000E6FF,&H000000FF,&H00000000,&H96000000,"
            f"-1,0,0,0,100,100,2,0,1,9,3,8,60,60,{hook_cfg['margin_top']},1"
        )
        hook_anim = r"{\fad(250,200)\fscx85\fscy85\t(0,250,\fscx100\fscy100)}"
    else:
        # 电影感极简白字：纯白常规字重 + 极细柔和描边 + 半透明柔影 + 平滑淡入淡出
        hook_style = (
            f"Style: Hook,{font},{hook_cfg['font_size']},&H00FFFFFF,&H000000FF,&H80000000,&H8C000000,"
            f"0,0,0,0,100,100,3,0,1,1.5,2.8,8,70,70,{hook_cfg['margin_top']},1"
        )
        hook_anim = r"{\fad(350,450)}"
    lines = [
        "[Script Info]", "ScriptType: v4.00+", f"PlayResX: {width}", f"PlayResY: {height}",
        "WrapStyle: 2", "ScaledBorderAndShadow: yes", "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
        "Alignment, MarginL, MarginR, MarginV, Encoding",
        # 颜色格式 &HAABBGGRR
        hook_style,
        f"Style: Sub,{font},{sub_cfg['font_size']},&H00FFFFFF,&H000000FF,&H70000000,&H8C000000,"
        f"0,0,0,0,100,100,1.5,0,1,2.2,2.2,2,60,60,{sub_cfg['margin_bottom']},1",
        "", "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]
    if hook_text and hook_cfg.get("enabled", True) and hook_end > 0:
        ls = wrap_text(hook_text, hook_cfg["max_chars_zh"], hook_cfg["max_chars_en"])
        body = "\\N".join(_esc(x) for x in ls)
        lines.append(f"Dialogue: 1,{ass_time(0)},{ass_time(hook_end)},Hook,,0,0,0,,"
                     f"{hook_anim}{body}")
    if sub_cfg.get("enabled", True):
        for s, e, text in cues:
            ls = wrap_text(text, sub_cfg["max_chars_zh"], sub_cfg["max_chars_en"])
            body = "\\N".join(_esc(x) for x in ls)
            # 动态：弹出放大 + 淡入淡出
            lines.append(f"Dialogue: 0,{ass_time(s)},{ass_time(e)},Sub,,0,0,0,,"
                         f"{{\\fad(80,80)\\fscx80\\fscy80\\t(0,120,\\fscx100\\fscy100)}}{body}")
    return "\n".join(lines) + "\n"
