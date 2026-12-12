/**
 * Media Factory 工作室 Web 控制台前端主入口
 * 职责：路由调度、全局状态、防 DOM XSS 工具、统一 API 客户端、主题持久化、底部任务终端抽屉
 */

import { renderOverviewView } from "/static/views/overview.js";
import { renderRadarView } from "/static/views/radar.js";
import { renderTrackAView } from "/static/views/trackA.js";
import { renderNovelView } from "/static/views/novel.js";
import { renderRenderView } from "/static/views/render.js";
import { renderPublishView } from "/static/views/publish.js";

// ==================== 中文标签字典 ====================

export const SOURCE_LABELS = {
  reddit: "Reddit",
  youtube: "YouTube",
  bilibili: "Bilibili",
  manual: "手动链接",
};

export const ROUTE_LABELS = {
  overseas_to_cn: "海外→国内",
  cn_to_overseas: "国内→海外",
  track_a_inspiration: "轨道A灵感",
  ai_original: "AI 原创",
};

export const PLATFORM_LABELS = {
  youtube: "YouTube",
  douyin: "抖音",
  xiaohongshu: "小红书",
  bilibili: "Bilibili",
  kuaishou: "快手",
  tencent: "微信视频号",
  x: "X (Twitter)",
};

export const TASK_STATUS_LABELS = {
  queued: "排队中",
  running: "运行中",
  succeeded: "已完成",
  failed: "失败",
  cancelled: "已取消",
};

const ROUTE_META = {
  overview: {
    title: "全局总览",
    subtitle: "流水线运行态势与碎片时间 3 分钟操作台",
    render: renderOverviewView,
  },
  radar: {
    title: "爆款雷达",
    subtitle: "候选选品、批量勾选写回与 inbox.txt 管理",
    render: renderRadarView,
  },
  trackA: {
    title: "轨道 A 视觉奇观",
    subtitle: "Veo 提示词批次、分段视频预览与交接渲染",
    render: renderTrackAView,
  },
  novel: {
    title: "怪谈小说与 AI 漫剧",
    subtitle: "世界观规则锁、动态分集正文、分镜与 Flow 抽卡",
    render: renderNovelView,
  },
  render: {
    title: "成片渲染与品牌资产",
    subtitle: "03_ready 成片抽检、meta.json 编辑与 Dreamlet Verse 品牌库",
    render: renderRenderView,
  },
  publish: {
    title: "多平台发布与归档",
    subtitle: "账号就绪度、排期规划、干跑预览与安全二次确认外发",
    render: renderPublishView,
  },
};

// ==================== 防 DOM XSS 与安全工具 ====================

const HTML_ESCAPE_MAP = {
  "&": "&amp;",
  "<": "&lt;",
  ">": "&gt;",
  '"': "&quot;",
  "'": "&#39;",
};

/**
 * 严格转义 HTML 特殊字符，防止外部文本拼接引发 DOM XSS
 */
