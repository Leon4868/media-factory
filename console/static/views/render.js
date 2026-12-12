/**
 * 成片渲染与品牌资产视图（render.js）
 * 支持 03_ready 竖屏 9:16 播放器、meta.json 完整可视化表单编辑器、02_processing 中间产物查看、Dreamlet Verse 品牌资产库及 render CLI 任务触发
 */

import {
  apiFetch,
  clearEl,
  copyText,
  createIframePreviewBox,
  el,
  formatTime,
  PLATFORM_LABELS,
  renderSafeMarkdown,
  ROUTE_LABELS,
  safeHttpUrl,
  showToast,
  triggerTask,
  updateNavBadges,
} from "/static/app.js";

const SECTION_TABS = [
  { id: "ready", label: "待发成片与元数据 (03_ready)" },
  { id: "processing", label: "处理中产物 (02_processing)" },
  { id: "brand", label: "品牌素材库 (Dreamlet Verse)" },
];

const PLATFORMS = ["youtube", "douyin", "xiaohongshu", "bilibili", "kuaishou", "tencent", "x"];

export async function renderRenderView(container, ctx) {
  const state = {
    activeSection: "ready", // ready | processing | brand
    readyJobs: [],
    processingJobs: [],
    reviewUrls: [],
    brandData: null,
    selectedReadyId: "",
    selectedVariantIdx: -1, // -1 表示主视频，0..n 表示 variants[i]
    selectedProcessingId: "",
    processingFilter: "",
    activeReviewUrl: "",
    showArchiveBrand: false,
    metaSaveError: null,
    metaSaveWarnings: [],
  };

  async function loadAllData() {
    const [jobsRes, brandRes] = await Promise.all([
      apiFetch("/api/render/jobs"),
      apiFetch("/api/brand"),
    ]);
    state.readyJobs = Array.isArray(jobsRes.ready_jobs) ? jobsRes.ready_jobs : [];
    state.processingJobs = Array.isArray(jobsRes.processing_jobs) ? jobsRes.processing_jobs : [];
    state.reviewUrls = Array.isArray(jobsRes.review_html_urls) ? jobsRes.review_html_urls : [];
    state.brandData = brandRes || { readme: "", groups: [] };

    if (!state.selectedReadyId || !state.readyJobs.some((j) => j.job_id === state.selectedReadyId)) {
      state.selectedReadyId = state.readyJobs[0] ? state.readyJobs[0].job_id : "";
      state.selectedVariantIdx = -1;
    }
    if (
      !state.selectedProcessingId ||
      !state.processingJobs.some((j) => j.job_id === state.selectedProcessingId)
    ) {
      state.selectedProcessingId = state.processingJobs[0] ? state.processingJobs[0].job_id : "";
    }
    updateNavBadges({ readyJobs: state.readyJobs.length });
  }

  function renderCommandBar() {
    const limitInput = el("input", { type: "number", value: "3", min: "1", max: "50", style: { width: "68px" } });
    const copySel = el("select", { className: "select-sm" }, [
      el("option", { value: "auto", text: "文案: auto" }),
      el("option", { value: "rule", text: "文案: rule (离线)" }),
      el("option", { value: "gemini", text: "文案: gemini" }),
    ]);
    const accountInput = el("input", { type: "text", value: "", placeholder: "账号别名(可选)", style: { width: "120px" } });
    const chkForce = el("input", { type: "checkbox", checked: false });
    const chkTts = el("input", { type: "checkbox", checked: true });

    const bar = el("section", { className: "panel" }, [
      el("div", { className: "panel-header" }, [
        el("h2", { className: "panel-title", text: "渲染流水线与成品抽检" }),
        el("div", { style: { display: "flex", gap: "8px", flexWrap: "wrap" } }, [
          ...state.reviewUrls.map((u) => {
            const name = u.split("/").pop() || "review.html";
            const active = state.activeReviewUrl === u;
            return el(
              "button",
              {
                className: `btn btn-sm ${active ? "btn-primary" : "btn-secondary"}`,
                type: "button",
                onClick: () => {
                  state.activeReviewUrl = active ? "" : u;
                  render();
                },
              },
              active ? `收起 ${name}` : `预览 ${name}`
            );
          }),
          el(
            "button",
            {
              className: "btn btn-ghost btn-sm",
              type: "button",
              onClick: () => triggerTask("render.selftest", {}),
            },
            "运行渲染离线自测 (render selftest)"
          ),
        ]),
      ]),
      el("div", { style: { display: "flex", flexWrap: "wrap", gap: "10px", alignItems: "center" } }, [
        el("label", { className: "inline-label" }, ["批量上限", limitInput]),
        copySel,
        accountInput,
        el("label", { className: "chk-label" }, [chkTts, "启用配音 TTS"]),
        el("label", { className: "chk-label" }, [chkForce, "强制重渲 (--force)"]),
        el(
          "button",
          {
            className: "btn btn-primary btn-sm",
            type: "button",
            onClick: () => {
              const params = {
                limit: Math.min(50, Math.max(1, Number(limitInput.value) || 3)),
                force: chkForce.checked,
                tts: chkTts.checked,
                copywriter: copySel.value,
              };
              const acc = accountInput.value.trim();
              if (acc) params.account = acc;
              triggerTask("render.from_candidates", params);
            },
          },
          "从雷达已选批量渲染 (from-candidates)"
        ),
      ]),
    ]);

    if (state.activeReviewUrl) {
      bar.appendChild(
        createIframePreviewBox({
          url: state.activeReviewUrl,
          title: state.activeReviewUrl.split("/").pop() || "成片抽检",
          onClose: () => {
            state.activeReviewUrl = "";
            render();
          },
        })
      );
    }

    return bar;
  }

  function renderTabs() {
    return el(
      "div",
      { className: "tabs" },
      SECTION_TABS.map((t) => {
        let countText = "";
        if (t.id === "ready") countText = ` (${state.readyJobs.length})`;
        if (t.id === "processing") countText = ` (${state.processingJobs.length})`;
        return el(
          "button",
          {
            className: `tab-btn${state.activeSection === t.id ? " active" : ""}`,
            type: "button",
            onClick: () => {
              state.activeSection = t.id;
              render();
            },
          },
          `${t.label}${countText}`
        );
      })
    );
  }

  function renderReadySection() {
    if (state.readyJobs.length === 0) {
      return el("div", { className: "empty-state", text: "workspace/03_ready/ 目录下暂无待发布成片。" });
    }

    const activeJob =
      state.readyJobs.find((j) => j.job_id === state.selectedReadyId) || state.readyJobs[0];
    state.selectedReadyId = activeJob.job_id;

    // 左侧成片列表
    const listPane = el("div", { className: "list-pane" });
    for (const job of state.readyJobs) {
      const errCnt = (job.contract_errors || []).length;
      const warnCnt = (job.contract_warnings || []).length;
      const coverUrl = safeHttpUrl(job.cover_url, "");

      const thumb = coverUrl
        ? el("img", { className: "list-thumb", src: coverUrl, alt: job.job_id, loading: "lazy" })
        : el("div", {
            className: "list-thumb",
            style: { display: "flex", alignItems: "center", justifyContent: "center", color: "var(--text-dim)", fontSize: "11px" },
            text: "无封面",
          });
      if (coverUrl) {
        thumb.addEventListener("error", () => thumb.remove());
      }

      listPane.appendChild(
        el(
          "div",
          {
            className: `list-item${job.job_id === activeJob.job_id ? " active" : ""}`,
            onClick: () => {
              state.selectedReadyId = job.job_id;
              state.selectedVariantIdx = -1;
              state.metaSaveError = null;
              state.metaSaveWarnings = [];
              render();
            },
          },
          [
            thumb,
            el("div", { className: "list-item-main" }, [
              el("div", { className: "list-item-title", text: job.job_id }),
              el("div", {
                className: "list-item-sub",
                text: `${job.meta?.title_zh || job.meta?.title_en || "未命名"} · ${job.file_size_mb ?? "—"} MB`,
              }),
              el("div", { style: { marginTop: "4px", display: "flex", gap: "4px", flexWrap: "wrap" } }, [
                el("span", { className: "badge accent", text: `Track ${job.meta?.track || "?"}` }),
                errCnt > 0
                  ? el("span", { className: "badge danger", text: `契约错误 ${errCnt}` })
                  : el("span", { className: "badge ok", text: "契约合规" }),
                warnCnt > 0 ? el("span", { className: "badge warn", text: `警告 ${warnCnt}` }) : null,
              ]),
            ]),
          ]
        )
      );
    }

    // 右侧播放器 + meta.json 表单编辑器
    const rightPane = el("div", {});

    // 1) 视频抽检卡片
    const variants = Array.isArray(activeJob.variants) ? activeJob.variants : [];
    const selectedVar =
      state.selectedVariantIdx >= 0 && variants[state.selectedVariantIdx]
        ? variants[state.selectedVariantIdx]
        : null;
    const playVideoUrl = safeHttpUrl(selectedVar ? selectedVar.video_url : activeJob.video_url, "");
    const playCoverUrl = safeHttpUrl(selectedVar ? selectedVar.cover_url : activeJob.cover_url, "");

    const playerPanel = el("section", { className: "panel" }, [
      el("div", { className: "panel-header" }, [
        el("div", {}, [
          el("h3", { className: "panel-title", text: `${activeJob.job_id} 成片抽检` }),
          el("div", {
            className: "panel-sub",
            text: `体积 ${activeJob.file_size_mb ?? "—"} MB · 更新时间 ${formatTime(activeJob.updated_at)}`,
          }),
        ]),
        el("div", { style: { display: "flex", gap: "6px", flexWrap: "wrap" } }, [
          el(
            "button",
            {
              className: `btn btn-xs ${state.selectedVariantIdx === -1 ? "btn-primary" : "btn-secondary"}`,
              type: "button",
              onClick: () => {
                state.selectedVariantIdx = -1;
                render();
              },
            },
            "默认主成片"
          ),
          ...variants.map((v, idx) =>
            el(
              "button",
              {
                className: `btn btn-xs ${state.selectedVariantIdx === idx ? "btn-primary" : "btn-secondary"}`,
                type: "button",
                onClick: () => {
                  state.selectedVariantIdx = idx;
                  render();
                },
              },
              `版本：${(v.lang || "变体").toUpperCase()}`
            )
          ),
        ]),
      ]),
      el("div", { className: "grid-2" }, [
        el("div", {}, [
          playVideoUrl
            ? el("div", { className: "video-9x16-wrap" }, [
                el("video", {
                  src: playVideoUrl,
                  poster: playCoverUrl || undefined,
                  controls: true,
                  preload: "metadata",
                  playsinline: true,
                }),
              ])
            : el("div", { className: "empty-state", text: "未找到视频文件" }),
        ]),
        el("div", { style: { display: "flex", flexDirection: "column", gap: "8px" } }, [
          el("div", { className: "panel-sub", text: "契约体检结果（docs/CONTRACT.md）" }),
          activeJob.contract_errors && activeJob.contract_errors.length > 0
            ? el(
                "div",
                { className: "alert danger" },
                activeJob.contract_errors.map((e) => el("div", { text: `• ${e}` }))
              )
            : el("div", { className: "alert ok", text: "未发现契约阻断错误，可正常进入发布队列。" }),
          activeJob.contract_warnings && activeJob.contract_warnings.length > 0
            ? el(
                "div",
                { className: "alert warn" },
                activeJob.contract_warnings.map((w) => el("div", { text: `• ${w}` }))
              )
            : null,
          playCoverUrl
            ? el("div", {}, [
                el("div", { className: "panel-sub", style: { marginBottom: "4px" }, text: "封面预览" }),
                el("img", {
                  src: playCoverUrl,
                  alt: "封面预览",
                  style: { maxHeight: "180px", borderRadius: "6px", border: "1px solid var(--border)" },
                }),
              ])
            : null,
        ]),
      ]),
    ]);
    rightPane.appendChild(playerPanel);

    // 2) meta.json 可视化表单编辑器
    rightPane.appendChild(renderMetaEditor(activeJob));

    return el("div", { className: "split-layout" }, [listPane, rightPane]);
  }

  function renderMetaEditor(activeJob) {
    const srcMeta = JSON.parse(JSON.stringify(activeJob.meta || {}));
    const draftTargets = Array.isArray(srcMeta.targets)
      ? srcMeta.targets.map((t) => ({ ...t }))
      : [];

    const fTrack = el("select", {}, [
      el("option", { value: "A", text: "Track A (视觉奇观 / AI漫剧)", selected: srcMeta.track === "A" }),
      el("option", { value: "E", text: "Track E (二创搬运)", selected: srcMeta.track === "E" }),
    ]);
    const fRoute = el("select", {}, [
      el("option", { value: "ai_original", text: ROUTE_LABELS.ai_original, selected: srcMeta.route === "ai_original" }),
      el("option", { value: "overseas_to_cn", text: ROUTE_LABELS.overseas_to_cn, selected: srcMeta.route === "overseas_to_cn" }),
      el("option", { value: "cn_to_overseas", text: ROUTE_LABELS.cn_to_overseas, selected: srcMeta.route === "cn_to_overseas" }),
    ]);
    const fAiGen = el("input", { type: "checkbox", checked: Boolean(srcMeta.ai_generated) });
    const fSourceUrl = el("input", { type: "text", value: srcMeta.source_url || "" });
    const fVideoPath = el("input", { type: "text", value: srcMeta.video_path || "video.mp4" });
    const fCoverPath = el("input", { type: "text", value: srcMeta.cover_path || "cover.jpg" });
    const fVideoEn = el("input", { type: "text", value: srcMeta.video_path_en || "", placeholder: "可选，如 video.mp4" });
    const fCoverEn = el("input", { type: "text", value: srcMeta.cover_path_en || "", placeholder: "可选，如 cover.jpg" });
    const fVideoZh = el("input", { type: "text", value: srcMeta.video_path_zh || "", placeholder: "可选，如 video_zh.mp4" });
    const fCoverZh = el("input", { type: "text", value: srcMeta.cover_path_zh || "", placeholder: "可选，如 cover_zh.jpg" });
    const fTitleZh = el("input", { type: "text", value: srcMeta.title_zh || "" });
    const fTitleEn = el("input", { type: "text", value: srcMeta.title_en || "" });
    const fDescZh = el("textarea", { rows: 3, value: srcMeta.desc_zh || "" });
    const fDescEn = el("textarea", { rows: 3, value: srcMeta.desc_en || "" });
    const fTagsZh = el("input", {
      type: "text",
      value: Array.isArray(srcMeta.tags_zh) ? srcMeta.tags_zh.join(", ") : "",
      placeholder: "逗号分隔中文标签",
    });
    const fTagsEn = el("input", {
      type: "text",
      value: Array.isArray(srcMeta.tags_en) ? srcMeta.tags_en.join(", ") : "",
      placeholder: "逗号分隔英文标签",
    });

    const targetsBody = el("tbody");
    const rebuildTargetsTable = () => {
      clearEl(targetsBody);
      if (draftTargets.length === 0) {
        targetsBody.appendChild(
          el("tr", {}, [
            el("td", { colSpan: 5, style: { textAlign: "center", color: "var(--text-dim)" }, text: "至少需要保留 1 个发布目标" }),
          ])
        );
        return;
      }
      draftTargets.forEach((t, idx) => {
        const pSel = el(
          "select",
          {
            className: "select-sm",
            onChange: (e) => {
              t.platform = e.target.value;
            },
          },
          PLATFORMS.map((p) =>
            el("option", { value: p, text: PLATFORM_LABELS[p] || p, selected: t.platform === p })
          )
        );
        const accIn = el("input", {
          type: "text",
          value: t.account || "main",
          style: { width: "100px" },
          onInput: (e) => {
            t.account = e.target.value;
          },
        });
        const langSel = el(
          "select",
          {
            className: "select-sm",
            onChange: (e) => {
              t.lang = e.target.value;
            },
          },
          [
            el("option", { value: "en", text: "en", selected: t.lang === "en" }),
            el("option", { value: "zh", text: "zh", selected: t.lang === "zh" }),
          ]
        );
        const pubAtIn = el("input", {
          type: "text",
          className: "mono",
          value: t.publish_at || "",
          placeholder: "ISO8601 或留空(null)",
          style: { width: "210px" },
          onInput: (e) => {
            const v = e.target.value.trim();
            t.publish_at = v ? v : null;
          },
        });
        const delBtn = el(
          "button",
          {
            className: "btn btn-ghost btn-xs",
            type: "button",
            onClick: () => {
              draftTargets.splice(idx, 1);
              rebuildTargetsTable();
            },
          },
          "删除"
        );

        targetsBody.appendChild(
          el("tr", {}, [
            el("td", {}, pSel),
            el("td", {}, accIn),
            el("td", {}, langSel),
            el("td", {}, pubAtIn),
            el("td", {}, delBtn),
          ])
        );
      });
    };
    rebuildTargetsTable();

    const parseTags = (raw) =>
      String(raw || "")
        .split(/[,，\n]/)
        .map((s) => s.trim())
        .filter(Boolean);

    const feedbackBox = el("div", {});
    const renderFeedback = () => {
      clearEl(feedbackBox);
      if (state.metaSaveError) {
        feedbackBox.appendChild(
          el("div", { className: "alert danger" }, [
            el("strong", { text: `校验/保存失败：${state.metaSaveError.message}` }),
            ...(state.metaSaveError.details || []).map((d) => el("div", { text: `• ${d}` })),
          ])
        );
      }
      if (state.metaSaveWarnings && state.metaSaveWarnings.length > 0) {
        feedbackBox.appendChild(
          el("div", { className: "alert warn" }, [
            el("strong", { text: "已保存（存在以下提醒）：" }),
            ...state.metaSaveWarnings.map((w) => el("div", { text: `• ${w}` })),
          ])
        );
      }
    };
    renderFeedback();

    const handleSaveMeta = async () => {
      const payloadMeta = {
        ...srcMeta,
        job_id: srcMeta.job_id || activeJob.job_id,
        track: fTrack.value,
        route: fRoute.value,
        video_path: fVideoPath.value.trim(),
        cover_path: fCoverPath.value.trim(),
        title_en: fTitleEn.value,
        title_zh: fTitleZh.value,
        desc_en: fDescEn.value,
        desc_zh: fDescZh.value,
        tags_en: parseTags(fTagsEn.value),
        tags_zh: parseTags(fTagsZh.value),
        ai_generated: Boolean(fAiGen.checked),
        source_url: fSourceUrl.value.trim(),
        targets: draftTargets.map((t) => ({
          ...t,
          account: String(t.account || "").trim(),
          publish_at: t.publish_at ? String(t.publish_at).trim() : null,
        })),
      };

      // 处理可选多语言路径字段（保持与原字段一致）
      if (fVideoEn.value.trim() || "video_path_en" in srcMeta) payloadMeta.video_path_en = fVideoEn.value.trim();
      if (fCoverEn.value.trim() || "cover_path_en" in srcMeta) payloadMeta.cover_path_en = fCoverEn.value.trim();
      if (fVideoZh.value.trim() || "video_path_zh" in srcMeta) payloadMeta.video_path_zh = fVideoZh.value.trim();
      if (fCoverZh.value.trim() || "cover_path_zh" in srcMeta) payloadMeta.cover_path_zh = fCoverZh.value.trim();

      // 前端前置基础提示，避免空目标或对应语种标题为空
      const localErrs = [];
      if (payloadMeta.targets.length === 0) {
        localErrs.push("targets 不能为空，至少配置一个发布目标");
      }
      for (const t of payloadMeta.targets) {
        if (!t.account) localErrs.push(`目标 ${t.platform} 的 account 不能为空`);
        const titleKey = t.lang === "en" ? "title_en" : "title_zh";
        if (!String(payloadMeta[titleKey] || "").trim()) {
          localErrs.push(`存在 lang="${t.lang}" 的发布目标，因此 ${titleKey} 不能为空`);
        }
      }
      if (localErrs.length > 0) {
        state.metaSaveError = { message: "表单前置校验未通过", details: localErrs };
        state.metaSaveWarnings = [];
        renderFeedback();
        showToast("请先修正红色校验错误后再保存", "warn");
        return;
      }

      try {
        const res = await apiFetch(`/api/render/ready/${encodeURIComponent(activeJob.job_id)}/meta`, {
          method: "PUT",
          body: { meta: payloadMeta },
        });
        state.metaSaveError = null;
        state.metaSaveWarnings = Array.isArray(res.warnings) ? res.warnings : [];
        showToast(`已通过 CONTRACT 校验并保存 ${activeJob.job_id}/meta.json`, "ok");
        await loadAllData();
        render();
      } catch (err) {
        state.metaSaveError = { message: err.message, details: err.details || [] };
        state.metaSaveWarnings = [];
        renderFeedback();
        showToast(`保存失败：${err.message}`, "danger", 5000);
      }
    };

    return el("section", { className: "panel" }, [
      el("div", { className: "panel-header" }, [
        el("h3", { className: "panel-title", text: "meta.json 可视化编辑器" }),
        el("button", { className: "btn btn-primary btn-sm", type: "button", onClick: handleSaveMeta }, "校验并保存 meta.json"),
      ]),
      feedbackBox,
      el("div", { className: "form-grid" }, [
        el("div", { className: "form-field" }, [
          el("label", { text: "任务 ID (job_id)" }),
          el("input", { type: "text", value: srcMeta.job_id || activeJob.job_id, readOnly: true }),
        ]),
        el("div", { className: "form-field" }, [
          el("label", { text: "来源链接 (source_url)" }),
          fSourceUrl,
        ]),
        el("div", { className: "form-field" }, [el("label", { text: "轨道 (track)" }), fTrack]),
        el("div", { className: "form-field" }, [el("label", { text: "路由 (route)" }), fRoute]),
        el("div", { className: "form-field" }, [el("label", { text: "主视频相对路径 (video_path)" }), fVideoPath]),
        el("div", { className: "form-field" }, [el("label", { text: "主封面相对路径 (cover_path)" }), fCoverPath]),
        el("div", { className: "form-field" }, [el("label", { text: "英文视频路径 (video_path_en)" }), fVideoEn]),
        el("div", { className: "form-field" }, [el("label", { text: "英文封面路径 (cover_path_en)" }), fCoverEn]),
        el("div", { className: "form-field" }, [el("label", { text: "中文视频路径 (video_path_zh)" }), fVideoZh]),
        el("div", { className: "form-field" }, [el("label", { text: "中文封面路径 (cover_path_zh)" }), fCoverZh]),
        el("div", { className: "form-field full" }, [el("label", { text: "中文标题 (title_zh)" }), fTitleZh]),
        el("div", { className: "form-field full" }, [el("label", { text: "英文标题 (title_en)" }), fTitleEn]),
        el("div", { className: "form-field full" }, [el("label", { text: "中文描述 (desc_zh)" }), fDescZh]),
        el("div", { className: "form-field full" }, [el("label", { text: "英文描述 (desc_en)" }), fDescEn]),
        el("div", { className: "form-field" }, [el("label", { text: "中文标签 (tags_zh，逗号分隔)" }), fTagsZh]),
        el("div", { className: "form-field" }, [el("label", { text: "英文标签 (tags_en，逗号分隔)" }), fTagsEn]),
        el("div", { className: "form-field full" }, [
          el("label", { className: "chk-label" }, [fAiGen, "声明为 AI 生成内容（ai_generated）"]),
        ]),
      ]),
      el("div", { style: { marginTop: "14px" } }, [
        el("div", { className: "panel-header" }, [
          el("strong", { text: "发布目标列表 (targets)" }),
          el(
            "button",
            {
              className: "btn btn-secondary btn-xs",
              type: "button",
              onClick: () => {
                draftTargets.push({ platform: "youtube", account: "main", lang: "en", publish_at: null });
                rebuildTargetsTable();
              },
            },
            "+ 新增发布目标"
          ),
        ]),
        el("div", { className: "table-wrap" }, [
          el("table", { className: "data-table" }, [
            el("thead", {}, [
              el("tr", {}, [
                el("th", { text: "平台" }),
                el("th", { text: "账号别名" }),
                el("th", { text: "语种" }),
                el("th", { text: "定时发布时间 (publish_at)" }),
                el("th", { text: "操作" }),
              ]),
            ]),
            targetsBody,
          ]),
        ]),
      ]),
    ]);
  }

  function renderProcessingSection() {
    if (state.processingJobs.length === 0) {
      return el("div", { className: "empty-state", text: "workspace/02_processing/ 暂无中间渲染产物。" });
    }
    const kw = state.processingFilter.trim().toLowerCase();
    const filtered = state.processingJobs.filter((j) =>
      !kw || (j.job_id || "").toLowerCase().includes(kw)
    );
    const active =
      filtered.find((j) => j.job_id === state.selectedProcessingId) ||
      filtered[0] ||
      state.processingJobs[0];
    if (active) state.selectedProcessingId = active.job_id;

    const searchIn = el("input", {
      type: "search",
      placeholder: "过滤 job_id...",
      value: state.processingFilter,
      style: { width: "100%", marginBottom: "6px" },
      onInput: (e) => {
        state.processingFilter = e.target.value;
        render();
      },
    });

    const listPane = el("div", { className: "list-pane" }, [searchIn]);
    for (const job of filtered) {
      listPane.appendChild(
        el(
          "div",
          {
            className: `list-item${active && active.job_id === job.job_id ? " active" : ""}`,
            onClick: () => {
              state.selectedProcessingId = job.job_id;
              render();
            },
          },
          [
            el("div", { className: "list-item-main" }, [
              el("div", { className: "list-item-title", text: job.job_id }),
              el("div", {
                className: "list-item-sub",
                text: `文件数：${(job.files || []).length} · ${(job.files || []).slice(0, 3).join(", ")}`,
              }),
            ]),
          ]
        )
      );
    }

    const rightPane = el("div", {});
    if (active) {
      rightPane.appendChild(
        el("section", { className: "panel" }, [
          el("div", { className: "panel-header" }, [
            el("h3", { className: "panel-title", text: `中间产物：${active.job_id}` }),
            el("span", { className: "badge", text: `${(active.files || []).length} 项文件/目录` }),
          ]),
          el(
            "div",
            { style: { display: "flex", flexWrap: "wrap", gap: "6px" } },
            (active.files || []).map((f) => el("code", { className: "badge", text: f }))
          ),
        ])
      );

      if (active.copy && Object.keys(active.copy).length > 0) {
        rightPane.appendChild(
          el("section", { className: "panel" }, [
            el("h4", { className: "panel-title", style: { marginBottom: "8px" }, text: "文案产物 (copy.json)" }),
            el("pre", { className: "code-box", text: JSON.stringify(active.copy, null, 2) }),
          ])
        );
      }
      if (active.render_info && Object.keys(active.render_info).length > 0) {
        rightPane.appendChild(
          el("section", { className: "panel" }, [
            el("h4", { className: "panel-title", style: { marginBottom: "8px" }, text: "渲染信息 (render_info.json)" }),
            el("pre", { className: "code-box", text: JSON.stringify(active.render_info, null, 2) }),
          ])
        );
      }
      if (active.subs_preview) {
        rightPane.appendChild(
          el("section", { className: "panel" }, [
            el("h4", { className: "panel-title", style: { marginBottom: "8px" }, text: "字幕预览 (subs.ass)" }),
            el("pre", { className: "code-box", text: active.subs_preview }),
          ])
        );
      }
    }

    return el("div", { className: "split-layout" }, [listPane, rightPane]);
  }

  function renderBrandSection() {
    const brand = state.brandData || { readme: "", groups: [] };
    const groups = Array.isArray(brand.groups) ? brand.groups : [];
    const activeGroups = groups.filter((g) => !g.archived);
    const archivedGroups = groups.filter((g) => g.archived);

    const out = el("div", {});

    if (brand.readme) {
      const mdBox = el("div", { className: "md-reader" });
      mdBox.innerHTML = renderSafeMarkdown(brand.readme);
      out.appendChild(
        el("section", { className: "panel" }, [
          el("div", { className: "panel-header" }, [
            el("h3", { className: "panel-title", text: "频道品牌定位与简介（assets/brand/README.md）" }),
            el(
              "button",
              {
                className: "btn btn-secondary btn-xs",
                type: "button",
                onClick: () => copyText(brand.readme, "频道品牌简介"),
              },
              "一键复制简介"
            ),
          ]),
          mdBox,
        ])
      );
    }

    const renderGroupCards = (grp) => {
      const assets = Array.isArray(grp.assets) ? grp.assets : [];
      return el("section", { className: "panel" }, [
        el("div", { className: "panel-header" }, [
          el("h3", { className: "panel-title", text: grp.title || grp.id }),
          el("span", { className: `badge ${grp.archived ? "warn" : "ok"}`, text: grp.archived ? "历史归档" : "当前主力" }),
        ]),
        el(
          "div",
          { className: "grid-auto" },
          assets.map((asset) => {
            const url = safeHttpUrl(asset.url, "");
            const sizeKb = asset.size_bytes ? `${(asset.size_bytes / 1024).toFixed(1)} KB` : "";
            return el(
              "div",
              {
                className: "panel",
                style: {
                  marginBottom: "0",
                  borderColor: asset.recommended ? "var(--ok)" : undefined,
                },
              },
              [
                el("div", { className: "panel-header" }, [
                  el("strong", { text: asset.name }),
                  asset.recommended ? el("span", { className: "badge ok", text: "推荐使用 ★" }) : null,
                ]),
                url
                  ? el("img", {
                      src: url,
                      alt: asset.name,
                      style: {
                        width: "100%",
                        maxHeight: "180px",
                        objectFit: "contain",
                        background: "var(--bg-input)",
                        borderRadius: "6px",
                        marginBottom: "8px",
                      },
                    })
                  : null,
                el("div", { style: { display: "flex", justifyContent: "space-between", alignItems: "center", gap: "8px", fontSize: "12px" } }, [
                  el("span", { className: "panel-sub", text: sizeKb }),
                  el(
                    "button",
                    {
                      className: "btn btn-ghost btn-xs",
                      type: "button",
                      onClick: () => copyText(asset.rel_path || asset.name, "素材路径"),
                    },
                    "复制相对路径"
                  ),
                ]),
              ]
            );
          })
        ),
      ]);
    };

    for (const grp of activeGroups) {
      out.appendChild(renderGroupCards(grp));
    }

    if (archivedGroups.length > 0) {
      out.appendChild(
        el("div", { style: { marginBottom: "12px" } }, [
          el(
            "button",
            {
              className: "btn btn-secondary btn-sm",
              type: "button",
              onClick: () => {
                state.showArchiveBrand = !state.showArchiveBrand;
                render();
              },
            },
            state.showArchiveBrand ? "收起历史弃用品牌归档 (archive_wonderloop)" : "展开查看历史归档 (archive_wonderloop)"
          ),
        ])
      );
      if (state.showArchiveBrand) {
        for (const grp of archivedGroups) {
          out.appendChild(renderGroupCards(grp));
        }
      }
    }

    return out;
  }

  function render() {
    clearEl(container);
    container.appendChild(renderCommandBar());
    container.appendChild(renderTabs());
    if (state.activeSection === "ready") {
      container.appendChild(renderReadySection());
    } else if (state.activeSection === "processing") {
      container.appendChild(renderProcessingSection());
    } else {
      container.appendChild(renderBrandSection());
    }
  }

  await loadAllData();
  render();

  ctx.onTaskFinished((task) => {
    if (task.action && task.action.startsWith("render.")) {
      loadAllData().then(render).catch(() => {});
    }
  });
}
