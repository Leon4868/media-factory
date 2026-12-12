"""规则怪谈小说创作与 Veo 分镜工厂（含 Flow 一键复制辅助页生成）。"""
from __future__ import annotations

import html
import json
from pathlib import Path
from typing import Any

from .llm import call_gemini, parse_json_loose

REPO_DIR = Path(__file__).resolve().parent.parent


def novels_root(workspace: Path | None = None) -> Path:
    ws = workspace or (REPO_DIR / "workspace")
    return ws / "novels"


def series_dir(series_id: str, workspace: Path | None = None) -> Path:
    return novels_root(workspace) / series_id


DEFAULT_VISUAL_ANCHOR = (
    "cinematic 35mm dark atmospheric horror film, first-person POV camera, "
    "cold flickering fluorescent light and deep shadows, realistic film grain, "
    "9:16 vertical, 8 seconds, subtle ambient eerie sound design, no close-up human faces"
)


def init_series(
    *,
    series_id: str,
    title_zh: str,
    title_en: str,
    premise: str,
    surface_rules: list[str],
    hidden_truth: str,
    visual_anchor: str = DEFAULT_VISUAL_ANCHOR,
    episodes: int = 10,
    workspace: Path | None = None,
) -> Path:
    """初始化一部规则怪谈系列的世界观设定集（bible.json），锁死规则表防 AI 吃设定。"""
    sdir = series_dir(series_id, workspace)
    for sub in ("chapters", "storyboards", "clips"):
        (sdir / sub).mkdir(parents=True, exist_ok=True)
    bible = {
        "series_id": series_id,
        "title_zh": title_zh,
        "title_en": title_en,
        "premise": premise,
        "surface_rules": surface_rules,
        "hidden_truth": hidden_truth,
        "visual_anchor": visual_anchor,
        "planned_episodes": episodes,
    }
    p = sdir / "bible.json"
    p.write_text(json.dumps(bible, ensure_ascii=False, indent=2), encoding="utf-8")
    return p


def load_bible(series_id: str, workspace: Path | None = None) -> dict[str, Any]:
    p = series_dir(series_id, workspace) / "bible.json"
    if not p.is_file():
        raise FileNotFoundError(f"找不到系列设定集: {p}（请先运行 python -m novel init）")
    return json.loads(p.read_text(encoding="utf-8"))


def generate_outline(series_id: str, *, episodes: int | None = None, offline: bool = False,
                     workspace: Path | None = None) -> Path:
    """按规则表状态机生成分集大纲（每集结尾自带强悬念钩子）。"""
    bible = load_bible(series_id, workspace)
    n = episodes or int(bible.get("planned_episodes", 10))
    outline = None
    if not offline:
        ep1_p = series_dir(series_id, workspace) / "chapters" / "ep01.md"
        ep1_hint = ""
        if ep1_p.is_file():
            ep1_text = ep1_p.read_text(encoding="utf-8")
            if len(ep1_text) > 600:
                ep1_hint = (
                    "\n已定稿第1集正文（第1集大纲必须严格吻合本集剧情与结尾悬念，第2集必须无缝承接）：\n"
                    f"{ep1_text[:2500]}\n"
                )
        prompt = f"""你是顶流悬疑规则怪谈编剧（擅长番茄/知乎盐选+抖音 AI 漫剧连载）。
请根据下面的设定集，规划严格闭环、绝不重复的 {n} 集分集大纲，输出纯 JSON 数组，每项包含：
ep(整数1..{n}), title_zh(16字内爆款标题，禁止出现“第X集：”前缀), title_en(英文悬疑标题), focus_rule(本集触发的规则编号或核心异常),
plot_summary(100字内具体剧情梗概，体现主角像程序员找 Bug 一样推理反制，每集必须推进主线不可套话), cliffhanger(结尾1句具体强悬念钩子)。

设定集：
{json.dumps(bible, ensure_ascii=False, indent=2)}{ep1_hint}
"""
        outline = parse_json_loose(call_gemini(prompt, json_mode=True))
    if not isinstance(outline, list) or not outline:
        rules = bible.get("surface_rules") or ["规则1"]
        outline = [
            {
                "ep": i,
                "title_zh": f"第{i}集：第{((i - 1) % len(rules)) + 1}条规则的漏洞",
                "title_en": f"Episode {i}: The Glitch in Rule #{((i - 1) % len(rules)) + 1}",
                "focus_rule": rules[(i - 1) % len(rules)],
                "plot_summary": f"我严格遵守表面规则，却在细节中发现与第{i}集环境矛盾的异常，必须利用规则漏洞活下来。",
                "cliffhanger": f"就在我以为安全时，墙上的纸条多出了第{len(rules) + i}条规则……",
            }
            for i in range(1, n + 1)
        ]
    p = series_dir(series_id, workspace) / "outline.json"
    p.write_text(json.dumps(outline, ensure_ascii=False, indent=2), encoding="utf-8")
    return p