export function escapeHtml(value) {
  if (value === null || value === undefined) return "";
  return String(value).replace(/[&<>"']/g, (ch) => HTML_ESCAPE_MAP[ch]);
}

/**
 * 校验外部或同源 URL，仅允许 http(s) 与站内根路径 /，彻底拦截 javascript:/data: 等危险协议
 */
export function safeHttpUrl(raw, fallback = "") {
  if (typeof raw !== "string") return fallback;
  const trimmed = raw.trim();
  if (!trimmed) return fallback;
  if (trimmed.startsWith("/") && !trimmed.startsWith("//")) {
    return trimmed;
  }
  try {
    const parsed = new URL(trimmed);
    if (parsed.protocol === "http:" || parsed.protocol === "https:") {
      return parsed.toString();
    }
  } catch {
    return fallback;
  }
  return fallback;
}

/**
 * 安全构建 DOM 元素：文本一律经 createTextNode 插入，绝不调用 innerHTML
 */
export function el(tag, attrs = {}, children = null) {
  const node = document.createElement(tag);
  if (attrs) {
    for (const [key, val] of Object.entries(attrs)) {
      if (val === null || val === undefined || val === false) continue;
      if (key === "className") {
        node.className = String(val);
      } else if (key === "text") {
        node.textContent = String(val);
      } else if (key === "style" && typeof val === "object") {
        Object.assign(node.style, val);
      } else if (key === "dataset" && typeof val === "object") {
        for (const [dk, dv] of Object.entries(val)) {
          if (dv !== undefined && dv !== null) {
            node.dataset[dk] = String(dv);
          }
        }
      } else if (key.startsWith("on") && typeof val === "function") {
        node.addEventListener(key.slice(2).toLowerCase(), val);
      } else if (key === "checked" || key === "disabled" || key === "selected" || key === "hidden" || key === "readOnly") {
        node[key] = Boolean(val);
      } else if (key === "value") {
        node.value = String(val);
      } else {
        node.setAttribute(key, val === true ? "" : String(val));
      }
    }
  }
  if (children !== null && children !== undefined) {
    appendChildren(node, children);
  }
  return node;
}

function appendChildren(parent, children) {
  if (Array.isArray(children)) {
    for (const child of children) {
      appendChildren(parent, child);
    }
    return;
  }
  if (children === null || children === undefined || children === false) return;
  if (children instanceof Node) {
    parent.appendChild(children);
  } else {
    parent.appendChild(document.createTextNode(String(children)));
  }
}

export function clearEl(node) {
  if (node) node.textContent = "";
}

/**
 * 安全 Markdown 渲染器：
 * 先对全文执行严格 HTML 转义，再将轻量语法（标题、引用、无序列表、行内粗斜体与行内代码）渲染为受控结构
 */
export function renderSafeMarkdown(mdText) {
  const escaped = escapeHtml(mdText || "");
  const lines = escaped.replace(/\r\n/g, "\n").split("\n");
  const out = [];
  let inList = false;

  const formatInline = (line) => {
    return line
      .replace(/`([^`]+)`/g, "<code>$1</code>")
      .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
      .replace(/\*([^*]+)\*/g, "<em>$1</em>");
  };

  const closeList = () => {
    if (inList) {
      out.push("</ul>");
      inList = false;
    }
  };

  for (const rawLine of lines) {
    const trimmed = rawLine.trim();
    if (!trimmed) {
      closeList();
      continue;
    }
    if (trimmed.startsWith("### ")) {
      closeList();
      out.push(`<h3>${formatInline(trimmed.slice(4))}</h3>`);
    } else if (trimmed.startsWith("## ")) {
      closeList();
      out.push(`<h2>${formatInline(trimmed.slice(3))}</h2>`);
    } else if (trimmed.startsWith("# ")) {
      closeList();
      out.push(`<h1>${formatInline(trimmed.slice(2))}</h1>`);
    } else if (trimmed.startsWith("&gt; ")) {
      closeList();
      out.push(`<blockquote>${formatInline(trimmed.slice(5))}</blockquote>`);
    } else if (trimmed.startsWith("- ") || trimmed.startsWith("* ")) {
      if (!inList) {
        out.push("<ul>");
        inList = true;
      }
      out.push(`<li>${formatInline(trimmed.slice(2))}</li>`);
    } else {
      closeList();
      out.push(`<p>${formatInline(trimmed)}</p>`);
    }
  }
  closeList();
  return out.join("\n");
}

// ==================== 格式化与交互辅助 ====================

export function formatNum(n) {
  const num = Number(n) || 0;
  if (num >= 1e8) return `${(num / 1e8).toFixed(1)}亿`;
  if (num >= 1e4) return `${(num / 1e4).toFixed(1)}万`;
  return String(Math.round(num));
}

export function formatTime(iso) {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return String(iso);
  const pad = (v) => String(v).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

export function formatAge(iso) {
  if (!iso) return "";
  const ms = Date.parse(iso);
  if (Number.isNaN(ms)) return "";
  const days = (Date.now() - ms) / 86400000;
  if (days < 1) return "今天";
  return `${Math.floor(days)} 天前`;
}

export async function copyText(text, label = "内容") {
  const content = String(text ?? "");
  if (!content) {
    showToast(`${label}为空，无需复制`, "warn");
    return false;
  }
  try {
    await navigator.clipboard.writeText(content);
    showToast(`已复制${label}`, "ok");
    return true;
  } catch {
    // 兜底方案（适配部分非 HTTPS 环境剪贴板限制）
    const ta = document.createElement("textarea");
    ta.value = content;
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.select();
    try {
      document.execCommand("copy");
      showToast(`已复制${label}`, "ok");
      return true;
    } catch {
      showToast(`复制${label}失败，请手动复制`, "danger");
      return false;
    } finally {
      ta.remove();
    }
  }
}

export function showToast(message, type = "info", durationMs = 3200) {
  const stack = document.getElementById("toastStack");
  if (!stack) return;
  const item = el("div", { className: `toast-item ${type}` }, [
    el("span", { text: message }),
  ]);
  stack.appendChild(item);
  setTimeout(() => {
    item.remove();
  }, durationMs);
}

/**
 * 构造可开关的同源 iframe 预览容器（带明确安全边界说明）
 */
export function createIframePreviewBox({ url, title, noticeText, onClose }) {
  const safeUrl = safeHttpUrl(url, "");
  if (!safeUrl) {
    return el("div", { className: "alert warn", text: "预览地址无效，无法加载。" });
  }
  const openBtn = el(
    "a",
    {
      className: "btn btn-ghost btn-xs",
      href: safeUrl,
      target: "_blank",
      rel: "noopener noreferrer",
    },
    "新标签页打开"
  );
  const closeBtn = el(
    "button",
    {
      className: "btn btn-ghost btn-xs",
      type: "button",
      onClick: () => {
        if (typeof onClose === "function") onClose();
      },
    },
    "收起预览"
  );
  const iframe = el("iframe", {
    title: title || "本地页面预览",
    src: safeUrl,
    sandbox: "allow-scripts allow-same-origin",
  });
  return el("div", { className: "iframe-box" }, [
    el("div", { className: "iframe-notice" }, [
      el("span", {
        text:
          noticeText ||
          `同源受控预览（沙箱模式，仅加载本地产物）：${title || safeUrl}`,
      }),
      el("div", { style: { display: "flex", gap: "6px" } }, [openBtn, closeBtn]),
    ]),
    iframe,
  ]);
}

// ==================== 全局模态框 ====================

export function openModal({ title, bodyNode, footerNodes = [], onClose = null }) {
  const root = document.getElementById("modalRoot");
  if (!root) return;
  clearEl(root);

  const handleClose = () => {
    closeModal();
    if (typeof onClose === "function") onClose();
  };

  const closeBtn = el(
    "button",
    { className: "icon-btn", type: "button", title: "关闭", onClick: handleClose },
    "✕"
  );

  const dialog = el("div", { className: "modal-dialog", role: "dialog", "aria-modal": "true" }, [
    el("div", { className: "modal-header" }, [
      el("h3", { className: "modal-title", text: title || "提示" }),
      closeBtn,
    ]),
    el("div", { className: "modal-body" }, bodyNode),
    footerNodes.length ? el("div", { className: "modal-footer" }, footerNodes) : null,
  ]);

  root.appendChild(dialog);
  root.hidden = false;

  root.onclick = (e) => {
    if (e.target === root) handleClose();
  };
}

export function closeModal() {
  const root = document.getElementById("modalRoot");
  if (!root) return;
  root.hidden = true;
  clearEl(root);
  root.onclick = null;
}

// ==================== 统一 API 客户端 ====================

export class ApiError extends Error {
  constructor(message, status, code = "API_ERROR", details = []) {
    super(message);
    this.status = status;
    this.code = code;
    this.details = details;
  }
}

export async function apiFetch(url, options = {}) {
  const method = (options.method || "GET").toUpperCase();
  const fetchOpts = {
    method,
    headers: { ...(options.headers || {}) },
  };

  if (["POST", "PUT", "PATCH", "DELETE"].includes(method)) {
    // 严格遵守第 7.1 节本地 CSRF 防护约定：写请求必须携带 application/json 与 JSON 请求体
    fetchOpts.headers["Content-Type"] = "application/json";
    if (options.body === undefined) {
      fetchOpts.body = "{}";
    } else if (typeof options.body === "string") {
      fetchOpts.body = options.body;
    } else {
      fetchOpts.body = JSON.stringify(options.body);
    }
  }

  let res;
  try {
    res = await fetch(url, fetchOpts);
  } catch (err) {
    throw new ApiError(`无法连接到本地控制台服务：${err.message}`, 0, "NETWORK_ERROR");
  }

  const text = await res.text();
  let data = null;
  if (text) {
    try {
      data = JSON.parse(text);
    } catch {
      data = { error: text };
    }
  }

  if (!res.ok) {
    const msg =
      (data && (data.error || data.message)) ||
      `请求失败（HTTP ${res.status}）`;
    const details = (data && Array.isArray(data.details)) ? data.details : [];
    throw new ApiError(msg, res.status, (data && data.code) || "HTTP_ERROR", details);
  }
  return data;
}

// ==================== 全局状态与任务调度器 ====================

export const appState = {
  route: "overview",
  health: null,
  tasks: [],
  activeTaskId: null,
  taskLogs: new Map(), // task_id -> { lines: string[], nextLine: number }
  drawerExpanded: false,
  pollTimer: null,
  currentViewCleanup: null,
  currentViewTaskHook: null,
  lastFinishedNotified: new Set(),
};

function updateTaskDrawerUI() {
  const drawer = document.getElementById("taskDrawer");
  const select = document.getElementById("drawerTaskSelect");
  const summaryEl = document.getElementById("drawerSummaryText");
  const metaEl = document.getElementById("drawerTaskMeta");
  const logEl = document.getElementById("drawerLogOutput");
  const cancelBtn = document.getElementById("btnCancelActiveTask");
  const badge = document.getElementById("activeTaskBadge");
  const dot = document.getElementById("activeTaskDot");
  const chevron = document.getElementById("drawerChevron");

  if (!drawer) return;
  drawer.classList.toggle("expanded", appState.drawerExpanded);
  drawer.classList.toggle("collapsed", !appState.drawerExpanded);
  chevron.textContent = appState.drawerExpanded ? "▼" : "▲";

  const activeCount = appState.tasks.filter(
    (t) => t.status === "running" || t.status === "queued"
  ).length;
  badge.textContent = String(activeCount);
  dot.className = `status-dot ${activeCount > 0 ? "running" : "ok"}`;

  // 同步下拉任务选项
  const prevVal = appState.activeTaskId || "";
  clearEl(select);
  if (appState.tasks.length === 0) {
    select.appendChild(el("option", { value: "", text: "暂无任务记录" }));
  } else {
    for (const t of appState.tasks) {
      const label = `[${TASK_STATUS_LABELS[t.status] || t.status}] ${t.title_zh || t.action} (${t.task_id})`;
      select.appendChild(el("option", { value: t.task_id, text: label }));
    }
    if (!appState.activeTaskId || !appState.tasks.some((t) => t.task_id === appState.activeTaskId)) {
      appState.activeTaskId = appState.tasks[0].task_id;
    }
    select.value = appState.activeTaskId || prevVal;
  }

  const currentTask = appState.tasks.find((t) => t.task_id === appState.activeTaskId);
  if (!currentTask) {
    summaryEl.textContent = "暂无运行中任务";
    metaEl.textContent = "点击任意模块的任务按钮即可在此查看实时输出日志。";
    logEl.textContent = "";
    cancelBtn.disabled = true;
    return;
  }

  const statusText = TASK_STATUS_LABELS[currentTask.status] || currentTask.status;
  summaryEl.textContent =
    activeCount > 0
      ? `正在执行 ${activeCount} 个任务 · 当前：${currentTask.title_zh || currentTask.action}`
      : `最近任务：${currentTask.title_zh || currentTask.action}（${statusText}）`;

  clearEl(metaEl);
  const statusCls =
    currentTask.status === "succeeded"
      ? "ok"
      : currentTask.status === "failed"
        ? "danger"
        : currentTask.status === "cancelled"
          ? "warn"
          : "accent";

  metaEl.appendChild(el("span", { className: `badge ${statusCls}`, text: statusText }));
  metaEl.appendChild(el("span", { className: "mono", text: `ID: ${currentTask.task_id}` }));
  if (currentTask.command_preview) {
    metaEl.appendChild(el("code", { text: currentTask.command_preview }));
  }
  if (currentTask.duration_sec !== null && currentTask.duration_sec !== undefined) {
    metaEl.appendChild(el("span", { text: `耗时 ${Number(currentTask.duration_sec).toFixed(2)}s` }));
  }
  if (currentTask.error_message) {
    metaEl.appendChild(el("span", { className: "badge danger", text: currentTask.error_message }));
  }

  cancelBtn.disabled = !(currentTask.status === "running" || currentTask.status === "queued");

  const buf = appState.taskLogs.get(currentTask.task_id);
  const lines = buf ? buf.lines : (currentTask.tail_lines || []);
  const wasNearBottom = logEl.scrollHeight - logEl.scrollTop - logEl.clientHeight < 48;
  logEl.textContent = lines.join("\n") || "（尚无日志输出，等待子进程返回...）";
  if (wasNearBottom) {
    logEl.scrollTop = logEl.scrollHeight;
  }
}

export function setDrawerExpanded(expanded) {
  appState.drawerExpanded = Boolean(expanded);
  updateTaskDrawerUI();
}

async function pollSelectedTaskIncremental() {
  const taskId = appState.activeTaskId;
  if (!taskId) return;
  let buf = appState.taskLogs.get(taskId);
  if (!buf) {
    buf = { lines: [], nextLine: 0 };
    appState.taskLogs.set(taskId, buf);
  }
  try {
    const res = await apiFetch(`/api/tasks/${encodeURIComponent(taskId)}?after_line=${buf.nextLine}`);
    if (Array.isArray(res.lines) && res.lines.length > 0) {
      buf.lines.push(...res.lines);
      if (buf.lines.length > 5000) {
        buf.lines = buf.lines.slice(-5000);
      }
    }
    if (typeof res.next_line === "number") {
      buf.nextLine = res.next_line;
    }
    if (res.task) {
      const idx = appState.tasks.findIndex((t) => t.task_id === taskId);
      if (idx >= 0) appState.tasks[idx] = res.task;
      else appState.tasks.unshift(res.task);
      handleTaskCompletionNotify(res.task);
    }
    updateTaskDrawerUI();
  } catch {
    // 单次轮询网络抖动静默忽略，由下一次轮询自动恢复
  }
}

function handleTaskCompletionNotify(task) {
  if (!task || !task.task_id) return;
  const terminal = ["succeeded", "failed", "cancelled"].includes(task.status);
  if (!terminal || appState.lastFinishedNotified.has(task.task_id)) return;

  // 只对由本次页面会话关注过的活跃任务触发弹窗与视图刷新
  if (task._watchedInSession) {
    appState.lastFinishedNotified.add(task.task_id);
    if (task.status === "succeeded") {
      showToast(`任务完成：${task.title_zh || task.action}`, "ok");
    } else if (task.status === "cancelled") {
      showToast(`任务已取消：${task.title_zh || task.action}`, "warn");
    } else {
      showToast(`任务失败：${task.title_zh || task.action}`, "danger", 5000);
    }
    if (typeof appState.currentViewTaskHook === "function") {
      appState.currentViewTaskHook(task);
    }
  }
}

export async function refreshTaskList() {
  try {
    const data = await apiFetch("/api/tasks");
    const list = Array.isArray(data.tasks) ? data.tasks : [];
    const watchedIds = new Set(
      appState.tasks.filter((t) => t._watchedInSession).map((t) => t.task_id)
    );
    appState.tasks = list.map((t) => ({
      ...t,
      _watchedInSession: watchedIds.has(t.task_id) || t.status === "running" || t.status === "queued",
    }));
    for (const t of appState.tasks) {
      handleTaskCompletionNotify(t);
    }
    updateTaskDrawerUI();
  } catch {
    // 忽略周期轮询偶发失败
  }
}

function startTaskPollingLoop() {
  if (appState.pollTimer) clearInterval(appState.pollTimer);
  appState.pollTimer = setInterval(async () => {
    const hasActive = appState.tasks.some(
      (t) => t.status === "running" || t.status === "queued"
    );
    const activeTask = appState.tasks.find((t) => t.task_id === appState.activeTaskId);
    const selectedNeedsMore =
      activeTask && (activeTask.status === "running" || activeTask.status === "queued");

    if (hasActive || selectedNeedsMore) {
      await pollSelectedTaskIncremental();
      await refreshTaskList();
    }
  }, 1200);
}

/**
 * 统一触发后端白名单 CLI 异步任务
 */
export async function triggerTask(action, params = {}, opts = {}) {
  try {
    const res = await apiFetch("/api/tasks/run", {
      method: "POST",
      body: { action, params },
    });
    const task = res.task;
    if (!task) return null;
    task._watchedInSession = true;
    appState.tasks = [task, ...appState.tasks.filter((t) => t.task_id !== task.task_id)];
    appState.activeTaskId = task.task_id;
    appState.taskLogs.set(task.task_id, { lines: [], nextLine: 0 });
    if (!opts.keepCollapsed) {
      appState.drawerExpanded = true;
    }
    updateTaskDrawerUI();
    showToast(`已启动任务：${task.title_zh || action}`, "info");
    await pollSelectedTaskIncremental();
    return task;
  } catch (err) {
    const detailText = err.details && err.details.length ? `（${err.details.join("；")}）` : "";
    showToast(`${err.message}${detailText}`, "danger", 5000);
    throw err;
  }
}

export async function cancelTask(taskId) {
  if (!taskId) return;
  try {
    const res = await apiFetch(`/api/tasks/${encodeURIComponent(taskId)}/cancel`, {
      method: "POST",
      body: {},
    });
    if (res.task) {
      res.task._watchedInSession = true;
      const idx = appState.tasks.findIndex((t) => t.task_id === taskId);
      if (idx >= 0) appState.tasks[idx] = res.task;
    }
    updateTaskDrawerUI();
    showToast("已发送终止信号", "warn");
  } catch (err) {
    showToast(`终止任务失败：${err.message}`, "danger");
  }
}

// ==================== 主题与健康检查 ====================

const THEME_KEY = "mf_console_theme";

function applyTheme(theme) {
  const mode = theme === "light" ? "light" : "dark";
  document.documentElement.setAttribute("data-theme", mode);
  try {
    localStorage.setItem(THEME_KEY, mode);
  } catch {
    // 忽略隐私模式 localStorage 异常
  }
  const label = document.getElementById("themeLabel");
  const icon = document.getElementById("themeIcon");
  if (label) label.textContent = mode === "dark" ? "浅色模式" : "深色模式";
  if (icon) icon.textContent = mode === "dark" ? "☀" : "☾";
}

export async function refreshHealth() {
  const wsEl = document.getElementById("workspacePath");
  const ffDot = document.getElementById("ffmpegDot");
  const ffText = document.getElementById("ffmpegText");
  const verEl = document.getElementById("appVersionText");
  try {
    const h = await apiFetch("/api/health");
    appState.health = h;
    if (wsEl) {
      wsEl.textContent = h.workspace_dir || "未知路径";
      wsEl.title = h.workspace_dir || "";
    }
    if (ffDot && ffText) {
      ffDot.className = `status-dot ${h.ffmpeg_ready ? "ok" : "warn"}`;
      ffText.textContent = h.ffmpeg_ready ? "FFmpeg 就绪" : "FFmpeg 未就绪";
    }
    if (verEl && h.version) {
      verEl.textContent = `控制台 v${h.version} · 离线可用`;
    }
  } catch (err) {
    if (ffDot && ffText) {
      ffDot.className = "status-dot danger";
      ffText.textContent = "服务未连通";
    }
    if (wsEl) wsEl.textContent = err.message;
  }
}

export function updateNavBadges({ candidatesSelected, readyJobs, publishQueue }) {
  const setBadge = (id, val) => {
    const node = document.getElementById(id);
    if (!node) return;
    if (typeof val === "number" && val >= 0) {
      node.textContent = String(val);
      node.hidden = false;
    }
  };
  if (candidatesSelected !== undefined) setBadge("badgeRadar", candidatesSelected);
  if (readyJobs !== undefined) setBadge("badgeRender", readyJobs);
  if (publishQueue !== undefined) setBadge("badgePublish", publishQueue);
}

// ==================== 路由与页面加载 ====================

function parseRouteFromHash() {
  const raw = (window.location.hash || "#overview").replace(/^#/, "").split("?")[0];
  return ROUTE_META[raw] ? raw : "overview";
}

export function navigateTo(routeName) {
  const target = ROUTE_META[routeName] ? routeName : "overview";
  if (window.location.hash !== `#${target}`) {
    window.location.hash = `#${target}`;
  } else {
    renderCurrentRoute();
  }
}

async function renderCurrentRoute() {
  const routeName = parseRouteFromHash();
  appState.route = routeName;
  const meta = ROUTE_META[routeName];

  // 清理旧视图钩子
  if (typeof appState.currentViewCleanup === "function") {
    try {
      appState.currentViewCleanup();
    } catch {
      // 忽略清理异常
    }
  }
  appState.currentViewCleanup = null;
  appState.currentViewTaskHook = null;

  document.getElementById("pageTitle").textContent = meta.title;
  document.getElementById("pageSubtitle").textContent = meta.subtitle;

  document.querySelectorAll("#navList .nav-item").forEach((a) => {
    a.classList.toggle("active", a.dataset.route === routeName);
  });

  // 窄屏自动收起移动抽屉
  document.getElementById("appShell").classList.remove("mobile-nav-open");
  document.getElementById("sidebarBackdrop").hidden = true;

  const root = document.getElementById("viewRoot");
  clearEl(root);
  root.appendChild(el("div", { className: "loading-box", text: `正在加载「${meta.title}」...` }));

  try {
    const res = await meta.render(root, {
      setCleanup: (fn) => {
        appState.currentViewCleanup = fn;
      },
      onTaskFinished: (fn) => {
        appState.currentViewTaskHook = fn;
      },
    });
    if (typeof res === "function") {
      appState.currentViewCleanup = res;
    }
  } catch (err) {
    clearEl(root);
    root.appendChild(
      el("div", { className: "alert danger" }, [
        el("strong", { text: `加载「${meta.title}」失败：` }),
        el("span", { text: err.message || "未知错误" }),
      ])
    );
  }
}

// ==================== 初始化事件绑定 ====================

function bindShellEvents() {
  const shell = document.getElementById("appShell");
  const backdrop = document.getElementById("sidebarBackdrop");

  document.getElementById("btnSidebarToggle").addEventListener("click", () => {
    if (window.innerWidth <= 760) {
      const opening = !shell.classList.contains("mobile-nav-open");
      shell.classList.toggle("mobile-nav-open", opening);
      backdrop.hidden = !opening;
    } else {
      shell.classList.toggle("sidebar-collapsed");
    }
  });

  document.getElementById("btnSidebarClose").addEventListener("click", () => {
    shell.classList.remove("mobile-nav-open");
    backdrop.hidden = true;
  });

  backdrop.addEventListener("click", () => {
    shell.classList.remove("mobile-nav-open");
    backdrop.hidden = true;
  });

  document.getElementById("btnThemeToggle").addEventListener("click", () => {
    const curr = document.documentElement.getAttribute("data-theme") || "dark";
    applyTheme(curr === "dark" ? "light" : "dark");
  });

  document.getElementById("btnRefreshView").addEventListener("click", () => {
    refreshHealth();
    refreshTaskList();
    renderCurrentRoute();
  });

  document.getElementById("btnTasksDrawerToggle").addEventListener("click", () => {
    setDrawerExpanded(!appState.drawerExpanded);
  });
  document.getElementById("btnDrawerExpand").addEventListener("click", () => {
    setDrawerExpanded(!appState.drawerExpanded);
  });

  document.getElementById("drawerTaskSelect").addEventListener("change", async (e) => {
    appState.activeTaskId = e.target.value || null;
    if (appState.activeTaskId) {
      appState.taskLogs.set(appState.activeTaskId, { lines: [], nextLine: 0 });
      await pollSelectedTaskIncremental();
    }
    updateTaskDrawerUI();
  });

  document.getElementById("btnCancelActiveTask").addEventListener("click", () => {
    if (appState.activeTaskId) cancelTask(appState.activeTaskId);
  });

  document.getElementById("btnClearLogFilter").addEventListener("click", () => {
    const logEl = document.getElementById("drawerLogOutput");
    if (logEl) logEl.scrollTop = logEl.scrollHeight;
  });

  window.addEventListener("hashchange", renderCurrentRoute);
  window.addEventListener("keydown", (e) => {
    if (e.key === "Escape") closeModal();
  });
}

async function bootstrap() {
  let savedTheme = "dark";
  try {
    savedTheme = localStorage.getItem(THEME_KEY) || "dark";
  } catch {
    savedTheme = "dark";
  }
  applyTheme(savedTheme);
  bindShellEvents();
  startTaskPollingLoop();

  await Promise.all([refreshHealth(), refreshTaskList()]);
  if (appState.activeTaskId) {
    await pollSelectedTaskIncremental();
  }
  await renderCurrentRoute();
}

bootstrap();
