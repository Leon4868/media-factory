/**
 * 规则怪谈小说 & AI 漫剧视图（novel.js）
 * 支持多系列切换、动态集数选择（绝不硬编码 ep01）、世界观规则锁、分集大纲、安全 Markdown 阅读器、分镜与 Flow 抽卡预览
 */

import {
  apiFetch,
  clearEl,
  copyText,
  createIframePreviewBox,
  el,
  renderSafeMarkdown,
  safeHttpUrl,
  showToast,
  triggerTask,
} from "/static/app.js";

const SUB_TABS = [
  { id: "bible", label: "世界观与规则锁" },
  { id: "outline", label: "分集大纲" },
  { id: "chapter", label: "章节正文阅读" },
  { id: "storyboard", label: "分镜与 Flow 抽卡" },
];

export async function renderNovelView(container, ctx) {
  const state = {
    seriesList: [],
    selectedSeries: "",
    detail: null,
    selectedEp: 1,
    activeTab: "bible",
    showHelperIframe: false,
    offlineMode: false,
  };

  async function loadSeriesList() {
    const data = await apiFetch("/api/novel/series");
    state.seriesList = Array.isArray(data.series) ? data.series : [];
    if (!state.selectedSeries || !state.seriesList.some((s) => s.series_id === state.selectedSeries)) {
      const first = state.seriesList[0];
      state.selectedSeries = first ? first.series_id : "";
    }
  }

  function collectAvailableEpisodes(detail) {
    const eps = new Set();
    if (detail) {
      (Array.isArray(detail.chapters) ? detail.chapters : []).forEach((c) => {
        if (typeof c.ep === "number") eps.add(c.ep);
      });
      (Array.isArray(detail.storyboards) ? detail.storyboards : []).forEach((s) => {
        if (typeof s.ep === "number") eps.add(s.ep);
      });
      (Array.isArray(detail.outline) ? detail.outline : []).forEach((o) => {
        if (typeof o.ep === "number") eps.add(o.ep);
      });
    }
    if (eps.size === 0) return [1];
    return Array.from(eps).sort((a, b) => a - b);
  }

  async function loadSeriesDetail(seriesId) {
    if (!seriesId) {
      state.detail = null;
      return;
    }
    const detail = await apiFetch(`/api/novel/series/${encodeURIComponent(seriesId)}`);
    state.detail = detail;
    const availEps = collectAvailableEpisodes(detail);
    if (!availEps.includes(state.selectedEp)) {
      // 优先选择已有章节或分镜的第一集，否则第一条可用集数
      const ch0 = (detail.chapters || [])[0];
      const sb0 = (detail.storyboards || [])[0];
      state.selectedEp = (ch0 && ch0.ep) || (sb0 && sb0.ep) || availEps[0];
    }
  }

  function renderHeaderBar() {
    const availEps = collectAvailableEpisodes(state.detail);
    const chaptersMap = new Map((state.detail?.chapters || []).map((c) => [c.ep, c]));
    const sbMap = new Map((state.detail?.storyboards || []).map((s) => [s.ep, s]));

    const seriesSel = el(
      "select",
      {
        onChange: async (e) => {
          state.selectedSeries = e.target.value;
          state.showHelperIframe = false;
          await loadSeriesDetail(state.selectedSeries);
          render();
        },
      },
      state.seriesList.length
        ? state.seriesList.map((s) =>
            el("option", {
              value: s.series_id,
              text: `${s.title_zh || s.series_id} (${s.chapter_count ?? 0}章 / ${s.storyboard_count ?? 0}镜)`,
              selected: s.series_id === state.selectedSeries,
            })
          )
        : [el("option", { value: "", text: "暂无连载项目" })]
    );

    const epSel = el(
      "select",
      {
        onChange: (e) => {
          state.selectedEp = Number(e.target.value) || 1;
          state.showHelperIframe = false;
          render();
        },
      },
      availEps.map((epNum) => {
        const epTag = `第 ${String(epNum).padStart(2, "0")} 集`;
        const marks = [];
        if (chaptersMap.has(epNum)) marks.push("正文");
        if (sbMap.has(epNum)) marks.push("分镜");
        return el("option", {
          value: String(epNum),
          text: marks.length ? `${epTag} [${marks.join("+")}]` : `${epTag} [仅大纲]`,
          selected: state.selectedEp === epNum,
        });
      })
    );

    const chkOffline = el("input", {
      type: "checkbox",
      checked: state.offlineMode,
      onChange: (e) => {
        state.offlineMode = Boolean(e.target.checked);
      },
    });

    return el("section", { className: "panel" }, [
      el("div", { className: "panel-header" }, [
        el("div", { style: { display: "flex", flexWrap: "wrap", gap: "10px", alignItems: "center" } }, [
          el("label", { className: "inline-label" }, ["连载系列", seriesSel]),
          el("label", { className: "inline-label" }, ["当前集数", epSel]),
          el("label", { className: "chk-label" }, [chkOffline, "离线规则模式 (--offline)"]),
        ]),
        el(
          "button",
          {
            className: "btn btn-ghost btn-xs",
            type: "button",
            onClick: () => triggerTask("novel.selftest", {}),
          },
          "运行离线自测 (novel selftest)"
        ),
      ]),
      el("div", { style: { display: "flex", flexWrap: "wrap", gap: "8px" } }, [
        el(
          "button",
          {
            className: "btn btn-secondary btn-sm",
            type: "button",
            onClick: () => {
              if (!state.selectedSeries) return showToast("请先选择系列", "warn");
              triggerTask("novel.outline", {
                series: state.selectedSeries,
                episodes: state.detail?.bible?.planned_episodes || 10,
                offline: chkOffline.checked,
              });
            },
          },
          "生成/更新大纲 (outline)"
        ),
        el(
          "button",
          {
            className: "btn btn-primary btn-sm",
            type: "button",
            onClick: () => {
              if (!state.selectedSeries) return showToast("请先选择系列", "warn");
              triggerTask("novel.write", {
                series: state.selectedSeries,
                ep: state.selectedEp,
                offline: chkOffline.checked,
              });
            },
          },
          `撰写第 ${state.selectedEp} 集正文 (write)`
        ),
        el(
          "button",
          {
            className: "btn btn-secondary btn-sm",
            type: "button",
            onClick: () => {
              if (!state.selectedSeries) return showToast("请先选择系列", "warn");
              triggerTask("novel.storyboard", {
                series: state.selectedSeries,
                ep: state.selectedEp,
                shots: 6,
                offline: chkOffline.checked,
              });
            },
          },
          `拆解第 ${state.selectedEp} 集分镜 (storyboard)`
        ),
        el(
          "button",
          {
            className: "btn btn-ok btn-sm",
            type: "button",
            onClick: () => {
              if (!state.selectedSeries) return showToast("请先选择系列", "warn");
              triggerTask("novel.assemble", {
                series: state.selectedSeries,
                ep: state.selectedEp,
              });
            },
          },
          `合成第 ${state.selectedEp} 集成片 (assemble)`
        ),
      ]),
    ]);
  }

  function renderTabsBar() {
    return el(
      "div",
      { className: "tabs" },
      SUB_TABS.map((t) =>
        el(
          "button",
          {
            className: `tab-btn${state.activeTab === t.id ? " active" : ""}`,
            type: "button",
            onClick: () => {
              state.activeTab = t.id;
              render();
            },
          },
          t.label
        )
      )
    );
  }

  function renderBibleTab(bible) {
    if (!bible || Object.keys(bible).length === 0) {
      return el("div", { className: "empty-state", text: "当前系列暂无 bible.json 设定集。" });
    }
    const rules = Array.isArray(bible.surface_rules) ? bible.surface_rules : [];
    return el("div", {}, [
      el("section", { className: "panel" }, [
        el("div", { className: "panel-header" }, [
          el("div", {}, [
            el("h2", { className: "panel-title", text: bible.title_zh || bible.series_id }),
            el("div", { className: "panel-sub", text: `${bible.title_en || ""} · 规划 ${bible.planned_episodes || 10} 集` }),
          ]),
          el("span", { className: "badge purple", text: `series_id: ${bible.series_id || state.selectedSeries}` }),
        ]),
        el("p", { style: { margin: "0 0 12px" }, text: bible.premise || "暂无核心前提" }),
        el("div", { className: "alert warn" }, [
          el("strong", { text: "隐藏真相（状态机底层逻辑）：" }),
          el("span", { text: bible.hidden_truth || "—" }),
        ]),
      ]),
      el("section", { className: "panel" }, [
        el("h3", { className: "panel-title", style: { marginBottom: "10px" }, text: "表面守则锁（Surface Rules）" }),
        rules.length
          ? el(
              "div",
              { style: { display: "flex", flexDirection: "column", gap: "8px" } },
              rules.map((r) =>
                el("div", { className: "list-item", style: { cursor: "default" } }, [
                  el("span", { text: r }),
                ])
              )
            )
          : el("div", { className: "empty-state", text: "暂无守则条文" }),
      ]),
      el("section", { className: "panel" }, [
        el("div", { className: "panel-header" }, [
          el("h3", { className: "panel-title", text: "全剧统一视觉锚点（Visual Anchor）" }),
          el(
            "button",
            {
              className: "btn btn-primary btn-xs",
              type: "button",
              onClick: () => copyText(bible.visual_anchor || "", "Visual Anchor"),
            },
            "一键复制 Visual Anchor"
          ),
        ]),
        el("div", { className: "code-box", text: bible.visual_anchor || "—" }),
      ]),
    ]);
  }

  function renderOutlineTab(outline) {
    if (!Array.isArray(outline) || outline.length === 0) {
      return el("div", { className: "empty-state", text: "暂无 outline.json 分集大纲，可点击上方「生成/更新大纲」。" });
    }
    return el(
      "div",
      { className: "grid-2" },
      outline.map((item) =>
        el(
          "article",
          {
            className: "panel",
            style: {
              marginBottom: "0",
              borderColor: item.ep === state.selectedEp ? "var(--accent)" : undefined,
            },
          },
          [
            el("div", { className: "panel-header" }, [
              el("div", {}, [
                el("strong", { text: `第 ${item.ep} 集 · ${item.title_zh || ""}` }),
                el("div", { className: "panel-sub", text: item.title_en || "" }),
              ]),
              item.focus_rule ? el("span", { className: "badge accent", text: item.focus_rule }) : null,
            ]),
            el("p", { style: { margin: "0 0 10px", fontSize: "13px" }, text: item.plot_summary || "" }),
            item.cliffhanger
              ? el("div", { className: "alert warn", style: { marginBottom: "10px", fontSize: "12px" } }, [
                  el("strong", { text: "结尾悬念：" }),
                  el("span", { text: item.cliffhanger }),
                ])
              : null,
            el("div", { style: { display: "flex", gap: "8px" } }, [
              el(
                "button",
                {
                  className: "btn btn-secondary btn-xs",
                  type: "button",
                  onClick: () => {
                    state.selectedEp = item.ep;
                    state.activeTab = "chapter";
                    render();
                  },
                },
                "查看正文"
              ),
              el(
                "button",
                {
                  className: "btn btn-ghost btn-xs",
                  type: "button",
                  onClick: () => {
                    state.selectedEp = item.ep;
                    state.activeTab = "storyboard";
                    render();
                  },
                },
                "查看分镜"
              ),
            ]),
          ]
        )
      )
    );
  }

  function renderChapterTab(chapters) {
    const ch = (chapters || []).find((c) => c.ep === state.selectedEp);
    if (!ch) {
      return el("div", { className: "empty-state" }, [
        el("p", { text: `第 ${state.selectedEp} 集尚未生成正文文件。` }),
        el(
          "button",
          {
            className: "btn btn-primary btn-sm",
            type: "button",
            onClick: () => triggerTask("novel.write", { series: state.selectedSeries, ep: state.selectedEp, offline: state.offlineMode }),
          },
          `生成第 ${state.selectedEp} 集正文`
        ),
      ]);
    }

    const reader = el("div", { className: "md-reader" });
    // renderSafeMarkdown 已对全文进行严格 HTML 转义，防止 XSS
    reader.innerHTML = renderSafeMarkdown(ch.content || "");

    return el("section", { className: "panel" }, [
      el("div", { className: "panel-header" }, [
        el("div", {}, [
          el("h3", { className: "panel-title", text: `第 ${ch.ep} 集正文 · ${ch.filename}` }),
          el("div", { className: "panel-sub", text: `字符统计：${ch.char_count ?? (ch.content || "").length} 字` }),
        ]),
        el(
          "button",
          {
            className: "btn btn-secondary btn-xs",
            type: "button",
            onClick: () => copyText(ch.content || "", `第 ${ch.ep} 集正文`),
          },
          "复制全文 Markdown"
        ),
      ]),
      reader,
    ]);
  }

  function renderStoryboardTab(storyboards) {
    const sbEntry = (storyboards || []).find((s) => s.ep === state.selectedEp);
    if (!sbEntry) {
      return el("div", { className: "empty-state" }, [
        el("p", { text: `第 ${state.selectedEp} 集尚未拆解分镜脚本。` }),
        el(
          "button",
          {
            className: "btn btn-primary btn-sm",
            type: "button",
            onClick: () =>
              triggerTask("novel.storyboard", { series: state.selectedSeries, ep: state.selectedEp, shots: 6, offline: state.offlineMode }),
          },
          `生成第 ${state.selectedEp} 集分镜`
        ),
      ]);
    }

    const sb = sbEntry.data || {};
    const shots = Array.isArray(sb.shots) ? sb.shots : [];
    const clips = Array.isArray(sbEntry.clips) ? sbEntry.clips : [];

    const wrapper = el("div", {});

    // 顶部信息与 helper.html 开关
    const headerPanel = el("section", { className: "panel" }, [
      el("div", { className: "panel-header" }, [
        el("div", {}, [
          el("h3", { className: "panel-title", text: `${sb.title_zh || sbEntry.filename} (${sb.title_en || ""})` }),
          el("div", { className: "panel-sub", text: sb.desc_zh || "" }),
        ]),
        el("div", { style: { display: "flex", gap: "8px", flexWrap: "wrap" } }, [
          el("span", { className: "badge accent", text: `共 ${shots.length} 镜` }),
          el("span", { className: `badge ${clips.length ? "ok" : "warn"}`, text: `已入库片段 ${clips.length}` }),
          sbEntry.helper_html_url
            ? el(
                "button",
                {
                  className: `btn btn-sm ${state.showHelperIframe ? "btn-primary" : "btn-secondary"}`,
                  type: "button",
                  onClick: () => {
                    state.showHelperIframe = !state.showHelperIframe;
                    render();
                  },
                },
                state.showHelperIframe ? "收起 Flow 抽卡助手" : "内嵌预览 Flow 抽卡助手"
              )
            : null,
        ]),
      ]),
      Array.isArray(sb.tags_zh) && sb.tags_zh.length
        ? el(
            "div",
            { style: { display: "flex", flexWrap: "wrap", gap: "6px" } },
            sb.tags_zh.map((t) => el("span", { className: "badge", text: t }))
          )
        : null,
    ]);

    if (state.showHelperIframe && sbEntry.helper_html_url) {
      headerPanel.appendChild(
        createIframePreviewBox({
          url: sbEntry.helper_html_url,
          title: `ep${String(state.selectedEp).padStart(2, "0")}_helper.html`,
          noticeText: "同源沙箱预览 Flow 分镜抽卡助手（sandbox=\"allow-scripts allow-same-origin\"，抽卡进度保存在本地浏览器）。",
          onClose: () => {
            state.showHelperIframe = false;
            render();
          },
        })
      );
    }
    wrapper.appendChild(headerPanel);

    // 匹配分镜片段视频（按文件名匹配）
    const clipUrlByName = new Map(clips.map((c) => [c.filename, c.url]));

    for (const shot of shots) {
      const matchedUrl = safeHttpUrl(
        clipUrlByName.get(shot.filename) ||
          (clips[shot.shot_index - 1] ? clips[shot.shot_index - 1].url : ""),
        ""
      );

      wrapper.appendChild(
        el("section", { className: "panel" }, [
          el("div", { className: "panel-header" }, [
            el("div", {}, [
              el("strong", { text: `镜头 ${shot.shot_index} · ${shot.beat || ""}` }),
              el("div", { className: "panel-sub", text: shot.scene_zh || "" }),
            ]),
            el("div", { style: { display: "flex", gap: "8px", alignItems: "center" } }, [
              shot.filename ? el("code", { className: "badge accent", text: shot.filename }) : null,
              el(
                "button",
                {
                  className: "btn btn-primary btn-xs",
                  type: "button",
                  onClick: () => copyText(shot.veo_prompt || "", `镜头 ${shot.shot_index} Veo Prompt`),
                },
                "复制 Veo Prompt"
              ),
            ]),
          ]),
          el("div", { className: "grid-2" }, [
            el("div", { style: { display: "flex", flexDirection: "column", gap: "8px" } }, [
              el("div", { className: "code-box", text: shot.veo_prompt || "" }),
              el("div", { style: { fontSize: "13px" } }, [
                el("strong", { text: "中文旁白：" }),
                el("span", { text: shot.narration_zh || "—" }),
              ]),
              el("div", { style: { fontSize: "13px", color: "var(--text-muted)" } }, [
                el("strong", { text: "英文旁白：" }),
                el("span", { text: shot.narration_en || "—" }),
              ]),
            ]),
            el("div", { style: { display: "flex", justifyContent: "center" } }, [
              matchedUrl
                ? el("video", {
                    className: "shot-video",
                    src: matchedUrl,
                    controls: true,
                    preload: "metadata",
                    playsinline: true,
                  })
                : el("div", {
                    className: "empty-state",
                    style: { width: "100%" },
                    text: `片段待放入 clips/ 目录：${shot.filename || `ep${String(state.selectedEp).padStart(2, "0")}_shot_${shot.shot_index}.mp4`}`,
                  }),
            ]),
          ]),
        ])
      );
    }

    return wrapper;
  }

  function render() {
    clearEl(container);
    container.appendChild(renderHeaderBar());
    container.appendChild(renderTabsBar());

    const detail = state.detail || {};
    if (state.activeTab === "bible") {
      container.appendChild(renderBibleTab(detail.bible));
    } else if (state.activeTab === "outline") {
      container.appendChild(renderOutlineTab(detail.outline));
    } else if (state.activeTab === "chapter") {
      container.appendChild(renderChapterTab(detail.chapters));
    } else {
      container.appendChild(renderStoryboardTab(detail.storyboards));
    }
  }

  await loadSeriesList();
  await loadSeriesDetail(state.selectedSeries);
  render();

  ctx.onTaskFinished((task) => {
    if (task.action && task.action.startsWith("novel.")) {
      loadSeriesList().then(() => loadSeriesDetail(state.selectedSeries)).then(render).catch(() => {});
    }
  });
}
