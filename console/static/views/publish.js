/**
 * 多平台发布队列与归档视图（publish.js）
 * 支持脱敏账号就绪度、publish doctor、publish plan 排期、干跑预览、两步令牌二次确认真实外发、04_published 归档抽检与日志筛选
 */

import {
  apiFetch,
  clearEl,
  closeModal,
  el,
  formatTime,
  openModal,
  PLATFORM_LABELS,
  safeHttpUrl,
  showToast,
  triggerTask,
  updateNavBadges,
} from "/static/app.js";

const ALL_PLATFORMS = ["youtube", "douyin", "xiaohongshu", "bilibili", "kuaishou", "tencent", "x"];

const STATE_BADGE_MAP = {
  pending: { cls: "accent", text: "待发布" },
  ready: { cls: "accent", text: "就绪" },
  success: { cls: "ok", text: "已发布" },
  succeeded: { cls: "ok", text: "已发布" },
  failed: { cls: "danger", text: "失败" },
  skipped: { cls: "warn", text: "已跳过" },
};

export async function renderPublishView(container, ctx) {
  const state = {
    data: null,
    bottomTab: "queue", // queue | published | logs
    // 队列筛选
    qPlatform: "",
    qState: "",
    qJob: "",
    // 日志筛选
    logStatus: "",
    logPlatform: "",
    logJob: "",
    // 已归档视频弹窗预览或内联选中
    selectedPublishedDir: "",
    // 发布执行参数
    runPlatforms: new Set(),
    runJobs: new Set(),
    runLimit: "",
    runNoMove: false,
    runForce: false,
  };

  async function loadPublishState() {
    const params = new URLSearchParams({ limit: "200" });
    if (state.logStatus) params.set("status", state.logStatus);
    if (state.logPlatform) params.set("platform", state.logPlatform);
    if (state.logJob.trim()) params.set("job_id", state.logJob.trim());

    const data = await apiFetch(`/api/publish/state?${params.toString()}`);
    state.data = data;
    const stats = data.stats || {};
    updateNavBadges({ publishQueue: stats.queue_total ?? (data.queue || []).length });
  }

  function buildPublishFilterParams() {
    const limitNum = Number(state.runLimit);
    return {
      platform: state.runPlatforms.size > 0 ? Array.from(state.runPlatforms) : null,
      job: state.runJobs.size > 0 ? Array.from(state.runJobs) : null,
      limit: state.runLimit !== "" && Number.isFinite(limitNum) && limitNum >= 1 ? Math.min(100, Math.floor(limitNum)) : null,
      no_move: Boolean(state.runNoMove),
      force: Boolean(state.runForce),
    };
  }

  async function openRealPublishConfirmModal() {
    const filterParams = buildPublishFilterParams();
    let challenge;
    try {
      challenge = await apiFetch("/api/publish/confirm-token", {
        method: "POST",
        body: filterParams,
      });
    } catch (err) {
      showToast(`申请发布确认令牌失败：${err.message}`, "danger", 5000);
      return;
    }

    const summary = challenge.summary || {};
    const targets = Array.isArray(summary.targets) ? summary.targets : [];
    const warnings = Array.isArray(summary.warnings) ? summary.warnings : [];
    const requiredPhrase = challenge.required_phrase || "确认真实发布";
    let remainSec = Number(challenge.expires_in_sec) || 120;

    const timerBadge = el("span", { className: "badge warn", text: `令牌有效期 ${remainSec}s` });
    const chkAck = el("input", { type: "checkbox", checked: false });
    const phraseInput = el("input", {
      type: "text",
      placeholder: `请输入：${requiredPhrase}`,
      style: { width: "100%" },
    });
    const submitBtn = el(
      "button",
      {
        className: "btn btn-danger",
        type: "button",
        disabled: true,
      },
      "确认执行真实发布"
    );

    const updateSubmitReady = () => {
      const ok = remainSec > 0 && chkAck.checked && phraseInput.value.trim() === requiredPhrase;
      submitBtn.disabled = !ok;
    };

    chkAck.addEventListener("change", updateSubmitReady);
    phraseInput.addEventListener("input", updateSubmitReady);

    const countdownId = setInterval(() => {
      remainSec = Math.max(0, remainSec - 1);
      timerBadge.textContent = remainSec > 0 ? `令牌有效期 ${remainSec}s` : "令牌已过期，请重新申请";
      if (remainSec <= 0) {
        timerBadge.className = "badge danger";
        updateSubmitReady();
        clearInterval(countdownId);
      }
    }, 1000);

    submitBtn.addEventListener("click", async () => {
      clearInterval(countdownId);
      const token = challenge.confirm_token;
      const phrase = phraseInput.value.trim();
      closeModal();
      await triggerTask("publish.run", {
        ...filterParams,
        dry_run: false,
        confirm_token: token,
        confirm_phrase: phrase,
      });
    });

    const targetRows = targets.slice(0, 60).map((t) =>
      el("tr", {}, [
        el("td", { className: "mono", text: t.job_id || "—" }),
        el("td", { text: PLATFORM_LABELS[t.platform] || t.platform || "—" }),
        el("td", { text: t.account || "—" }),
        el("td", { text: t.lang || "—" }),
        el("td", { className: "mono", text: t.publish_at ? formatTime(t.publish_at) : "立即发布" }),
      ])
    );

    const bodyNode = el("div", { style: { display: "flex", flexDirection: "column", gap: "12px" } }, [
      el("div", { className: "alert danger" }, [
        el("div", { style: { display: "flex", justifyContent: "space-between", alignItems: "center", gap: "8px" } }, [
          el("strong", { text: "高风险操作警告：即将执行真实网络外发" }),
          timerBadge,
        ]),
        el("div", {
          style: { marginTop: "6px" },
          text: `本次预计涉及 ${summary.job_count ?? 0} 个任务、共 ${summary.target_count ?? targets.length} 个发布目标。`,
        }),
        ...warnings.map((w) => el("div", { style: { marginTop: "4px" }, text: `• ${w}` })),
      ]),
      targets.length > 0
        ? el("div", { className: "table-wrap", style: { maxHeight: "200px", overflowY: "auto" } }, [
            el("table", { className: "data-table" }, [
              el("thead", {}, [
                el("tr", {}, [
                  el("th", { text: "任务 ID" }),
                  el("th", { text: "平台" }),
                  el("th", { text: "账号" }),
                  el("th", { text: "语种" }),
                  el("th", { text: "计划时间" }),
                ]),
              ]),
              el("tbody", {}, targetRows),
            ]),
          ])
        : el("div", { className: "alert warn", text: "当前筛选条件下没有待外发目标（可能已发布或已跳过）。" }),
      el("label", { className: "chk-label" }, [
        chkAck,
        "我已核对受影响平台账号与目标清单，确认向外部平台执行真实上传。",
      ]),
      el("div", { className: "form-field" }, [
        el("label", { text: `为防止误触，请输入确认短语「${requiredPhrase}」：` }),
        phraseInput,
      ]),
    ]);

    openModal({
      title: "真实发布二次确认",
      bodyNode,
      onClose: () => clearInterval(countdownId),
      footerNodes: [
        el(
          "button",
          {
            className: "btn btn-secondary",
            type: "button",
            onClick: () => {
              clearInterval(countdownId);
              closeModal();
            },
          },
          "取消"
        ),
        submitBtn,
      ],
    });
  }

  function renderAccountReadinessBar() {
    const accounts = state.data?.accounts || {};
    const stats = state.data?.stats || {};
    const badges = [];
    for (const [plat, accList] of Object.entries(accounts)) {
      const names = Array.isArray(accList) ? accList : [];
      badges.push(
        el("span", {
          className: `badge ${names.length ? "ok" : ""}`,
          text: `${PLATFORM_LABELS[plat] || plat}: ${names.length ? `${names.join(", ")} ✓` : "未配置"}`,
        })
      );
    }

    return el("section", { className: "panel" }, [
      el("div", { className: "panel-header" }, [
        el("div", {}, [
          el("h2", { className: "panel-title", text: "账号就绪度与发布态势（凭据已脱敏）" }),
          el("div", {
            className: "panel-sub",
            text: `队列目标 ${stats.queue_total ?? 0} 条 · 已归档 ${stats.published_count ?? 0} 条 · 日志成功 ${stats.log_success ?? 0} / 失败 ${stats.log_failed ?? 0}`,
          }),
        ]),
        el(
          "button",
          {
            className: "btn btn-secondary btn-sm",
            type: "button",
            onClick: () => triggerTask("publish.doctor", {}),
          },
          "环境与账号体检 (publish doctor)"
        ),
      ]),
      el("div", { style: { display: "flex", flexWrap: "wrap", gap: "8px" } }, badges),
    ]);
  }

  function getDefaultPlanStartIso() {
    const d = new Date(Date.now() + 86400000);
    const pad = (n) => String(n).padStart(2, "0");
    const offsetMin = -d.getTimezoneOffset();
    const sign = offsetMin >= 0 ? "+" : "-";
    const absMin = Math.abs(offsetMin);
    const tzH = pad(Math.floor(absMin / 60));
    const tzM = pad(absMin % 60);
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T18:00:00${sign}${tzH}:${tzM}`;
  }

  function renderPlanPanel() {
    const startInput = el("input", {
      type: "text",
      value: getDefaultPlanStartIso(),
      placeholder: "必填，例如 2026-12-13T18:00:00+08:00",
      style: { width: "260px" },
    });
    const perDayInput = el("input", { type: "number", value: "2", min: "1", max: "20", style: { width: "68px" } });
    const jitterInput = el("input", { type: "number", value: "15", min: "0", max: "120", style: { width: "68px" } });
    const chkOverwrite = el("input", { type: "checkbox", checked: false });
    const planPlatforms = new Set();

    const platChks = ALL_PLATFORMS.map((p) => {
      const c = el("input", {
        type: "checkbox",
        onChange: (e) => {
          if (e.target.checked) planPlatforms.add(p);
          else planPlatforms.delete(p);
        },
      });
      return el("label", { className: "chk-label" }, [c, PLATFORM_LABELS[p] || p]);
    });

    const runPlan = (dryRun) => {
      const startVal = startInput.value.trim();
      if (!startVal) {
        showToast("请填写起始排期时间（ISO8601 格式，例如 2026-12-13T18:00:00+08:00）", "danger");
        startInput.focus();
        return;
      }
      const params = {
        start: startVal,
        per_day: Math.min(20, Math.max(1, Number(perDayInput.value) || 2)),
        jitter_min: Math.min(120, Math.max(0, Number(jitterInput.value) || 0)),
        overwrite: chkOverwrite.checked,
        dry_run: Boolean(dryRun),
      };
      if (planPlatforms.size > 0) params.platform = Array.from(planPlatforms);
      triggerTask("publish.plan", params);
    };

    return el("section", { className: "panel" }, [
      el("div", { className: "panel-header" }, [
        el("h3", { className: "panel-title", text: "发布排期规划 (publish plan)" }),
        el("div", { style: { display: "flex", gap: "8px", flexWrap: "wrap" } }, [
          el("button", { className: "btn btn-primary btn-sm", type: "button", onClick: () => runPlan(true) }, "预览排期 (--dry-run)"),
          el("button", { className: "btn btn-warn btn-sm", type: "button", onClick: () => runPlan(false) }, "应用排期写回 meta.json"),
        ]),
      ]),
      el("div", { style: { display: "flex", flexWrap: "wrap", gap: "10px", alignItems: "center", marginBottom: "8px" } }, [
        el("label", { className: "inline-label" }, ["起始时间", startInput]),
        el("label", { className: "inline-label" }, ["每日条数", perDayInput]),
        el("label", { className: "inline-label" }, ["随机抖动(分)", jitterInput]),
        el("label", { className: "chk-label" }, [chkOverwrite, "覆盖已有排期"]),
      ]),
      el("div", { style: { display: "flex", flexWrap: "wrap", gap: "10px", alignItems: "center" } }, [
        el("span", { className: "inline-label", text: "限定平台（不勾则全平台）：" }),
        ...platChks,
      ]),
    ]);
  }

  function renderRunControlPanel() {
    const platCheckboxes = ALL_PLATFORMS.map((p) => {
      const c = el("input", {
        type: "checkbox",
        checked: state.runPlatforms.has(p),
        onChange: (e) => {
          if (e.target.checked) state.runPlatforms.add(p);
          else state.runPlatforms.delete(p);
        },
      });
      return el("label", { className: "chk-label" }, [c, PLATFORM_LABELS[p] || p]);
    });

    const limitIn = el("input", {
      type: "number",
      min: "1",
      max: "100",
      placeholder: "不限",
      value: state.runLimit,
      style: { width: "78px" },
      onInput: (e) => {
        state.runLimit = e.target.value;
      },
    });
    const chkNoMove = el("input", {
      type: "checkbox",
      checked: state.runNoMove,
      onChange: (e) => {
        state.runNoMove = e.target.checked;
      },
    });
    const chkForce = el("input", {
      type: "checkbox",
      checked: state.runForce,
      onChange: (e) => {
        state.runForce = e.target.checked;
      },
    });

    return el("section", { className: "panel" }, [
      el("div", { className: "panel-header" }, [
        el("div", {}, [
          el("h3", { className: "panel-title", text: "安全发布执行台" }),
          el("div", {
            className: "panel-sub",
            text: `已限定任务：${state.runJobs.size > 0 ? Array.from(state.runJobs).join(", ") : "全部待发任务（可在下方队列勾选指定任务）"}`,
          }),
        ]),
        el("div", { style: { display: "flex", gap: "10px", flexWrap: "wrap" } }, [
          el(
            "button",
            {
              className: "btn btn-primary",
              type: "button",
              onClick: () => {
                const params = buildPublishFilterParams();
                triggerTask("publish.run", { ...params, dry_run: true });
              },
            },
            "干跑预览 (publish run --dry-run)"
          ),
          el(
            "button",
            {
              className: "btn btn-danger",
              type: "button",
              onClick: openRealPublishConfirmModal,
            },
            "真实发布（执行外发）"
          ),
        ]),
      ]),
      el("div", { style: { display: "flex", flexWrap: "wrap", gap: "10px", alignItems: "center", marginBottom: "8px" } }, [
        el("span", { className: "inline-label", text: "目标平台（不勾则全平台）：" }),
        ...platCheckboxes,
      ]),
      el("div", { style: { display: "flex", flexWrap: "wrap", gap: "12px", alignItems: "center" } }, [
        el("label", { className: "inline-label" }, ["最多处理条数 (limit)", limitIn]),
        el("label", { className: "chk-label" }, [chkNoMove, "发布后不移入 04_published (--no-move)"]),
        el("label", { className: "chk-label" }, [chkForce, "强制重发 (--force)"]),
        state.runJobs.size > 0
          ? el(
              "button",
              {
                className: "btn btn-ghost btn-xs",
                type: "button",
                onClick: () => {
                  state.runJobs.clear();
                  render();
                },
              },
              "清空已选 job 过滤"
            )
          : null,
      ]),
    ]);
  }

  function renderQueueTab() {
    const queue = Array.isArray(state.data?.queue) ? state.data.queue : [];
    const filtered = queue.filter((q) => {
      if (state.qPlatform && q.platform !== state.qPlatform) return false;
      if (state.qState) {
        const qSt = String(q.state || "");
        if (state.qState === "failed") {
          if (!qSt.startsWith("failed")) return false;
        } else if (qSt !== state.qState) {
          return false;
        }
      }
      if (state.qJob.trim() && !(q.job_id || "").toLowerCase().includes(state.qJob.trim().toLowerCase())) return false;
      return true;
    });

    const toolbar = el("div", { className: "toolbar" }, [
      el(
        "select",
        {
          onChange: (e) => {
            state.qPlatform = e.target.value;
            render();
          },
        },
        [
          el("option", { value: "", text: "全部平台" }),
          ...ALL_PLATFORMS.map((p) =>
            el("option", { value: p, text: PLATFORM_LABELS[p] || p, selected: state.qPlatform === p })
          ),
        ]
      ),
      el(
        "select",
        {
          onChange: (e) => {
            state.qState = e.target.value;
            render();
          },
        },
        [
          el("option", { value: "", text: "全部状态" }),
          el("option", { value: "pending", text: "待发布 (pending)", selected: state.qState === "pending" }),
          el("option", { value: "success", text: "已发布 (success)", selected: state.qState === "success" }),
          el("option", { value: "failed", text: "失败 (failed)", selected: state.qState === "failed" }),
        ]
      ),
      el("input", {
        type: "search",
        placeholder: "筛选 job_id...",
        value: state.qJob,
        onInput: (e) => {
          state.qJob = e.target.value;
          render();
        },
      }),
      el("span", { className: "badge accent", text: `队列 ${filtered.length} / ${queue.length}` }),
    ]);

    if (filtered.length === 0) {
      return el("div", {}, [toolbar, el("div", { className: "empty-state", text: "当前筛选条件下无待发布队列项。" })]);
    }

    const tbody = el("tbody");
    for (const q of filtered) {
      const rawState = String(q.state || "");
      let sb;
      if (rawState.startsWith("failed")) {
        const suffix = rawState.slice("failed".length).trim();
        sb = { cls: "danger", text: suffix ? `失败 ${suffix}` : "失败" };
      } else {
        sb = STATE_BADGE_MAP[rawState] || { cls: "", text: rawState || "—" };
      }
      const chk = el("input", {
        type: "checkbox",
        checked: state.runJobs.has(q.job_id),
        title: "勾选此 job_id 限定发布范围",
        onChange: (e) => {
          if (e.target.checked) state.runJobs.add(q.job_id);
          else state.runJobs.delete(q.job_id);
          render();
        },
      });
      tbody.appendChild(
        el("tr", {}, [
          el("td", {}, chk),
          el("td", { className: "mono", text: q.job_id || "—" }),
          el("td", {}, el("span", { className: "badge accent", text: PLATFORM_LABELS[q.platform] || q.platform })),
          el("td", { text: q.account || "—" }),
          el("td", { text: q.lang || "—" }),
          el("td", { className: "mono", text: q.publish_at ? formatTime(q.publish_at) : "未定时" }),
          el("td", {}, el("span", { className: `badge ${sb.cls}`, text: sb.text })),
          el("td", { style: { maxWidth: "280px", fontSize: "12px", color: "var(--text-muted)" }, text: q.error || "—" }),
        ])
      );
    }

    return el("div", {}, [
      toolbar,
      el("div", { className: "table-wrap" }, [
        el("table", { className: "data-table" }, [
          el("thead", {}, [
            el("tr", {}, [
              el("th", { text: "选" }),
              el("th", { text: "任务 ID" }),
              el("th", { text: "平台" }),
              el("th", { text: "账号" }),
              el("th", { text: "语种" }),
              el("th", { text: "计划时间" }),
              el("th", { text: "状态" }),
              el("th", { text: "最近备注/错误" }),
            ]),
          ]),
          tbody,
        ]),
      ]),
    ]);
  }

  function renderPublishedTab() {
    const jobs = Array.isArray(state.data?.published_jobs) ? state.data.published_jobs : [];
    if (jobs.length === 0) {
      return el("div", { className: "empty-state", text: "workspace/04_published/ 暂无已归档作品。" });
    }

    const openVideoModal = (item, videoUrl, coverUrl, label) => {
      const safeV = safeHttpUrl(videoUrl, "");
      const safeC = safeHttpUrl(coverUrl, "");
      openModal({
        title: `已归档作品抽检 · ${item.dir_name || item.job_id} (${label})`,
        bodyNode: safeV
          ? el("div", { className: "video-9x16-wrap" }, [
              el("video", { src: safeV, poster: safeC || undefined, controls: true, preload: "metadata", playsinline: true }),
            ])
          : el("div", { className: "alert warn", text: "无可用视频文件" }),
        footerNodes: [el("button", { className: "btn btn-primary", type: "button", onClick: closeModal }, "关闭")],
      });
    };

    return el(
      "div",
      { className: "grid-auto" },
      jobs.map((item) => {
        const meta = item.meta || {};
        const variants = Array.isArray(item.variants) ? item.variants : [];
        const coverUrl = safeHttpUrl(item.cover_url, "");

        return el("article", { className: "panel", style: { marginBottom: "0" } }, [
          el("div", { className: "panel-header" }, [
            el("div", { style: { minWidth: "0" } }, [
              el("strong", { className: "mono", text: item.dir_name || item.job_id }),
              item.dir_name && item.dir_name !== item.job_id
                ? el("div", { className: "panel-sub", text: `job_id: ${item.job_id}` })
                : null,
            ]),
            el("span", { className: "badge ok", text: "已归档" }),
          ]),
          coverUrl
            ? el("img", {
                src: coverUrl,
                alt: item.job_id,
                style: {
                  width: "100%",
                  height: "150px",
                  objectFit: "cover",
                  borderRadius: "6px",
                  marginBottom: "8px",
                  background: "var(--bg-input)",
                },
              })
            : null,
          el("div", { style: { fontWeight: "600", marginBottom: "4px" }, text: meta.title_zh || meta.title_en || "未命名" }),
          el("div", { className: "panel-sub", style: { marginBottom: "10px" }, text: meta.title_en || "" }),
          el("div", { style: { display: "flex", flexWrap: "wrap", gap: "6px" } }, [
            item.video_url
              ? el(
                  "button",
                  {
                    className: "btn btn-primary btn-xs",
                    type: "button",
                    onClick: () => openVideoModal(item, item.video_url, item.cover_url, "主成片"),
                  },
                  "播放主成片"
                )
              : null,
            ...variants.map((v) =>
              el(
                "button",
                {
                  className: "btn btn-secondary btn-xs",
                  type: "button",
                  onClick: () => openVideoModal(item, v.video_url, v.cover_url, (v.lang || "变体").toUpperCase()),
                },
                `播放 ${(v.lang || "").toUpperCase()}`
              )
            ),
          ]),
        ]);
      })
    );
  }

  function renderLogsTab() {
    const logs = Array.isArray(state.data?.logs) ? state.data.logs : [];

    const toolbar = el("div", { className: "toolbar" }, [
      el(
        "select",
        {
          onChange: async (e) => {
            state.logStatus = e.target.value;
            await loadPublishState();
            render();
          },
        },
        [
          el("option", { value: "", text: "全部状态", selected: state.logStatus === "" }),
          el("option", { value: "success", text: "仅看成功 (success)", selected: state.logStatus === "success" }),
          el("option", { value: "failed", text: "仅看失败 (failed)", selected: state.logStatus === "failed" }),
        ]
      ),
      el(
        "select",
        {
          onChange: async (e) => {
            state.logPlatform = e.target.value;
            await loadPublishState();
            render();
          },
        },
        [
          el("option", { value: "", text: "全部平台", selected: state.logPlatform === "" }),
          ...ALL_PLATFORMS.map((p) =>
            el("option", { value: p, text: PLATFORM_LABELS[p] || p, selected: state.logPlatform === p })
          ),
        ]
      ),
      el("input", {
        type: "search",
        placeholder: "按 job_id 搜索并回车...",
        value: state.logJob,
        onKeydown: async (e) => {
          if (e.key === "Enter") {
            state.logJob = e.target.value;
            await loadPublishState();
            render();
          }
        },
        onInput: (e) => {
          state.logJob = e.target.value;
        },
      }),
      el(
        "button",
        {
          className: "btn btn-secondary btn-sm",
          type: "button",
          onClick: async () => {
            await loadPublishState();
            render();
          },
        },
        "查询日志"
      ),
      el("span", { className: "badge", text: `显示 ${logs.length} 条` }),
    ]);

    if (logs.length === 0) {
      return el("div", {}, [toolbar, el("div", { className: "empty-state", text: "没有符合条件的发布日志记录。" })]);
    }

    const tbody = el("tbody");
    for (const row of logs) {
      const ok = row.success === true || row.status === "success";
      const safeLink = safeHttpUrl(row.url, "");
      tbody.appendChild(
        el("tr", {}, [
          el("td", { className: "mono", text: formatTime(row.ts) }),
          el("td", { className: "mono", text: row.job_id || "—" }),
          el("td", {}, el("span", { className: "badge accent", text: PLATFORM_LABELS[row.platform] || row.platform || "—" })),
          el("td", { text: `${row.account || "—"} (${row.lang || "—"})` }),
          el("td", {}, el("span", { className: `badge ${ok ? "ok" : "danger"}`, text: ok ? "成功" : row.status || "失败" })),
          el("td", {}, [
            safeLink
              ? el("a", { href: safeLink, target: "_blank", rel: "noopener noreferrer", text: row.video_id || "查看外链" })
              : el("span", { className: "mono", text: row.video_id || "—" }),
          ]),
          el("td", { style: { maxWidth: "320px", fontSize: "12px", color: "var(--text-muted)" }, text: row.error || "—" }),
        ])
      );
    }

    return el("div", {}, [
      toolbar,
      el("div", { className: "table-wrap" }, [
        el("table", { className: "data-table" }, [
          el("thead", {}, [
            el("tr", {}, [
              el("th", { text: "时间" }),
              el("th", { text: "任务 ID" }),
              el("th", { text: "平台" }),
              el("th", { text: "账号/语种" }),
              el("th", { text: "结果" }),
              el("th", { text: "视频 ID / 链接" }),
              el("th", { text: "错误详情（已清洗 ANSI）" }),
            ]),
          ]),
          tbody,
        ]),
      ]),
    ]);
  }

  function renderBottomTabs() {
    const stats = state.data?.stats || {};
    const tabs = [
      { id: "queue", label: `待发布队列矩阵 (${stats.queue_total ?? (state.data?.queue || []).length})` },
      { id: "published", label: `已归档作品 (${stats.published_count ?? (state.data?.published_jobs || []).length})` },
      { id: "logs", label: `执行日志 publish_log.jsonl (${stats.log_total ?? (state.data?.logs || []).length})` },
    ];
    return el(
      "div",
      { className: "tabs" },
      tabs.map((t) =>
        el(
          "button",
          {
            className: `tab-btn${state.bottomTab === t.id ? " active" : ""}`,
            type: "button",
            onClick: () => {
              state.bottomTab = t.id;
              render();
            },
          },
          t.label
        )
      )
    );
  }

  function render() {
    clearEl(container);
    container.appendChild(renderAccountReadinessBar());
    container.appendChild(renderPlanPanel());
    container.appendChild(renderRunControlPanel());
    container.appendChild(renderBottomTabs());

    if (state.bottomTab === "queue") {
      container.appendChild(renderQueueTab());
    } else if (state.bottomTab === "published") {
      container.appendChild(renderPublishedTab());
    } else {
      container.appendChild(renderLogsTab());
    }
  }

  await loadPublishState();
  render();

  ctx.onTaskFinished((task) => {
    if (task.action && task.action.startsWith("publish.")) {
      loadPublishState().then(render).catch(() => {});
    }
  });
}
