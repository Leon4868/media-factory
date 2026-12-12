/**
 * 爆款雷达视图（radar.js）
 * 支持候选卡片/表格双视图、多维筛选排序、批量勾选与行内路由编辑写回、inbox.txt 编辑校验、radar CLI 触发及 radar.html 预览
 */

import {
  apiFetch,
  clearEl,
  copyText,
  createIframePreviewBox,
  el,
  formatAge,
  formatNum,
  formatTime,
  ROUTE_LABELS,
  safeHttpUrl,
  showToast,
  SOURCE_LABELS,
  triggerTask,
  updateNavBadges,
} from "/static/app.js";

const ROUTE_OPTIONS = [
  { value: "overseas_to_cn", label: "海外→国内" },
  { value: "cn_to_overseas", label: "国内→海外" },
  { value: "track_a_inspiration", label: "轨道A灵感" },
];

export async function renderRadarView(container, ctx) {
  const state = {
    candidates: [],
    lastRun: null,
    seenCount: 0,
    radarHtmlUrl: null,
    inbox: { exists: false, content: "", url_count: 0, urls: [] },
    // 跟踪未保存修改：id -> { selected, route }
    dirtyMap: new Map(),
    // 筛选与视图状态
    viewMode: "card", // card | table
    filterSource: "",
    filterRoute: "",
    filterSelected: "all", // all | selected | unselected | dirty
    keyword: "",
    sortBy: "score",
    showRadarIframe: false,
    showInboxEditor: false,
  };

  async function fetchRadarData() {
    const data = await apiFetch("/api/radar");
    state.candidates = Array.isArray(data.candidates) ? data.candidates : [];
    state.lastRun = data.last_run || null;
    state.seenCount = data.seen_count ?? 0;
    state.radarHtmlUrl = data.radar_html_url || null;
    state.inbox = data.inbox || { exists: false, content: "", url_count: 0, urls: [] };
    state.dirtyMap.clear();
    updateNavBadges({ candidatesSelected: data.selected_count ?? 0 });
  }

  function getEffectiveItem(item) {
    const patch = state.dirtyMap.get(item.id);
    if (!patch) return item;
    return { ...item, ...patch };
  }

  function setFieldEdit(item, field, value) {
    const prev = state.dirtyMap.get(item.id) || {
      selected: Boolean(item.selected),
      route: item.route,
    };
    const next = { ...prev, [field]: value };
    if (next.selected === Boolean(item.selected) && next.route === item.route) {
      state.dirtyMap.delete(item.id);
    } else {
      state.dirtyMap.set(item.id, next);
    }
  }

  function getVisibleList() {
    const kw = state.keyword.trim().toLowerCase();
    const list = state.candidates.filter((raw) => {
      const c = getEffectiveItem(raw);
      if (state.filterSource && c.source !== state.filterSource) return false;
      if (state.filterRoute && c.route !== state.filterRoute) return false;
      if (state.filterSelected === "selected" && !c.selected) return false;
      if (state.filterSelected === "unselected" && c.selected) return false;
      if (state.filterSelected === "dirty" && !state.dirtyMap.has(c.id)) return false;
      if (kw) {
        const hay = `${c.title || ""} ${c.author || ""} ${c.id || ""} ${(c.tags || []).join(" ")}`.toLowerCase();
        if (!hay.includes(kw)) return false;
      }
      return true;
    });

    const keyFn = {
      score: (c) => Number(c.score) || 0,
      ratio: (c) => Number((c.metrics || {}).ratio) || 0,
      views: (c) => Number((c.metrics || {}).views) || 0,
      date: (c) => Date.parse(c.published_at) || 0,
    }[state.sortBy] || ((c) => Number(c.score) || 0);

    return list.sort((a, b) => keyFn(b) - keyFn(a));
  }

  async function saveChanges() {
    if (state.dirtyMap.size === 0) {
      showToast("当前没有待保存的修改", "info");
      return;
    }
    const updates = [];
    for (const [id, patch] of state.dirtyMap.entries()) {
      updates.push({ id, selected: patch.selected, route: patch.route });
    }
    try {
      const res = await apiFetch("/api/radar/candidates", {
        method: "PATCH",
        body: { updates },
      });
      showToast(`已保存 ${res.updated ?? updates.length} 条变更（当前已勾选 ${res.selected_count ?? 0} 条）`, "ok");
      await fetchRadarData();
      render();
    } catch (err) {
      const detail = err.details && err.details.length ? `：${err.details.join("；")}` : "";
      showToast(`保存失败：${err.message}${detail}`, "danger", 5000);
    }
  }

  function validateInboxLines(text) {
    const lines = String(text || "").replace(/\r\n/g, "\n").split("\n");
    const errors = [];
    let urlCount = 0;
    lines.forEach((line, idx) => {
      const t = line.trim();
      if (!t || t.startsWith("#")) return;
      if (!/^https?:\/\/\S+$/i.test(t)) {
        errors.push(`第 ${idx + 1} 行格式非法（需为 http:// 或 https:// 开头且不含空白字符）`);
      } else {
        urlCount += 1;
      }
    });
    return { errors, urlCount };
  }

  function renderTopCommandBar() {
    // 运行参数状态
    const srcYouTube = el("input", { type: "checkbox", checked: true });
    const srcBili = el("input", { type: "checkbox", checked: true });
    const srcReddit = el("input", { type: "checkbox", checked: false });
    const srcManual = el("input", { type: "checkbox", checked: true });
    const chkOffline = el("input", { type: "checkbox", checked: true });
    const inputLimit = el("input", { type: "number", value: "30", min: "1", max: "200", style: { width: "74px" } });

    const runBar = el("section", { className: "panel" }, [
      el("div", { className: "panel-header" }, [
        el("div", {}, [
          el("h2", { className: "panel-title", text: "雷达采集与静态页生成" }),
          el("div", {
            className: "panel-sub",
            text: state.lastRun
              ? `上次运行：${formatTime(state.lastRun.time)} · 模式：${state.lastRun.offline ? "离线演示" : "在线采集"} · 已去重记录 ${state.seenCount} 条`
              : `已去重记录 ${state.seenCount} 条 · 勾选「离线演示」可零外网直接跑通流程`,
          }),
        ]),
        el("div", { style: { display: "flex", gap: "8px", flexWrap: "wrap" } }, [
          el(
            "button",
            {
              className: "btn btn-primary btn-sm",
              type: "button",
              onClick: () => {
                const sources = [];
                if (srcYouTube.checked) sources.push("youtube");
                if (srcBili.checked) sources.push("bilibili");
                if (srcReddit.checked) sources.push("reddit");
                if (srcManual.checked) sources.push("manual");
                const limitVal = Math.min(200, Math.max(1, Number(inputLimit.value) || 30));
                triggerTask("radar.run", {
                  sources: sources.length ? sources : ["youtube", "bilibili"],
                  limit: limitVal,
                  dry_run: chkOffline.checked,
                });
              },
            },
            "运行爆款雷达 (radar run)"
          ),
          el(
            "button",
            {
              className: "btn btn-secondary btn-sm",
              type: "button",
              onClick: () => triggerTask("radar.render", {}),
            },
            "重新生成 radar.html"
          ),
          state.radarHtmlUrl
            ? el(
                "button",
                {
                  className: "btn btn-ghost btn-sm",
                  type: "button",
                  onClick: () => {
                    state.showRadarIframe = !state.showRadarIframe;
                    render();
                  },
                },
                state.showRadarIframe ? "收起 radar.html 预览" : "预览 radar.html"
              )
            : null,
          el(
            "button",
            {
              className: `btn btn-sm ${state.showInboxEditor ? "btn-primary" : "btn-secondary"}`,
              type: "button",
              onClick: () => {
                state.showInboxEditor = !state.showInboxEditor;
                render();
              },
            },
            `手动链接 inbox.txt (${state.inbox.url_count ?? 0})`
          ),
        ]),
      ]),
      el("div", { style: { display: "flex", flexWrap: "wrap", gap: "12px", alignItems: "center" } }, [
        el("span", { className: "inline-label", text: "来源：" }),
        el("label", { className: "chk-label" }, [srcYouTube, "YouTube"]),
        el("label", { className: "chk-label" }, [srcBili, "Bilibili"]),
        el("label", { className: "chk-label" }, [srcReddit, "Reddit"]),
        el("label", { className: "chk-label" }, [srcManual, "手动链接"]),
        el("label", { className: "inline-label" }, ["上限", inputLimit]),
        el("label", { className: "chk-label" }, [chkOffline, "离线演示 (--offline-sample)"]),
      ]),
    ]);

    if (state.showRadarIframe && state.radarHtmlUrl) {
      runBar.appendChild(
        createIframePreviewBox({
          url: state.radarHtmlUrl,
          title: "radar.html 选品页",
          noticeText: "同源受控预览 workspace/01_inbox/radar.html（如需直接写回磁盘，请在上方控制台列表勾选并保存）。",
          onClose: () => {
            state.showRadarIframe = false;
            render();
          },
        })
      );
    }

    return runBar;
  }

  function renderInboxPanel() {
    if (!state.showInboxEditor) return null;
    const textarea = el("textarea", {
      rows: 7,
      className: "mono",
      placeholder: "# 每行一个视频链接，支持 # 注释\n# https://www.youtube.com/shorts/xxxxxxxxxxx",
      value: state.inbox.content || "",
    });
    const statusBox = el("div", { style: { marginTop: "8px", fontSize: "12px" } });

    const refreshLiveCheck = () => {
      const { errors, urlCount } = validateInboxLines(textarea.value);
      clearEl(statusBox);
      if (errors.length > 0) {
        statusBox.appendChild(el("div", { className: "alert danger", text: errors.join("；") }));
      } else {
        statusBox.appendChild(
          el("span", {
            className: "badge ok",
            text: `格式校验通过 · 有效链接 ${urlCount} 条${state.inbox.exists ? "" : "（保存后将新建 inbox.txt）"}`,
          })
        );
      }
      return errors.length === 0;
    };

    textarea.addEventListener("input", refreshLiveCheck);
    refreshLiveCheck();

    return el("section", { className: "panel" }, [
      el("div", { className: "panel-header" }, [
        el("div", {}, [
          el("h3", { className: "panel-title", text: "手动待加工链接（workspace/01_inbox/inbox.txt）" }),
          el("div", {
            className: "panel-sub",
            text: state.inbox.exists ? "已存在 inbox.txt，支持直接修改并原子写回" : "当前文件尚未创建，输入链接保存后将自动创建",
          }),
        ]),
        el("div", { style: { display: "flex", gap: "8px" } }, [
          el(
            "button",
            {
              className: "btn btn-primary btn-sm",
              type: "button",
              onClick: async () => {
                if (!refreshLiveCheck()) {
                  showToast("请先修正格式错误的行再保存", "warn");
                  return;
                }
                try {
                  const res = await apiFetch("/api/radar/inbox", {
                    method: "PUT",
                    body: { content: textarea.value },
                  });
                  state.inbox = {
                    exists: true,
                    content: textarea.value,
                    url_count: res.url_count ?? 0,
                    urls: res.urls || [],
                  };
                  showToast(`inbox.txt 已保存（有效链接 ${state.inbox.url_count} 条）`, "ok");
                  render();
                } catch (err) {
                  const detail = err.details && err.details.length ? `：${err.details.join("；")}` : "";
                  showToast(`保存失败：${err.message}${detail}`, "danger", 5000);
                }
              },
            },
            "校验并保存 inbox.txt"
          ),
          el(
            "button",
            {
              className: "btn btn-ghost btn-sm",
              type: "button",
              onClick: () => {
                state.showInboxEditor = false;
                render();
              },
            },
            "收起"
          ),
        ]),
      ]),
      textarea,
      statusBox,
    ]);
  }

  function renderFilterToolbar(visibleList) {
    const selSource = el("select", {
      onChange: (e) => {
        state.filterSource = e.target.value;
        render();
      },
    }, [
      el("option", { value: "", text: "全部来源" }),
      ...Object.entries(SOURCE_LABELS).map(([k, v]) =>
        el("option", { value: k, text: v, selected: state.filterSource === k })
      ),
    ]);

    const selRoute = el("select", {
      onChange: (e) => {
        state.filterRoute = e.target.value;
        render();
      },
    }, [
      el("option", { value: "", text: "全部路由" }),
      ...ROUTE_OPTIONS.map((r) =>
        el("option", { value: r.value, text: r.label, selected: state.filterRoute === r.value })
      ),
    ]);

    const selChosen = el("select", {
      onChange: (e) => {
        state.filterSelected = e.target.value;
        render();
      },
    }, [
      el("option", { value: "all", text: "全部勾选状态", selected: state.filterSelected === "all" }),
      el("option", { value: "selected", text: "仅看已勾选", selected: state.filterSelected === "selected" }),
      el("option", { value: "unselected", text: "仅看未勾选", selected: state.filterSelected === "unselected" }),
      el("option", { value: "dirty", text: "仅看未保存改动", selected: state.filterSelected === "dirty" }),
    ]);

    const selSort = el("select", {
      onChange: (e) => {
        state.sortBy = e.target.value;
        render();
      },
    }, [
      el("option", { value: "score", text: "按综合评分 ↓", selected: state.sortBy === "score" }),
      el("option", { value: "ratio", text: "按播放/粉丝比 ↓", selected: state.sortBy === "ratio" }),
      el("option", { value: "views", text: "按播放量 ↓", selected: state.sortBy === "views" }),
      el("option", { value: "date", text: "按发布时间 ↓", selected: state.sortBy === "date" }),
    ]);

    const kwInput = el("input", {
      type: "search",
      placeholder: "搜索标题 / 作者 / 标签...",
      value: state.keyword,
      style: { width: "200px" },
      onInput: (e) => {
        state.keyword = e.target.value;
        render();
      },
    });

    const totalSelected = state.candidates.filter((c) => getEffectiveItem(c).selected).length;
    const dirtyCount = state.dirtyMap.size;

    return el("div", { className: "toolbar" }, [
      selSource,
      selRoute,
      selChosen,
      selSort,
      kwInput,
      el("span", { className: "badge accent", text: `显示 ${visibleList.length} / ${state.candidates.length}` }),
      el("span", { className: "badge ok", text: `已选 ${totalSelected} 条` }),
      dirtyCount > 0
        ? el("span", { className: "badge warn", text: `未保存改动 ${dirtyCount} 条` })
        : null,
      el("span", { className: "spacer" }),
      el(
        "button",
        {
          className: "btn btn-ghost btn-sm",
          type: "button",
          onClick: () => {
            visibleList.forEach((item) => setFieldEdit(item, "selected", true));
            render();
          },
        },
        "全选当前筛选"
      ),
      el(
        "button",
        {
          className: "btn btn-ghost btn-sm",
          type: "button",
          onClick: () => {
            visibleList.forEach((item) => setFieldEdit(item, "selected", false));
            render();
          },
        },
        "取消当前筛选"
      ),
      el(
        "button",
        {
          className: "btn btn-secondary btn-sm",
          type: "button",
          onClick: () => {
            const urls = state.candidates
              .map(getEffectiveItem)
              .filter((c) => c.selected)
              .map((c) => c.url);
            copyText(urls.join("\n"), `已选 ${urls.length} 条链接`);
          },
        },
        "复制已选链接"
      ),
      el(
        "button",
        {
          className: "btn btn-secondary btn-sm",
          type: "button",
          onClick: () => {
            state.viewMode = state.viewMode === "card" ? "table" : "card";
            render();
          },
        },
        state.viewMode === "card" ? "切换表格视图" : "切换卡片视图"
      ),
      el(
        "button",
        {
          className: `btn btn-sm ${dirtyCount > 0 ? "btn-ok" : "btn-primary"}`,
          type: "button",
          disabled: dirtyCount === 0,
          onClick: saveChanges,
        },
        dirtyCount > 0 ? `保存改动 (${dirtyCount})` : "已同步磁盘"
      ),
    ]);
  }

  function renderCardGrid(visibleList) {
    if (visibleList.length === 0) {
      return el("div", { className: "empty-state", text: "没有符合当前筛选条件的候选视频。可尝试重置筛选或运行雷达离线演示。" });
    }

    const grid = el("div", { className: "grid-auto" });
    for (const raw of visibleList) {
      const c = getEffectiveItem(raw);
      const m = c.metrics || {};
      const isDirty = state.dirtyMap.has(c.id);

      const coverBox = el("div", { className: "radar-cover" });
      const thumbUrl = safeHttpUrl(c.thumbnail, "");
      if (thumbUrl) {
        const img = el("img", {
          src: thumbUrl,
          alt: c.title || "视频封面",
          loading: "lazy",
          referrerPolicy: "no-referrer",
        });
        img.addEventListener("error", () => {
          img.remove();
          coverBox.appendChild(el("span", { style: { fontSize: "22px" }, text: "▶ 封面加载失败" }));
        });
        coverBox.appendChild(img);
      } else {
        coverBox.appendChild(el("span", { style: { fontSize: "22px" }, text: "▶ 无封面" }));
      }

      const chk = el("input", {
        type: "checkbox",
        className: "radar-chk",
        checked: Boolean(c.selected),
        title: "勾选进入待渲染候选",
        onChange: (e) => {
          setFieldEdit(raw, "selected", e.target.checked);
          render();
        },
      });
      coverBox.appendChild(chk);
      coverBox.appendChild(el("span", { className: "radar-score", text: Number(c.score || 0).toFixed(1) }));

      const linkUrl = safeHttpUrl(c.url, "#");
      const titleLink = el(
        "a",
        {
          className: "radar-title",
          href: linkUrl,
          target: "_blank",
          rel: "noopener noreferrer",
          title: c.title || c.url,
          text: c.title || c.url,
        }
      );

      const metaDiv = el("div", { className: "radar-meta" }, [
        m.ratio ? el("span", { text: `比值 ${Number(m.ratio).toFixed(2)}` }) : null,
        m.views ? el("span", { text: `播放 ${formatNum(m.views)}` }) : null,
        el("span", { text: `赞 ${formatNum(m.likes)}` }),
        m.followers ? el("span", { text: `粉 ${formatNum(m.followers)}` }) : null,
        c.duration_sec ? el("span", { text: `${c.duration_sec}s` }) : null,
        formatAge(c.published_at) ? el("span", { text: formatAge(c.published_at) }) : null,
        c.author ? el("span", { text: `作者：${c.author}` }) : null,
      ]);

      const tagsDiv = el("div", { className: "radar-tags" }, [
        el("span", { className: "badge accent", text: SOURCE_LABELS[c.source] || c.source }),
        isDirty ? el("span", { className: "badge warn", text: "未保存" }) : null,
        ...(Array.isArray(c.tags) ? c.tags.slice(0, 4) : []).map((t) =>
          el("span", {
            className: `badge ${t === "track_a_inspiration" ? "purple" : ""}`,
            text: t === "track_a_inspiration" ? "可作轨道A灵感" : t,
          })
        ),
      ]);

      const routeSelect = el(
        "select",
        {
          className: "select-sm",
          title: "调整路由方向",
          onChange: (e) => {
            setFieldEdit(raw, "route", e.target.value);
            render();
          },
        },
        ROUTE_OPTIONS.map((opt) =>
          el("option", { value: opt.value, text: opt.label, selected: c.route === opt.value })
        )
      );

      const card = el(
        "article",
        { className: `radar-card${c.selected ? " selected" : ""}${isDirty ? " dirty" : ""}` },
        [
          coverBox,
          el("div", { className: "radar-body" }, [
            titleLink,
            metaDiv,
            tagsDiv,
            el("div", { className: "radar-card-foot" }, [
              el("span", { className: "mono", style: { fontSize: "11px", color: "var(--text-dim)" }, text: c.id }),
              routeSelect,
            ]),
          ]),
        ]
      );
      grid.appendChild(card);
    }
    return grid;
  }

  function renderTableView(visibleList) {
    if (visibleList.length === 0) {
      return el("div", { className: "empty-state", text: "没有符合当前筛选条件的候选视频。" });
    }
    const tbody = el("tbody");
    for (const raw of visibleList) {
      const c = getEffectiveItem(raw);
      const m = c.metrics || {};
      const isDirty = state.dirtyMap.has(c.id);
      const linkUrl = safeHttpUrl(c.url, "#");

      const chk = el("input", {
        type: "checkbox",
        checked: Boolean(c.selected),
        onChange: (e) => {
          setFieldEdit(raw, "selected", e.target.checked);
          render();
        },
      });
      const routeSel = el(
        "select",
        {
          className: "select-sm",
          onChange: (e) => {
            setFieldEdit(raw, "route", e.target.value);
            render();
          },
        },
        ROUTE_OPTIONS.map((opt) =>
          el("option", { value: opt.value, text: opt.label, selected: c.route === opt.value })
        )
      );

      tbody.appendChild(
        el("tr", { className: isDirty ? "row-dirty" : "" }, [
          el("td", {}, chk),
          el("td", {}, el("strong", { text: Number(c.score || 0).toFixed(1) })),
          el("td", {}, el("span", { className: "badge accent", text: SOURCE_LABELS[c.source] || c.source })),
          el("td", { style: { maxWidth: "340px" } }, [
            el("a", {
              href: linkUrl,
              target: "_blank",
              rel: "noopener noreferrer",
              text: c.title || c.url,
              style: { fontWeight: "600", display: "block" },
            }),
            el("span", { className: "mono", style: { fontSize: "11px", color: "var(--text-dim)" }, text: c.id }),
          ]),
          el("td", { text: c.author || "—" }),
          el("td", { text: formatNum(m.views) }),
          el("td", { text: m.ratio ? Number(m.ratio).toFixed(2) : "—" }),
          el("td", { text: c.duration_sec ? `${c.duration_sec}s` : "—" }),
          el("td", {}, routeSel),
        ])
      );
    }

    return el("div", { className: "table-wrap" }, [
      el("table", { className: "data-table" }, [
        el("thead", {}, [
          el("tr", {}, [
            el("th", { text: "选" }),
            el("th", { text: "评分" }),
            el("th", { text: "来源" }),
            el("th", { text: "标题 / ID" }),
            el("th", { text: "作者" }),
            el("th", { text: "播放" }),
            el("th", { text: "比值" }),
            el("th", { text: "时长" }),
            el("th", { text: "路由" }),
          ]),
        ]),
        tbody,
      ]),
    ]);
  }

  function render() {
    clearEl(container);
    const visibleList = getVisibleList();
    container.appendChild(renderTopCommandBar());
    const inboxPanel = renderInboxPanel();
    if (inboxPanel) container.appendChild(inboxPanel);
    container.appendChild(renderFilterToolbar(visibleList));
    container.appendChild(state.viewMode === "card" ? renderCardGrid(visibleList) : renderTableView(visibleList));
  }

  await fetchRadarData();
  render();

  ctx.onTaskFinished((task) => {
    if (task.action === "radar.run" || task.action === "radar.render") {
      fetchRadarData().then(render).catch(() => {});
    }
  });
}
