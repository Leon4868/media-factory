"""生成本地 HTML 选品页（纯前端：复选框勾选 + 导出 selected JSON / 复制 URL 清单）。"""
from __future__ import annotations

import json
from pathlib import Path

TEMPLATE = r"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="referrer" content="no-referrer">
<title>爆款雷达 · 选品</title>
<style>
  :root { --bg:#0f1115; --card:#181b22; --line:#2a2f3a; --fg:#e6e8ee; --mute:#8b93a5; --acc:#4f8cff; --ok:#2fbf71; }
  * { box-sizing: border-box; }
  body { margin:0; background:var(--bg); color:var(--fg); font:14px/1.5 -apple-system,"Segoe UI","Microsoft YaHei",sans-serif; }
  header { position:sticky; top:0; z-index:5; background:#12151bee; backdrop-filter:blur(6px); border-bottom:1px solid var(--line); padding:10px 16px; display:flex; flex-wrap:wrap; gap:10px; align-items:center; }
  header h1 { font-size:16px; margin:0 8px 0 0; }
  select, button { background:#222733; color:var(--fg); border:1px solid var(--line); border-radius:6px; padding:5px 10px; font-size:13px; cursor:pointer; }
  button:hover { border-color:var(--acc); }
  button.primary { background:var(--acc); border-color:var(--acc); color:#fff; }
  .spacer { flex:1; }
  #count { color:var(--mute); }
  #toast { position:fixed; bottom:20px; left:50%; transform:translateX(-50%); background:#000c; padding:8px 16px; border-radius:6px; opacity:0; transition:opacity .2s; pointer-events:none; }
  #toast.show { opacity:1; }
  main { padding:16px; display:grid; grid-template-columns:repeat(auto-fill,minmax(250px,1fr)); gap:14px; }
  .card { background:var(--card); border:1px solid var(--line); border-radius:10px; overflow:hidden; display:flex; flex-direction:column; position:relative; }
  .card.sel { border-color:var(--ok); box-shadow:0 0 0 1px var(--ok); }
  .cover { aspect-ratio:16/10; background:linear-gradient(135deg,#252a36,#171a21); display:flex; align-items:center; justify-content:center; color:var(--mute); font-size:28px; overflow:hidden; }
  .cover img { width:100%; height:100%; object-fit:cover; display:block; }
  .chk { position:absolute; top:8px; left:8px; width:22px; height:22px; accent-color:var(--ok); cursor:pointer; }
  .score { position:absolute; top:8px; right:8px; background:#000b; padding:1px 8px; border-radius:10px; font-weight:600; }
  .dur { position:absolute; right:8px; top:calc((100% - 0px) * 0); }
  .body { padding:10px 12px 12px; display:flex; flex-direction:column; gap:6px; flex:1; }
  .title { font-weight:600; color:var(--fg); text-decoration:none; display:-webkit-box; -webkit-line-clamp:2; -webkit-box-orient:vertical; overflow:hidden; }
  .title:hover { color:var(--acc); }
  .meta { color:var(--mute); font-size:12px; display:flex; flex-wrap:wrap; gap:4px 10px; }
  .meta b { color:var(--fg); font-weight:600; }
  .tags { display:flex; flex-wrap:wrap; gap:4px; margin-top:auto; }
  .tag { font-size:11px; padding:1px 7px; border-radius:9px; background:#262c39; color:#b6bdd0; }
  .tag.src { background:#27406e; color:#cfe0ff; }
  .tag.r-overseas_to_cn { background:#2a4a36; color:#c9f2d9; }
  .tag.r-cn_to_overseas { background:#59402a; color:#ffe0bd; }
  .tag.r-track_a_inspiration, .tag.ta { background:#4a2f5a; color:#ecd2ff; }
  .empty { grid-column:1/-1; text-align:center; color:var(--mute); padding:60px 0; }
  footer { padding:10px 16px 24px; color:var(--mute); font-size:12px; }
</style>
</head>
<body>
<header>
  <h1>🎯 爆款雷达</h1>
  <label>来源 <select id="fSource"><option value="">全部</option></select></label>
  <label>路由 <select id="fRoute"><option value="">全部</option></select></label>
  <label>排序 <select id="fSort">
    <option value="score">分数 ↓</option><option value="ratio">播放/粉丝比 ↓</option>
    <option value="views">播放 ↓</option><option value="date">发布时间 ↓</option></select></label>
  <button id="bAll">全选(当前筛选)</button>
  <button id="bNone">全不选</button>
  <span id="count"></span>
  <span class="spacer"></span>
  <button id="bCopy">复制 URL 清单</button>
  <button id="bExport" class="primary">导出 selected JSON</button>
  <button id="bExportAll" title="导出全部候选，保留勾选状态，可直接替换 candidates.json">导出全部(含勾选状态)</button>
</header>
<main id="grid"></main>
<footer>生成时间：__GENERATED__ · 共 <span id="total"></span> 条候选。导出文件请保存/覆盖到 workspace/01_inbox/ 供渲染模块读取。纯本地页面，无需后端。</footer>
<div id="toast"></div>
<script id="data" type="application/json">__DATA__</script>
<script>
(function () {
  const ALL = JSON.parse(document.getElementById('data').textContent);
  const $ = (id) => document.getElementById(id);
  const SRC_LABEL = { reddit: 'Reddit', youtube: 'YouTube', bilibili: 'Bilibili', manual: '手动' };
  const ROUTE_LABEL = { overseas_to_cn: '海外→国内', cn_to_overseas: '国内→海外', track_a_inspiration: '轨道A灵感' };
  const selected = new Set(ALL.filter(c => c.selected).map(c => c.id));

  function fmt(n) {
    n = Number(n) || 0;
    if (n >= 1e8) return (n / 1e8).toFixed(1) + '亿';
    if (n >= 1e4) return (n / 1e4).toFixed(1) + '万';
    return String(n);
  }
  function ageText(iso) {
    const t = Date.parse(iso); if (!t) return '';
    const d = (Date.now() - t) / 86400000;
    return d < 1 ? '今天' : Math.floor(d) + ' 天前';
  }
  function el(tag, cls, text) {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text !== undefined) e.textContent = text;
    return e;
  }
  function uniq(arr) { return Array.from(new Set(arr)); }

  function fillSelect(sel, values, labels) {
    values.forEach(v => { const o = el('option', '', labels[v] || v); o.value = v; sel.appendChild(o); });
  }
  fillSelect($('fSource'), uniq(ALL.map(c => c.source)), SRC_LABEL);
  fillSelect($('fRoute'), uniq(ALL.map(c => c.route)), ROUTE_LABEL);
  $('total').textContent = ALL.length;

  function visible() {
    const s = $('fSource').value, r = $('fRoute').value, k = $('fSort').value;
    const list = ALL.filter(c => (!s || c.source === s) && (!r || c.route === r));
    const key = {
      score: c => c.score || 0,
      ratio: c => (c.metrics || {}).ratio || 0,
      views: c => (c.metrics || {}).views || 0,
      date: c => Date.parse(c.published_at) || 0,
    }[k];
    return list.sort((a, b) => key(b) - key(a));
  }

  function card(c) {
    const m = c.metrics || {};
    const box = el('div', 'card' + (selected.has(c.id) ? ' sel' : ''));
    const chk = el('input', 'chk'); chk.type = 'checkbox'; chk.checked = selected.has(c.id);
    chk.addEventListener('change', () => {
      chk.checked ? selected.add(c.id) : selected.delete(c.id);
      box.classList.toggle('sel', chk.checked); updateCount();
    });
    box.appendChild(chk);
    box.appendChild(el('div', 'score', (c.score || 0).toFixed(1)));

    const cover = el('div', 'cover');
    if (c.thumbnail) {
      const img = el('img'); img.src = c.thumbnail; img.loading = 'lazy'; img.referrerPolicy = 'no-referrer';
      img.alt = ''; img.onerror = () => { img.remove(); cover.textContent = '▶'; };
      cover.appendChild(img);
    } else { cover.textContent = '▶'; }
    box.appendChild(cover);

    const body = el('div', 'body');
    const a = el('a', 'title', c.title || c.url); a.href = c.url; a.target = '_blank'; a.rel = 'noopener noreferrer';
    a.title = c.title || '';
    body.appendChild(a);

    const meta = el('div', 'meta');
    const add = (label, val) => { const s = el('span'); s.appendChild(document.createTextNode(label + ' ')); s.appendChild(el('b', '', val)); meta.appendChild(s); };
    if (m.ratio) add('播放/粉丝比', Number(m.ratio).toFixed(2) + (c.ratio_basis === 'channel_median' ? '(对频道中位)' : c.ratio_basis === 'reddit_proxy' ? '(估算)' : ''));
    if (m.views) add('播放', fmt(m.views));
    add('赞', fmt(m.likes));
    if (m.followers) add(c.source === 'reddit' ? '订阅' : '粉丝', fmt(m.followers));
    if (c.duration_sec) add('时长', c.duration_sec + 's');
    const age = ageText(c.published_at); if (age) add('发布', age);
    if (c.author) add('作者', c.author);
    body.appendChild(meta);

    const tags = el('div', 'tags');
    tags.appendChild(el('span', 'tag src', SRC_LABEL[c.source] || c.source));
    tags.appendChild(el('span', 'tag r-' + c.route, ROUTE_LABEL[c.route] || c.route));
    (c.tags || []).forEach(t => tags.appendChild(el('span', 'tag' + (t === 'track_a_inspiration' ? ' ta' : ''), t === 'track_a_inspiration' ? '可作轨道A灵感' : t)));
    body.appendChild(tags);
    box.appendChild(body);
    return box;
  }

  function render() {
    const grid = $('grid'); grid.textContent = '';
    const list = visible();
    if (!list.length) grid.appendChild(el('div', 'empty', '没有候选。运行 python -m radar run，或用 --offline-sample 生成样例。'));
    list.forEach(c => grid.appendChild(card(c)));
    updateCount();
  }
  function updateCount() { $('count').textContent = '已选 ' + selected.size + ' / ' + ALL.length; }

  function toast(msg) {
    const t = $('toast'); t.textContent = msg; t.classList.add('show');
    clearTimeout(toast._h); toast._h = setTimeout(() => t.classList.remove('show'), 1800);
  }
  function download(name, text) {
    const url = URL.createObjectURL(new Blob([text], { type: 'application/json' }));
    const a = el('a'); a.href = url; a.download = name; document.body.appendChild(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
  function chosen() { return ALL.filter(c => selected.has(c.id)).map(c => Object.assign({}, c, { selected: true })); }

  ['fSource', 'fRoute', 'fSort'].forEach(id => $(id).addEventListener('change', render));
  $('bAll').addEventListener('click', () => { visible().forEach(c => selected.add(c.id)); render(); });
  $('bNone').addEventListener('click', () => { selected.clear(); render(); });
  $('bExport').addEventListener('click', () => {
    const list = chosen(); if (!list.length) return toast('还没有勾选任何候选');
    download('selected.json', JSON.stringify(list, null, 2)); toast('已导出 ' + list.length + ' 条');
  });
  $('bExportAll').addEventListener('click', () => {
    download('candidates.json', JSON.stringify(ALL.map(c => Object.assign({}, c, { selected: selected.has(c.id) })), null, 2));
    toast('已导出全部 ' + ALL.length + ' 条（含勾选状态）');
  });
  $('bCopy').addEventListener('click', async () => {
    const list = chosen(); if (!list.length) return toast('还没有勾选任何候选');
    const text = list.map(c => c.url).join('\n');
    try { await navigator.clipboard.writeText(text); }
    catch (e) {
      const ta = el('textarea'); ta.value = text; document.body.appendChild(ta); ta.select();
      document.execCommand('copy'); ta.remove();
    }
    toast('已复制 ' + list.length + ' 个 URL');
  });
  render();
})();
</script>
</body>
</html>
"""


def render_html(cands: list[dict], generated_at: str = "") -> str:
    """把候选内嵌进单文件 HTML。JSON 内的 '</' 与 U+2028/2029 需转义，避免提前闭合 script。"""
    data = json.dumps(cands, ensure_ascii=False)
    data = data.replace("</", "<\\/").replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")
    return TEMPLATE.replace("__DATA__", data).replace("__GENERATED__", generated_at)


def write_html(path: Path, cands: list[dict], generated_at: str = "") -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render_html(cands, generated_at), encoding="utf-8")
    return path
