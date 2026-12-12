/**
 * 全局总览视图（overview.js）
 * 展示流水线漏斗卡片、碎片时间 3 分钟快捷操作台、Dreamlet Verse 品牌名片、最近任务与最近发布日志
 */

import {
  apiFetch,
  clearEl,
  closeModal,
  el,
  formatTime,
  navigateTo,
  openModal,
  PLATFORM_LABELS,
  safeHttpUrl,
  setDrawerExpanded,
  showToast,
  TASK_STATUS_LABELS,
  triggerTask,
  updateNavBadges,
  appState,
} from "/static/app.js";

async function openLatestReadyPreviewModal() {
  try {
    const data = await apiFetch("/api/render/jobs");
    const ready = Array.isArray(data.ready_jobs) ? data.ready_jobs : [];
    if (ready.length === 0) {
      showToast("当前 03_ready/ 暂无待发成片，正在跳转成片视图", "warn");
      navigateTo("render");
      return;
    }
    const latest = ready[0];
    const meta = latest.meta || {};
    const videoUrl = safeHttpUrl(latest.video_url, "");
    const coverUrl = safeHttpUrl(latest.cover_url, "");

    const body = el("div", {}, [
      el("div", { style: { marginBottom: "10px", display: "flex", gap: "8px", flexWrap: "wrap", alignItems: "center" } }, [
        el("strong", { text: latest.job_id }),
        el("span", { className: "badge accent", text: `Track ${meta.track || "?"}` }),
        el("span", { className: "badge", text: `${latest.file_size_mb ?? "—"} MB` }),
      ]),
      el("p", { style: { margin: "0 0 10px", fontWeight: "600" }, text: meta.title_zh || meta.title_en || "无标题" }),
      videoUrl
        ? el("div", { className: "video-9x16-wrap" }, [
            el("video", {
              src: videoUrl,
              poster: coverUrl || undefined,
              controls: true,
              preload: "metadata",
              playsinline: true,
            }),
          ])
        : el("div", { className: "alert warn", text: "未找到可播放视频文件" }),
    ]);

    openModal({
      title: "最新待发成片快速抽检",
      bodyNode: body,
      footerNodes: [
        el(
          "button",
          {
            className: "btn btn-secondary",
            type: "button",
            onClick: () => {
              closeModal();
              navigateTo("render");
            },
          },
          "前往成片编辑页"
        ),
        el(
          "button",
          { className: "btn btn-primary", type: "button", onClick: closeModal },
          "关闭"
        ),
      ],
    });
  } catch (err) {
    showToast(`加载成片失败：${err.message}`, "danger");
  }
}