def write_chapter(series_id: str, ep: int, *, offline: bool = False,
                  workspace: Path | None = None) -> Path:
    """分集扩写「去 AI 味」第一人称悬疑小说正文（可直接发番茄/知乎盐选）。"""
    sdir = series_dir(series_id, workspace)
    bible = load_bible(series_id, workspace)
    outline_p = sdir / "outline.json"
    ep_info = {}
    if outline_p.is_file():
        items = json.loads(outline_p.read_text(encoding="utf-8"))
        ep_info = next((x for x in items if int(x.get("ep", 0)) == ep), {})
    prev_tail = ""
    prev_p = sdir / "chapters" / f"ep{ep - 1:02d}.md"
    if ep > 1 and prev_p.is_file():
        prev_tail = prev_p.read_text(encoding="utf-8")[-500:]

    text = None
    if not offline:
        prompt = f"""你是知乎盐选与番茄小说头部悬疑作家。请撰写《{bible['title_zh']}》第 {ep} 集正文（约 900~1200 字）。
写作铁律（必须严格遵守，去 AI 味）：
1. 第一人称“我”，克制冷静、像资深程序员 debug 一样观察细节与逻辑漏洞；
2. 多用短句、具体感官动作和环境细节，禁止抒情说教，禁止出现“总而言之”“值得一提的是”“这让我深刻意识到”等 AI 套话；
3. 开头 3 句话内直接抛入异常或生死冲突，结尾必须卡在最强悬念钩子处断章；
4. 严格遵守设定集中的规则，不得吃设定。

设定集：{json.dumps(bible, ensure_ascii=False)}
本集大纲：{json.dumps(ep_info, ensure_ascii=False)}
上一集结尾衔接：{prev_tail or '（本集为第 1 集开篇）'}
"""
        text = call_gemini(prompt, json_mode=False, min_chars=400)

    if not text:
        t_zh = ep_info.get("title_zh") or f"第{ep}集"
        rule = ep_info.get("focus_rule") or (bible["surface_rules"][0] if bible["surface_rules"] else "")
        hook = ep_info.get("cliffhanger") or "下一秒，所有的灯同时熄灭了。"
        text = (
            f"# {t_zh}\n\n"
            f"凌晨两点十七分，头顶的日光灯管突然发出滋滋的电流声。\n\n"
            f"我盯着贴在墙上的那张泛黄纸条，手指停在半空。上面用红笔写着：{rule}\n\n"
            f"不对劲。如果这条规则是真的，那刚才发生的事在逻辑上根本不可能成立。"
            f"我退后半步，余光扫过玻璃倒影——影子比我慢了半拍。\n\n"
            f"{hook}\n"
        )
    out = sdir / "chapters" / f"ep{ep:02d}.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")
    return out


