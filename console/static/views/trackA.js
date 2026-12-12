/**
 * 轨道 A 视觉奇观视图（trackA.js）
 * 展示提示词批次、Idea 分栏详情、Veo Prompt 一键复制、分段视频直接播放、辅助页面预览与 trackA CLI 任务触发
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

const STATUS_BADGE = {
  complete: { cls: "ok", text: "镜头齐备" },
  partial: { cls: "warn", text: "部分就绪" },
  empty: { cls: "danger", text: "待生成" },
};

export async function renderTrackAView(container, ctx) {
  const state = {
    batches: [],
    niches: [],
    selectedBatch: "",
    batchDetail: null,
    selectedIdeaId: "",
    filterIdeaStatus: "all", // all | complete | partial | empty
    auxPreviewMode: "none", // none | helper | preview | md | handoff
    mdTextCache: null,
  };

  async function loadIndex() {
    const data = await apiFetch("/api/trackA");
    state.batches = Array.isArray(data.batches) ? data.batches : [];
    state.niches = Array.isArray(data.niches) ? data.niches : [];
    if (!state.selectedBatch || !state.batches.some((b) => b.batch === state.selectedBatch)) {
      const preferred = state.batches.find((b) => b.batch === "wl_b01") || state.batches[0];
      state.selectedBatch = preferred ? preferred.batch : "";
    }
  }

  async function loadBatchDetail(batchName) {
    if (!batchName) {
      state.batchDetail = null;
      return;
    }
    state.mdTextCache = null;
    const detail = await apiFetch(`/api/trackA/batches/${encodeURIComponent(batchName)}`);
    state.batchDetail = detail;
    const ideas = Array.isArray(detail.ideas) ? detail.ideas : [];
    if (!state.selectedIdeaId || !ideas.some((i) => i.idea_id === state.selectedIdeaId)) {
      state.selectedIdeaId = ideas[0] ? ideas[0].idea_id : "";
    }
  }

  function renderTaskPanel() {
    const batch = state.selectedBatch || "wl_b01";
    // Gen 参数控件
    const nicheSel = el("select", { className: "select-sm" }, [
      el("option", { value: "mix", text: "mix (混合题材)" }),
      el("option", { value: "auto", text: "auto (自动)" }),
      ...state.niches.map((n) =>
        el("option", { value: n.id, text: `${n.id} · ${n.name_zh || n.name_en || ""}` })
      ),
    ]);
    const countInput = el("input", { type: "number", value: "10", min: "1", max: "100", style: { width: "68px" } });
    const shotsSel = el("select", { className: "select-sm" }, [
      el("option", { value: "3", text: "3 镜" }),
      el("option", { value: "4", text: "4 镜" }),
      el("option", { value: "5", text: "5 镜" }),
    ]);
    const genBatchInput = el("input", { type: "text", value: "", placeholder: "新批次名(可选)", style: { width: "120px" } });
    const llmSel = el("select", { className: "select-sm" }, [
      el("option", { value: "off", text: "llm: off (纯模板)" }),
      el("option", { value: "auto", text: "llm: auto" }),
      el("option", { value: "gemini", text: "llm: gemini" }),
    ]);
    const chkFromCand = el("input", { type: "checkbox", checked: false });

    // Ingest 参数控件
    const clipsDirInput = el("input", {
      type: "text",
      placeholder: "片段目录（如 workspace/01_inbox/veo_clips/wl_b01）",
      value: `workspace/01_inbox/veo_clips/${batch}`,
      style: { width: "260px" },
    });
    const chkIngestDry = el("input", { type: "checkbox", checked: true });

    // Handoff 参数控件
    const chkHandoffExec = el("input", { type: "checkbox", checked: false });
    const chkAllowPartial = el("input", { type: "checkbox", checked: false });

    return el("section", { className: "panel" }, [
      el("div", { className: "panel-header" }, [
        el("h2", { className: "panel-title", text: "轨道 A 任务控制台" }),
        el(
          "button",
          {
            className: "btn btn-ghost btn-xs",
            type: "button",
            onClick: () => triggerTask("trackA.selftest", {}),
          },
          "运行离线自测 (trackA selftest)"
        ),
      ]),
      el("div", { style: { display: "flex", flexDirection: "column", gap: "10px" } }, [
        // Row 1: gen
        el("div", { style: { display: "flex", flexWrap: "wrap", gap: "8px", alignItems: "center" } }, [
          el("span", { className: "badge accent", text: "1. 生成提示词 (gen)" }),
          nicheSel,
          el("label", { className: "inline-label" }, ["条数", countInput]),
          shotsSel,
          llmSel,
          genBatchInput,
          el("label", { className: "chk-label" }, [chkFromCand, "参考雷达已选"]),
          el(
            "button",
            {
              className: "btn btn-primary btn-sm",
              type: "button",
              onClick: () => {
                const params = {
                  niche: nicheSel.value,
                  count: Math.min(100, Math.max(1, Number(countInput.value) || 10)),
                  shots: Number(shotsSel.value) || 3,
                  llm: llmSel.value,
                  from_candidates: chkFromCand.checked,
                };
                const b = genBatchInput.value.trim();
                if (b) params.batch = b;
                triggerTask("trackA.gen", params);
              },
            },
            "生成新批次"
          ),
        ]),
        // Row 2: ingest & handoff
        el("div", { style: { display: "flex", flexWrap: "wrap", gap: "8px", alignItems: "center" } }, [
          el("span", { className: "badge purple", text: "2. 片段入库与交接" }),
          clipsDirInput,
          el("label", { className: "chk-label" }, [chkIngestDry, "入库干跑"]),
          el(
            "button",
            {
              className: "btn btn-secondary btn-sm",
              type: "button",
              onClick: () => {
                if (!batch) return showToast("请先选择批次", "warn");
                triggerTask("trackA.ingest", {
                  batch,
                  clips_dir: clipsDirInput.value.trim(),
                  dry_run: chkIngestDry.checked,
                });
              },
            },
            "扫描入库 (ingest)"
          ),
          el("label", { className: "chk-label" }, [chkAllowPartial, "允许缺镜"]),
          el("label", { className: "chk-label" }, [chkHandoffExec, "真实写入渲染"]),
          el(
            "button",
            {
              className: "btn btn-ok btn-sm",
              type: "button",
              onClick: () => {
                if (!batch) return showToast("请先选择批次", "warn");
                triggerTask("trackA.handoff", {
                  batch,
                  execute: chkHandoffExec.checked,
                  allow_partial: chkAllowPartial.checked,
                });
              },
            },
            chkHandoffExec.checked ? "交接渲染 (execute)" : "预览交接计划 (handoff)"
          ),
        ]),
      ]),
    ]);
  }

  async function ensureMdLoaded(mdUrl) {
    if (state.mdTextCache !== null) return state.mdTextCache;
    const safeUrl = safeHttpUrl(mdUrl, "");
    if (!safeUrl) return "";
    const resp = await fetch(safeUrl);
    if (!resp.ok) throw new Error(`读取 Markdown 失败（HTTP ${resp.status}）`);
    state.mdTextCache = await resp.text();
    return state.mdTextCache;
  }

  function renderBatchOverview() {
    const detail = state.batchDetail;
    const pack = (detail && detail.prompt_pack) || {};
    const plan = (detail && detail.plan) || {};
    const batchSummary = state.batches.find((b) => b.batch === state.selectedBatch) || {};

    const batchSel = el(
      "select",
      {
        onChange: async (e) => {
          state.selectedBatch = e.target.value;
          state.selectedIdeaId = "";
          state.auxPreviewMode = "none";
          await loadBatchDetail(state.selectedBatch);
          render();
        },
      },
      state.batches.length
        ? state.batches.map((b) =>
            el("option", {
              value: b.batch,
              text: `${b.batch} (${b.idea_count ?? 0} 条 · 齐备 ${b.complete_count ?? 0})`,
              selected: b.batch === state.selectedBatch,
            })
          )
        : [el("option", { value: "", text: "暂无批次" })]
    );

    const toggleAux = (mode) => {
      state.auxPreviewMode = state.auxPreviewMode === mode ? "none" : mode;
      render();
    };

    const bar = el("div", { className: "toolbar" }, [
      el("label", { className: "inline-label" }, ["当前批次", batchSel]),
      el("span", { className: "badge accent", text: `Niche: ${pack.niche || plan.niche || batchSummary.niche || "—"}` }),
      pack.seed !== undefined ? el("span", { className: "badge", text: `Seed: ${pack.seed}` }) : null,
      pack.mode ? el("span", { className: "badge", text: `Mode: ${pack.mode}` }) : null,
      pack.aspect ? el("span", { className: "badge", text: `画幅: ${pack.aspect}` }) : null,
      el("span", { className: "badge ok", text: `齐备 ${batchSummary.complete_count ?? 0}` }),
      el("span", { className: "badge warn", text: `部分 ${batchSummary.partial_count ?? 0}` }),
      el("span", { className: "spacer" }),
      detail && detail.helper_html_url
        ? el(
            "button",
            {
              className: `btn btn-sm ${state.auxPreviewMode === "helper" ? "btn-primary" : "btn-secondary"}`,
              type: "button",
              onClick: () => toggleAux("helper"),
            },
            "预览抽卡助手 (helper.html)"
          )
        : null,
      detail && detail.preview_html_url
        ? el(
            "button",
            {
              className: `btn btn-sm ${state.auxPreviewMode === "preview" ? "btn-primary" : "btn-secondary"}`,
              type: "button",
              onClick: () => toggleAux("preview"),
            },
            "预览片段总览 (preview.html)"
          )
        : null,
      detail && detail.md_url
        ? el(
            "button",
            {
              className: `btn btn-sm ${state.auxPreviewMode === "md" ? "btn-primary" : "btn-secondary"}`,
              type: "button",
              onClick: () => toggleAux("md"),
            },
            "查看提示词文档 (.md)"
          )
        : null,
      detail && detail.handoff_commands
        ? el(
            "button",
            {
              className: `btn btn-sm ${state.auxPreviewMode === "handoff" ? "btn-primary" : "btn-secondary"}`,
              type: "button",
              onClick: () => toggleAux("handoff"),
            },
            "交接命令 (ps1)"
          )
        : null,
    ]);

    const wrapper = el("div", {}, [bar]);

    if (detail && state.auxPreviewMode === "helper" && detail.helper_html_url) {
      wrapper.appendChild(
        createIframePreviewBox({
          url: detail.helper_html_url,
          title: `${detail.batch}_helper.html`,
          onClose: () => toggleAux("helper"),
        })
      );
    } else if (detail && state.auxPreviewMode === "preview" && detail.preview_html_url) {
      wrapper.appendChild(
        createIframePreviewBox({
          url: detail.preview_html_url,
          title: `${detail.batch} preview.html`,
          onClose: () => toggleAux("preview"),
        })
      );
    } else if (detail && state.auxPreviewMode === "md" && detail.md_url) {
      const mdPanel = el("section", { className: "panel" }, [
        el("div", { className: "panel-header" }, [
          el("h3", { className: "panel-title", text: `提示词文档：${detail.batch}.md` }),
          el("button", { className: "btn btn-ghost btn-xs", type: "button", onClick: () => toggleAux("md") }, "收起"),
        ]),
        el("div", { className: "md-reader", text: "正在加载文档..." }),
      ]);
      wrapper.appendChild(mdPanel);
      ensureMdLoaded(detail.md_url)
        .then((txt) => {
          const reader = mdPanel.querySelector(".md-reader");
          if (reader) reader.innerHTML = renderSafeMarkdown(txt);
        })
        .catch((err) => {
          const reader = mdPanel.querySelector(".md-reader");
          if (reader) reader.textContent = err.message;
        });
    } else if (detail && state.auxPreviewMode === "handoff" && detail.handoff_commands) {
      wrapper.appendChild(
        el("section", { className: "panel" }, [
          el("div", { className: "panel-header" }, [
            el("h3", { className: "panel-title", text: "handoff_commands.ps1" }),
            el("div", { style: { display: "flex", gap: "8px" } }, [
              el(
                "button",
                {
                  className: "btn btn-secondary btn-xs",
                  type: "button",
                  onClick: () => copyText(detail.handoff_commands, "交接脚本"),
                },
                "复制全部命令"
              ),
              el("button", { className: "btn btn-ghost btn-xs", type: "button", onClick: () => toggleAux("handoff") }, "收起"),
            ]),
          ]),
          el("pre", { className: "code-box", text: detail.handoff_commands }),
        ])
      );
    }

    return wrapper;
  }

  function renderIdeaSplit() {
    const detail = state.batchDetail;
    if (!detail || !Array.isArray(detail.ideas) || detail.ideas.length === 0) {
      return el("div", { className: "empty-state", text: "当前批次暂无 Idea 数据，请先生成提示词或选择其他批次。" });
    }

    const filteredIdeas = detail.ideas.filter((idea) => {
      if (state.filterIdeaStatus !== "all" && idea.status !== state.filterIdeaStatus) return false;
      return true;
    });

    const activeIdea =
      filteredIdeas.find((i) => i.idea_id === state.selectedIdeaId) ||
      filteredIdeas[0] ||
      detail.ideas[0];
    if (activeIdea) state.selectedIdeaId = activeIdea.idea_id;

    // 左侧列表
    const leftFilter = el(
      "select",
      {
        className: "select-sm",
        style: { width: "100%", marginBottom: "6px" },
        onChange: (e) => {
          state.filterIdeaStatus = e.target.value;
          render();
        },
      },
      [
        el("option", { value: "all", text: `全部状态 (${detail.ideas.length})`, selected: state.filterIdeaStatus === "all" }),
        el("option", { value: "complete", text: "仅看齐备 (complete)", selected: state.filterIdeaStatus === "complete" }),
        el("option", { value: "partial", text: "仅看部分缺镜 (partial)", selected: state.filterIdeaStatus === "partial" }),
        el("option", { value: "empty", text: "仅看待生成 (empty)", selected: state.filterIdeaStatus === "empty" }),
      ]
    );

    const listPane = el("div", { className: "list-pane" }, [leftFilter]);
    for (const idea of filteredIdeas) {
      const sb = STATUS_BADGE[idea.status] || { cls: "", text: idea.status || "未知" };
      const thumbUrl = safeHttpUrl(idea.thumb_url, "");
      const thumbEl = thumbUrl
        ? el("img", { className: "list-thumb", src: thumbUrl, alt: idea.idea_id, loading: "lazy" })
        : el("div", {
            className: "list-thumb",
            style: { display: "flex", alignItems: "center", justifyContent: "center", color: "var(--text-dim)", fontSize: "11px" },
            text: "无图",
          });
      if (thumbUrl) {
        thumbEl.addEventListener("error", () => {
          thumbEl.remove();
        });
      }

      const clipCount = Array.isArray(idea.shots) ? idea.shots.filter((s) => Boolean(s.clip_url)).length : 0;
      const itemNode = el(
        "div",
        {
          className: `list-item${activeIdea && activeIdea.idea_id === idea.idea_id ? " active" : ""}`,
          onClick: () => {
            state.selectedIdeaId = idea.idea_id;
            render();
          },
        },
        [
          thumbEl,
          el("div", { className: "list-item-main" }, [
            el("div", { className: "list-item-title", text: `${idea.idea_id} · ${idea.title_zh || idea.title_en || ""}` }),
            el("div", { className: "list-item-sub", text: `${idea.niche || ""} · 片段 ${clipCount}/${idea.shots_expected || 3}` }),
            el("div", { style: { marginTop: "4px", display: "flex", gap: "6px" } }, [
              el("span", { className: `badge ${sb.cls}`, text: sb.text }),
            ]),
          ]),
        ]
      );
      listPane.appendChild(itemNode);
    }

    // 右侧详情
    const rightPane = el("div", {});
    if (activeIdea) {
      const sb = STATUS_BADGE[activeIdea.status] || { cls: "", text: activeIdea.status || "未知" };
      rightPane.appendChild(
        el("section", { className: "panel" }, [
          el("div", { className: "panel-header" }, [
            el("div", {}, [
              el("h3", { className: "panel-title", text: `${activeIdea.idea_id} · ${activeIdea.title_zh || "未命名"}` }),
              el("div", { className: "panel-sub", text: activeIdea.title_en || "" }),
            ]),
            el("div", { style: { display: "flex", gap: "6px", flexWrap: "wrap" } }, [
              el("span", { className: `badge ${sb.cls}`, text: sb.text }),
              el("span", { className: "badge accent", text: activeIdea.job_id || "" }),
            ]),
          ]),
          el("div", { style: { display: "flex", flexWrap: "wrap", gap: "10px", fontSize: "12px", color: "var(--text-muted)" } }, [
            el("span", { text: `题材：${activeIdea.niche || "—"}` }),
            el("span", { text: `前缀：${activeIdea.prefix || "—"}` }),
            el("span", { text: `BGM 建议：${activeIdea.bgm || "—"}` }),
          ]),
        ])
      );

      // 镜头卡片
      const shots = Array.isArray(activeIdea.shots) ? activeIdea.shots : [];
      for (const shot of shots) {
        const clipUrl = safeHttpUrl(shot.clip_url, "");
        const shotCard = el("section", { className: "panel" }, [
          el("div", { className: "panel-header" }, [
            el("div", { style: { display: "flex", gap: "8px", alignItems: "center" } }, [
              el("strong", { text: `镜头 ${shot.n}` }),
              shot.role ? el("span", { className: "badge purple", text: shot.role }) : null,
              shot.file ? el("code", { style: { fontSize: "12px" }, text: shot.file }) : null,
            ]),
            el("div", { style: { display: "flex", gap: "8px" } }, [
              el("span", {
                className: `badge ${clipUrl ? "ok" : "warn"}`,
                text: clipUrl ? "视频已入库" : "缺失片段",
              }),
              el(
                "button",
                {
                  className: "btn btn-primary btn-xs",
                  type: "button",
                  onClick: () => copyText(shot.prompt || "", `镜头 ${shot.n} Prompt`),
                },
                "复制 Veo Prompt"
              ),
            ]),
          ]),
          el("div", { className: "grid-2" }, [
            el("div", {}, [
              el("div", { className: "panel-sub", style: { marginBottom: "4px" }, text: "英文生成提示词" }),
              el("div", { className: "code-box", text: shot.prompt || "（无 Prompt）" }),
            ]),
            el("div", { style: { display: "flex", justifyContent: "center" } }, [
              clipUrl
                ? el("video", {
                    className: "shot-video",
                    src: clipUrl,
                    controls: true,
                    preload: "metadata",
                    playsinline: true,
                  })
                : el("div", {
                    className: "empty-state",
                    style: { width: "100%" },
                    text: `尚未检测到片段：${shot.file || `shot_${shot.n}.mp4`}`,
                  }),
            ]),
          ]),
        ]);
        rightPane.appendChild(shotCard);
      }

      // meta_hint.json
      if (activeIdea.meta_hint) {
        rightPane.appendChild(
          el("section", { className: "panel" }, [
            el("div", { className: "panel-header" }, [
              el("h3", { className: "panel-title", text: "交接元数据预览（meta_hint.json）" }),
              el(
                "button",
                {
                  className: "btn btn-ghost btn-xs",
                  type: "button",
                  onClick: () => copyText(JSON.stringify(activeIdea.meta_hint, null, 2), "meta_hint.json"),
                },
                "复制 JSON"
              ),
            ]),
            el("pre", { className: "code-box", text: JSON.stringify(activeIdea.meta_hint, null, 2) }),
          ])
        );
      }
    }

    return el("div", { className: "split-layout" }, [listPane, rightPane]);
  }

  function render() {
    clearEl(container);
    container.appendChild(renderTaskPanel());
    container.appendChild(renderBatchOverview());
    container.appendChild(renderIdeaSplit());
  }

  await loadIndex();
  await loadBatchDetail(state.selectedBatch);
  render();

  ctx.onTaskFinished((task) => {
    if (task.action && task.action.startsWith("trackA.")) {
      loadIndex().then(() => loadBatchDetail(state.selectedBatch)).then(render).catch(() => {});
    }
  });
}