export async function renderOverviewView(container, ctx) {
  const loadAndRender = async () => {
    const data = await apiFetch("/api/overview");
    const counts = data.counts || {};
    const accounts = data.accounts || {};
    const brand = data.brand || {};
    const recentTasks = Array.isArray(data.recent_tasks) ? data.recent_tasks : [];
    const recentLogs = Array.isArray(data.recent_publish_logs) ? data.recent_publish_logs : [];

    updateNavBadges({
      candidatesSelected: counts.candidates_selected ?? 0,
      readyJobs: counts.ready_jobs ?? 0,
      publishQueue: counts.ready_jobs ?? 0,
    });

    clearEl(container);

    // 1. 流水线漏斗卡片
    const funnelItems = [
      { label: "雷达候选池", val: counts.candidates_total ?? 0, foot: `已勾选 ${counts.candidates_selected ?? 0} · 手动链接 ${counts.inbox_urls ?? 0}`, route: "radar" },
      { label: "轨道 A 批次", val: counts.tracka_batches ?? 0, foot: "Veo 提示词与分段片段", route: "trackA" },
      { label: "怪谈小说连载", val: counts.novel_series ?? 0, foot: `已写 ${counts.novel_episodes ?? 0} 集章节`, route: "novel" },
      { label: "渲染中间产物", val: counts.processing_jobs ?? 0, foot: "workspace/02_processing/", route: "render" },
      { label: "待发布成片", val: counts.ready_jobs ?? 0, foot: "workspace/03_ready/", route: "render" },
      { label: "已发布归档", val: counts.published_jobs ?? 0, foot: `日志成功 ${counts.publish_log_success ?? 0} / 失败 ${counts.publish_log_failed ?? 0}`, route: "publish" },
    ];

    const funnelEl = el(
      "section",
      { className: "funnel-grid" },
      funnelItems.map((item) =>
        el(
          "div",
          {
            className: "stat-card",
            title: "点击进入对应模块",
            onClick: () => navigateTo(item.route),
          },
          [
            el("div", { className: "stat-label", text: item.label }),
            el("div", { className: "stat-value", text: String(item.val) }),
            el("div", { className: "stat-foot", text: item.foot }),
          ]
        )
      )
    );
    container.appendChild(funnelEl);

    // 2. 碎片时间 3 分钟快捷操作台
    const quickPanel = el("section", { className: "panel" }, [
      el("div", { className: "panel-header" }, [
        el("h2", { className: "panel-title", text: "碎片时间 3 分钟快捷操作台" }),
        el("span", { className: "panel-sub", text: "零额外付费、不阻塞浏览器，随时可切换页面抽检视频" }),
      ]),
      el("div", { style: { display: "flex", flexWrap: "wrap", gap: "10px" } }, [
        el(
          "button",
          {
            className: "btn btn-primary",
            type: "button",
            onClick: () => triggerTask("radar.run", { dry_run: true }),
          },
          "雷达离线演示 (Dry-Run)"
        ),
        el(
          "button",
          {
            className: "btn btn-secondary",
            type: "button",
            onClick: openLatestReadyPreviewModal,
          },
          "最新成片快速抽检"
        ),
        el(
          "button",
          {
            className: "btn btn-ok",
            type: "button",
            onClick: () => triggerTask("publish.run", { dry_run: true }),
          },
          "发布干跑预览 (--dry-run)"
        ),
        el(
          "button",
          {
            className: "btn btn-secondary",
            type: "button",
            onClick: () => triggerTask("publish.doctor", {}),
          },
          "发布环境体检 (doctor)"
        ),
        el(
          "button",
          {
            className: "btn btn-ghost",
            type: "button",
            onClick: () => triggerTask("trackA.selftest", {}),
          },
          "轨道 A 离线自测"
        ),
      ]),
    ]);
    container.appendChild(quickPanel);

    // 3. 品牌名片 + 脱敏账号状态
    const avatarUrl = safeHttpUrl(brand.recommended_avatar_url, "");
    const bannerUrl = safeHttpUrl(brand.banner_url, "");
    const accountBadges = [];
    for (const [plat, list] of Object.entries(accounts)) {
      const names = Array.isArray(list) ? list : [];
      accountBadges.push(
        el("span", {
          className: `badge ${names.length ? "ok" : ""}`,
          text: `${PLATFORM_LABELS[plat] || plat}: ${names.length ? names.join(", ") : "未配置"}`,
        })
      );
    }

    const brandPanel = el("section", { className: "panel" }, [
      el("div", { className: "panel-header" }, [
        el("h2", { className: "panel-title", text: "频道品牌与账号就绪度" }),
        el(
          "button",
          { className: "btn btn-ghost btn-sm", type: "button", onClick: () => navigateTo("render") },
          "管理品牌资产 →"
        ),
      ]),
      el("div", { className: "grid-2" }, [
        el("div", { className: "brand-card-hero" }, [
          avatarUrl
            ? el("img", { className: "brand-avatar", src: avatarUrl, alt: "Dreamlet Verse 推荐头像" })
            : null,
          el("div", { style: { minWidth: "0", flex: "1" } }, [
            el("div", { style: { fontSize: "16px", fontWeight: "700" }, text: "Dreamlet Verse" }),
            el("div", {
              className: "panel-sub mono",
              text: `${brand.channel_handle || "@dreamletverse"} · 标识 ${brand.active_channel || "dreamlet_verse"}`,
            }),
            el("div", { style: { marginTop: "8px", display: "flex", flexWrap: "wrap", gap: "6px" } }, accountBadges),
          ]),
        ]),
        el("div", {}, [
          bannerUrl
            ? el("img", { className: "brand-banner-preview", src: bannerUrl, alt: "频道横幅预览" })
            : el("div", { className: "empty-state", text: "暂无横幅预览" }),
        ]),
      ]),
    ]);
    container.appendChild(brandPanel);

    // 4. 最近任务 & 最近发布日志
    const bottomGrid = el("div", { className: "grid-2" });

    // 最近控制台任务
    const taskPanel = el("section", { className: "panel" }, [
      el("div", { className: "panel-header" }, [
        el("h2", { className: "panel-title", text: "最近控制台任务" }),
        el(
          "button",
          { className: "btn btn-ghost btn-xs", type: "button", onClick: () => setDrawerExpanded(true) },
          "展开任务终端"
        ),
      ]),
    ]);
    if (recentTasks.length === 0) {
      taskPanel.appendChild(el("div", { className: "empty-state", text: "本轮尚未执行后台任务" }));
    } else {
      const listNode = el("div", { style: { display: "flex", flexDirection: "column", gap: "8px" } });
      for (const t of recentTasks.slice(0, 8)) {
        const cls =
          t.status === "succeeded" ? "ok" : t.status === "failed" ? "danger" : t.status === "cancelled" ? "warn" : "accent";
        listNode.appendChild(
          el(
            "div",
            {
              className: "list-item",
              onClick: () => {
                appState.activeTaskId = t.task_id;
                setDrawerExpanded(true);
              },
            },
            [
              el("div", { className: "list-item-main" }, [
                el("div", { className: "list-item-title", text: t.title_zh || t.action }),
                el("div", { className: "list-item-sub mono", text: `${t.task_id} · ${formatTime(t.created_at)}` }),
              ]),
              el("span", { className: `badge ${cls}`, text: TASK_STATUS_LABELS[t.status] || t.status }),
            ]
          )
        );
      }
      taskPanel.appendChild(listNode);
    }
    bottomGrid.appendChild(taskPanel);

    // 最近发布日志摘要
    const logPanel = el("section", { className: "panel" }, [
      el("div", { className: "panel-header" }, [
        el("h2", { className: "panel-title", text: `最近发布日志（共 ${counts.publish_log_total ?? recentLogs.length} 条）` }),
        el(
          "button",
          { className: "btn btn-ghost btn-xs", type: "button", onClick: () => navigateTo("publish") },
          "查看全部队列 →"
        ),
      ]),
    ]);
    if (recentLogs.length === 0) {
      logPanel.appendChild(el("div", { className: "empty-state", text: "暂无发布执行记录" }));
    } else {
      const logList = el("div", { style: { display: "flex", flexDirection: "column", gap: "8px" } });
      for (const entry of recentLogs.slice(0, 8)) {
        const ok = entry.success === true || entry.status === "success";
        logList.appendChild(
          el("div", { className: "list-item", style: { cursor: "default" } }, [
            el("div", { className: "list-item-main" }, [
              el("div", {
                className: "list-item-title",
                text: `${entry.job_id || "—"} → ${PLATFORM_LABELS[entry.platform] || entry.platform || "—"} (${entry.account || "—"})`,
              }),
              el("div", {
                className: "list-item-sub",
                text: `${formatTime(entry.ts)}${entry.error ? ` · ${entry.error}` : ""}`,
              }),
            ]),
            el("span", { className: `badge ${ok ? "ok" : "danger"}`, text: ok ? "成功" : "失败" }),
          ])
        );
      }
      logPanel.appendChild(logList);
    }
    bottomGrid.appendChild(logPanel);

    container.appendChild(bottomGrid);
  };

  await loadAndRender();
  ctx.onTaskFinished(() => {
    loadAndRender().catch(() => {});
  });
}