def build_storyboard(series_id: str, ep: int, *, shots: int = 6, offline: bool = False,
                     workspace: Path | None = None) -> tuple[Path, Path]:
    """把小说章节拆成 Veo 电影级 POV 分镜包（JSON + 一键复制 Flow 辅助 HTML）。"""
    sdir = series_dir(series_id, workspace)
    bible = load_bible(series_id, workspace)
    chap_p = sdir / "chapters" / f"ep{ep:02d}.md"
    if not chap_p.is_file():
        raise FileNotFoundError(f"找不到章节正文: {chap_p}（请先运行 write）")
    chapter_text = chap_p.read_text(encoding="utf-8")
    anchor = bible.get("visual_anchor") or DEFAULT_VISUAL_ANCHOR

    sb = None
    if not offline:
        prompt = f"""你是顶级悬疑短视频导演，要把下面小说章节改编成 {shots} 个镜头的 9:16 竖屏高配 Veo AI 漫剧分镜（每镜头 8 秒，总时长约 {shots * 8} 秒）。
核心规则：
1. 全程第一人称 POV / 环境细节 / 纸条文字 / 阴影剪影 / 超现实异常，避免正面人脸特写（防止 AI 崩脸）；
2. 每个镜头的 veo_prompt 必须是纯英文，且必须包含统一视觉前缀："{anchor}"，描述具体镜头运动、光影、材质与原生环境音效（Audio: ...）；
3. narration_zh（中文旁白，每镜头 18~30 字，冷静克制有悬疑感）和 narration_en（地道美式 Rules Horror 风格英文旁白，12~22 词）；
4. 输出纯 JSON 对象，字段：
   ep, title_zh, title_en, desc_zh, desc_en, tags_zh(5个), tags_en(5个),
   shots: [{{shot_index(1..{shots}), beat, scene_zh, veo_prompt, narration_zh, narration_en}}]

系列书名：{bible['title_zh']} / {bible['title_en']}
章节正文：
{chapter_text[:3500]}
"""
        sb = parse_json_loose(call_gemini(prompt, json_mode=True))

    if not isinstance(sb, dict) or not sb.get("shots"):
        sb = {
            "ep": ep,
            "title_zh": f"{bible['title_zh']} 第{ep}集：规则里的致命漏洞",
            "title_en": f"{bible['title_en']} Ep.{ep}: The Fatal Glitch in the Rules",
            "desc_zh": f"《{bible['title_zh']}》规则怪谈连续剧第{ep}集。AI 生成内容（Veo）。",
            "desc_en": f"{bible['title_en']} Episode {ep}. Rules Horror AI Series. Made with AI (Google Veo).",
            "tags_zh": ["规则怪谈", "悬疑脑洞", "AI漫剧", "细思极恐", "连续剧"],
            "tags_en": ["ruleshorror", "creepypasta", "aishorts", "scarystories", "thriller"],
            "shots": [
                {
                    "shot_index": i,
                    "beat": ["开场钩子", "规则特写", "异常征兆", "逻辑推理", "危机逼近", "悬念反转"][(i - 1) % 6],
                    "scene_zh": f"第{ep}集镜头{i}：昏暗冷光下的第一人称诡异环境推进",
                    "veo_prompt": (
                        f"{anchor}. Shot {i}: slow handheld dolly forward in an eerie empty hallway, "
                        f"a yellowed handwritten note taped to the glass trembling slightly, flickering fluorescent tube overhead. "
                        f"Audio: low electrical hum, distant echoing footsteps, subtle sub-bass tension."
                    ),
                    "narration_zh": f"凌晨两点，我盯着规则纸条上的第{i}行字，后背瞬间发凉。",
                    "narration_en": f"At 2 AM, I stared at line {i} of the rules, and my blood ran cold.",
                }
                for i in range(1, shots + 1)
            ],
        }

    sb["series_id"] = series_id
    sb["ep"] = ep
    for idx, sh in enumerate(sb["shots"], start=1):
        sh["shot_index"] = idx
        sh["filename"] = f"ep{ep:02d}_shot_{idx}.mp4"

    sb_json = sdir / "storyboards" / f"ep{ep:02d}_storyboard.json"
    sb_json.write_text(json.dumps(sb, ensure_ascii=False, indent=2), encoding="utf-8")

    sb_html = sdir / "storyboards" / f"ep{ep:02d}_helper.html"
    sb_html.write_text(_render_helper_html(sb), encoding="utf-8")
    return sb_json, sb_html


def _render_helper_html(sb: dict[str, Any]) -> str:
    """生成纯前端单文件 Flow 抽卡辅助页（内嵌数据，双击即用，localStorage 记进度）。"""
    title = html.escape(f"{sb.get('title_zh', '')} — Flow 分镜抽卡助手")
    data_json = json.dumps(sb, ensure_ascii=False).replace("</", "<\\/")
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>{title}</title>
<style>
  body {{ font-family: "Microsoft YaHei", system-ui, sans-serif; background:#0f1117; color:#e6e8ef; margin:0; padding:24px; }}
  .wrap {{ max-width:960px; margin:0 auto; }}
  h1 {{ font-size:22px; margin:0 0 8px; }}
  .sub {{ color:#9aa3b2; font-size:14px; margin-bottom:20px; }}
  .bar {{ display:flex; gap:12px; align-items:center; margin-bottom:18px; flex-wrap:wrap; }}
  .pill {{ background:#1b2030; border:1px solid #2b3247; padding:6px 12px; border-radius:999px; font-size:13px; }}
  .card {{ background:#161a24; border:1px solid #262d40; border-radius:12px; padding:16px; margin-bottom:14px; }}
  .card.done {{ opacity:.55; border-color:#2c6e49; }}
  .head {{ display:flex; justify-content:space-between; align-items:center; gap:10px; margin-bottom:10px; }}
  .fname {{ font-family:Consolas,monospace; color:#7dd3fc; font-size:13px; }}
  .prompt {{ background:#0b0d13; border:1px solid #252c3f; border-radius:8px; padding:12px; font-family:Consolas,monospace; font-size:13px; line-height:1.5; white-space:pre-wrap; margin:8px 0; }}
  .narr {{ font-size:13px; color:#cbd5e1; margin:4px 0; }}
  button {{ background:#2563eb; color:#fff; border:none; border-radius:8px; padding:7px 14px; cursor:pointer; font-size:13px; }}
  button:hover {{ background:#1d4ed8; }}
  button.sec {{ background:#334155; }}
</style>
</head>
<body>
<div class="wrap">
  <h1 id="title"></h1>
  <div class="sub" id="sub"></div>
  <div class="bar">
    <span class="pill" id="prog">进度：0 / 0</span>
    <span class="pill">提示：在 Flow 生成下载后，按蓝色文件名放入 clips/epXX/ 目录即可一键合成</span>
  </div>
  <div id="list"></div>
</div>
<script>
const SB = {data_json};
const KEY = "novel_flow_" + SB.series_id + "_ep" + SB.ep;
let doneMap = JSON.parse(localStorage.getItem(KEY) || "{{}}");

function save() {{ localStorage.setItem(KEY, JSON.stringify(doneMap)); render(); }}
async function copyText(txt, btn) {{
  await navigator.clipboard.writeText(txt);
  const old = btn.textContent; btn.textContent = "已复制 ✓";
  setTimeout(() => btn.textContent = old, 1200);
}}

function render() {{
  document.getElementById("title").textContent = SB.title_zh + " (" + SB.title_en + ")";
  document.getElementById("sub").textContent = SB.desc_zh || "";
  const doneCount = SB.shots.filter(s => doneMap[s.shot_index]).length;
  document.getElementById("prog").textContent = `进度：${{doneCount}} / ${{SB.shots.length}}`;
  const list = document.getElementById("list");
  list.innerHTML = "";
  SB.shots.forEach(s => {{
    const isDone = !!doneMap[s.shot_index];
    const div = document.createElement("div");
    div.className = "card" + (isDone ? " done" : "");
    div.innerHTML = `
      <div class="head">
        <div><strong>镜头 ${{s.shot_index}} · ${{s.beat || ""}}</strong> — ${{s.scene_zh || ""}}</div>
        <span class="fname">保存为：${{s.filename}}</span>
      </div>
      <div class="prompt"></div>
      <div class="narr">🇨🇳 中文旁白：${{s.narration_zh || ""}}</div>
      <div class="narr">🇺🇸 英文旁白：${{s.narration_en || ""}}</div>
      <div style="margin-top:10px;display:flex;gap:8px;">
        <button class="copy-btn">复制 Veo Prompt</button>
        <button class="sec toggle-btn">${{isDone ? "取消完成" : "标记已生成 ✓"}}</button>
      </div>`;
    div.querySelector(".prompt").textContent = s.veo_prompt;
    div.querySelector(".copy-btn").onclick = (e) => copyText(s.veo_prompt, e.target);
    div.querySelector(".toggle-btn").onclick = () => {{ doneMap[s.shot_index] = !isDone; save(); }};
    list.appendChild(div);
  }});
}}
render();
</script>
</body>
</html>
"""
