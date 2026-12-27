// LioDesktop v0.3.0 UI 逻辑: 主题系统 / 原生对话框 / 安全 Markdown / 雷达 / 多轮流式问答 / 核验台 / 返图合版 / 设置
const $ = s => document.querySelector(s);
const $$ = s => Array.from(document.querySelectorAll(s));

/* =====================================================================
 * Toast: 非阻塞悬浮提示(配合 aria-live="polite")
 * =================================================================== */
const TOAST_ICON = { success: "✓", error: "✕", warn: "!", info: "i" };
function toast(msg, kind = "info", ms = 3200) {
  const box = $("#toast-box");
  if (!box) return;
  const el = document.createElement("div");
  el.className = "toast " + kind;
  const ico = document.createElement("span");
  ico.className = "t-ico";
  ico.setAttribute("aria-hidden", "true");
  ico.textContent = TOAST_ICON[kind] || "i";
  const body = document.createElement("span");
  body.className = "t-msg";
  body.textContent = msg;
  el.append(ico, body);
  // 最多同时展示 3 条 Toast, 防止连续操作时右下角堆叠遮挡内容
  while (box.children.length >= 3) {
    box.firstElementChild.remove();
  }
  box.appendChild(el);
  const kill = () => {
    el.classList.add("out");
    setTimeout(() => el.remove(), 220);
  };
  el.addEventListener("click", kill);
  setTimeout(kill, ms);
  return el;
}

/* =====================================================================
 * 全局异常守护: 未捕获异常/未处理的 Promise 一律友好提示 + 落盘后端日志
 * =================================================================== */
let _errToastAt = 0;
function reportClientError(kind, detail) {
  const now = Date.now();
  if (now - _errToastAt > 8000) {
    _errToastAt = now;
    toast("检测到系统微小异常，已自动记录错误日志", "warn", 4200);
  }
  try {
    fetch("/api/client-error", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ kind, detail: String(detail || "").slice(0, 1000) }),
    });
  } catch (_) { /* 记录失败不能再抛 */ }
}
window.addEventListener("error", e => reportClientError("error", `${e.message} @ ${e.filename}:${e.lineno}`));
window.addEventListener("unhandledrejection", e => {
  const r = e.reason;
  reportClientError("unhandledrejection", (r && (r.stack || r.message)) || r);
});

/* =====================================================================
 * 通用工具 & XSS 安全 Markdown 渲染(支持 GFM 表格 + 代码块复制 + 协议白名单)
 * =================================================================== */
function escapeHtml(s) {
  return String(s == null ? "" : s)
    .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
}

function safeUrl(raw) {
  const s = String(raw || "").trim();
  if (/^(https?:\/\/|mailto:)/i.test(s)) return s;
  return "";
}

const MD_SANITIZER_CFG = {
  elements: [
    "p", "br", "b", "strong", "i", "em", "code", "pre", "blockquote", "hr",
    "h3", "h4", "ul", "ol", "li", "a", "div", "span", "button",
    "table", "thead", "tbody", "tr", "th", "td",
  ],
  attributes: ["class", "href", "target", "rel", "type", "scope", "data-code-idx"],
};

function safeSetHtml(el, html) {
  if (!el) return;
  if ("setHTML" in Element.prototype) {
    try {
      el.setHTML(html, { sanitizer: MD_SANITIZER_CFG });
      return;
    } catch (_) { /* 某些实验版本配置不兼容时平滑回退 */ }
  }
  el.innerHTML = html;
}

function renderInlineMd(raw) {
  const codeTokens = [];
  let s = escapeHtml(raw);
  // 保护行内代码不被后续粗体/斜体/链接规则破坏
  s = s.replace(/`([^`]+)`/g, (_, code) => {
    const idx = codeTokens.length;
    codeTokens.push(`<code>${code}</code>`);
    return `\u0000IC${idx}\u0000`;
  });
  s = s.replace(/\[([^\]]+)\]\(([^)\s]+)\)/g, (_, label, url) => {
    const clean = safeUrl(url.replace(/&amp;/g, "&"));
    if (!clean) return label;
    return `<a href="${escapeHtml(clean)}" target="_blank" rel="noopener noreferrer">${label}</a>`;
  });
  s = s.replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>");
  s = s.replace(/(^|[^*])\*([^*\n]+)\*(?!\*)/g, "$1<em>$2</em>");
  s = s.replace(/\u0000IC(\d+)\u0000/g, (_, i) => codeTokens[Number(i)] || "");
  return s;
}

function parseTableRow(line) {
  let trimmed = line.trim();
  if (trimmed.startsWith("|")) trimmed = trimmed.slice(1);
  if (trimmed.endsWith("|")) trimmed = trimmed.slice(0, -1);
  return trimmed.split("|").map(c => c.trim());
}

function isTableSep(line) {
  const t = line.trim();
  if (!t.includes("|") || !t.includes("-")) return false;
  return /^\|?(\s*:?-{3,}:?\s*\|)+\s*:?-{3,}:?\s*\|?$/.test(t);
}

function mdRender(text) {
  const src = String(text == null ? "" : text).replace(/\r\n/g, "\n");
  // 1. 提取围栏代码块, 保留原始换行与缩进
  const codeBlocks = [];
  const placeholderText = src.replace(/```([a-zA-Z0-9_+-]*)\n([\s\S]*?)```/g, (_, lang, code) => {
    const idx = codeBlocks.length;
    const langLabel = escapeHtml(lang || "code");
    const cleanCode = code.replace(/\n$/, "");
    codeBlocks.push(
      `<div class="md-code-wrap">` +
        `<div class="md-code-head"><span>${langLabel}</span>` +
        `<button type="button" class="md-code-copy">复制代码</button></div>` +
        `<pre><code>${escapeHtml(cleanCode)}</code></pre>` +
      `</div>`
    );
    return `\n\u0000CB${idx}\u0000\n`;
  });

  const lines = placeholderText.split("\n");
  const out = [];
  let i = 0;

  while (i < lines.length) {
    const line = lines[i];
    const trimmed = line.trim();

    if (!trimmed) { i += 1; continue; }

    // 代码块占位符
    const cbMatch = trimmed.match(/^\u0000CB(\d+)\u0000$/);
    if (cbMatch) {
      out.push(codeBlocks[Number(cbMatch[1])] || "");
      i += 1;
      continue;
    }

    // 水平线
    if (/^(-{3,}|\*{3,}|_{3,})$/.test(trimmed)) {
      out.push("<hr>");
      i += 1;
      continue;
    }

    // 标题
    if (/^#{1,4}\s+/.test(trimmed)) {
      const level = trimmed.startsWith("###") ? "h4" : "h3";
      const content = trimmed.replace(/^#{1,4}\s+/, "");
      out.push(`<${level}>${renderInlineMd(content)}</${level}>`);
      i += 1;
      continue;
    }

    // GFM 表格
    if (trimmed.includes("|") && i + 1 < lines.length && isTableSep(lines[i + 1])) {
      const headers = parseTableRow(lines[i]);
      i += 2;
      const bodyRows = [];
      while (i < lines.length && lines[i].trim().includes("|") && lines[i].trim()) {
        bodyRows.push(parseTableRow(lines[i]));
        i += 1;
      }
      const thHtml = headers.map(h => `<th scope="col">${renderInlineMd(h)}</th>`).join("");
      const tbHtml = bodyRows.map(cols =>
        `<tr>${headers.map((_, ci) => `<td>${renderInlineMd(cols[ci] || "")}</td>`).join("")}</tr>`
      ).join("");
      out.push(`<div class="md-table-wrap"><table class="md-table"><thead><tr>${thHtml}</tr></thead><tbody>${tbHtml}</tbody></table></div>`);
      continue;
    }

    // 引用块
    if (trimmed.startsWith(">")) {
      const quoteLines = [];
      while (i < lines.length && lines[i].trim().startsWith(">")) {
        quoteLines.push(renderInlineMd(lines[i].trim().replace(/^>\s?/, "")));
        i += 1;
      }
      out.push(`<blockquote>${quoteLines.join("<br>")}</blockquote>`);
      continue;
    }

    // 无序列表(合并缩进续行, 防止软换行截断列表)
    if (/^[-*•]\s+/.test(trimmed)) {
      const items = [];
      while (i < lines.length && /^[-*•]\s+/.test(lines[i].trim())) {
        let itemText = lines[i].trim().replace(/^[-*•]\s+/, "");
        i += 1;
        while (i < lines.length && /^\s{2,}\S/.test(lines[i]) && !/^[-*•]\s+/.test(lines[i].trim()) && !/^\d+[.、)]\s+/.test(lines[i].trim())) {
          itemText += " " + lines[i].trim();
          i += 1;
        }
        items.push(`<li>${renderInlineMd(itemText)}</li>`);
      }
      out.push(`<ul>${items.join("")}</ul>`);
      continue;
    }

    // 有序列表(合并缩进续行, 保持连续编号 1. 2. 3.)
    if (/^\d+[.、)]\s+/.test(trimmed)) {
      const items = [];
      while (i < lines.length && /^\d+[.、)]\s+/.test(lines[i].trim())) {
        let itemText = lines[i].trim().replace(/^\d+[.、)]\s+/, "");
        i += 1;
        while (i < lines.length && /^\s{2,}\S/.test(lines[i]) && !/^[-*•]\s+/.test(lines[i].trim()) && !/^\d+[.、)]\s+/.test(lines[i].trim())) {
          itemText += " " + lines[i].trim();
          i += 1;
        }
        items.push(`<li>${renderInlineMd(itemText)}</li>`);
      }
      out.push(`<ol>${items.join("")}</ol>`);
      continue;
    }

    // 普通段落(合并连续非空普通行)
    const para = [];
    while (
      i < lines.length &&
      lines[i].trim() &&
      !/^\u0000CB\d+\u0000$/.test(lines[i].trim()) &&
      !/^#{1,4}\s+/.test(lines[i].trim()) &&
      !/^[-*•]\s+/.test(lines[i].trim()) &&
      !/^\d+[.、)]\s+/.test(lines[i].trim()) &&
      !lines[i].trim().startsWith(">") &&
      !/^(-{3,}|\*{3,}|_{3,})$/.test(lines[i].trim()) &&
      !(lines[i].trim().includes("|") && i + 1 < lines.length && isTableSep(lines[i + 1]))
    ) {
      para.push(renderInlineMd(lines[i]));
      i += 1;
    }
    out.push(`<p>${para.join("<br>")}</p>`);
  }

  return `<div class="md-body">${out.join("")}</div>`;
}

function skeleton(n = 4) {
  return '<div class="skeleton">' + Array.from({ length: n }, () => `
    <div class="sk-card">
      <div class="sk-line sk-title"></div>
      <div class="sk-line sk-80"></div>
      <div class="sk-line sk-60"></div>
    </div>`).join("") + "</div>";
}

function emptyState(icon, title, desc, tags = [], attr = "data-q") {
  const tagHtml = tags.length
    ? `<div class="es-tags">${tags.map(t => `<button type="button" class="tag" ${attr}="${escapeHtml(t)}">${escapeHtml(t)}</button>`).join("")}</div>`
    : "";
  return `<div class="empty-state">
    <div class="es-icon" aria-hidden="true">${icon}</div>
    <div class="es-title">${escapeHtml(title)}</div>
    <div class="es-desc">${escapeHtml(desc)}</div>${tagHtml}
  </div>`;
}

async function copyText(text) {
  try {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch (_) { /* 落到兜底 */ }
  const ta = document.createElement("textarea");
  ta.value = text;
  ta.style.position = "fixed";
  ta.style.opacity = "0";
  document.body.appendChild(ta);
  ta.select();
  let ok = false;
  try { ok = document.execCommand("copy"); } catch (_) { ok = false; }
  ta.remove();
  return ok;
}

function formatCount(n) {
  const num = Number(n || 0);
  if (num >= 1_000_000) return (num / 1_000_000).toFixed(1) + "M";
  if (num >= 10_000) return (num / 1_000).toFixed(1) + "k";
  return num.toLocaleString("en-US");
}

/* =====================================================================
 * 原生 <dialog closedby="any"> 弹窗与 Safari/WebKit Light-Dismiss 兜底
 * =================================================================== */
function wireLightDismissDialog(dialog) {
  if (!dialog) return;
  if (!("closedBy" in HTMLDialogElement.prototype)) {
    dialog.addEventListener("click", event => {
      if (event.target !== dialog) return;
      const rect = dialog.getBoundingClientRect();
      const inside = (
        rect.top <= event.clientY &&
        event.clientY <= rect.top + rect.height &&
        rect.left <= event.clientX &&
        event.clientX <= rect.left + rect.width
      );
      if (!inside) dialog.close();
    });
  }
}

function openDialog(dialog) {
  if (!dialog) return;
  if (typeof dialog.showModal === "function") {
    if (!dialog.open) dialog.showModal();
  } else {
    dialog.setAttribute("open", "");
  }
}

function closeDialog(dialog) {
  if (!dialog) return;
  if (typeof dialog.close === "function") {
    if (dialog.open) dialog.close();
  } else {
    dialog.removeAttribute("open");
  }
}

/* =====================================================================
 * 外观主题系统 (Modern Web Guidance: color-scheme meta + light-dark())
 * =================================================================== */
const darkMedia = window.matchMedia ? window.matchMedia("(prefers-color-scheme: dark)") : null;
const THEME_META = document.querySelector('meta[name="color-scheme"]');

function getSystemScheme() {
  return darkMedia && darkMedia.matches ? "dark" : "light";
}

function getStoredTheme() {
  try {
    const v = localStorage.getItem("color-scheme");
    return v === "light" || v === "dark" ? v : "system";
  } catch (_) {
    return "system";
  }
}

function getRenderedScheme() {
  const stored = getStoredTheme();
  return stored === "system" ? getSystemScheme() : stored;
}

function syncThemeControls() {
  const mode = getStoredTheme();
  const sys = getSystemScheme();
  const sysLabel = $("#theme-opt-system-text");
  if (sysLabel) {
    sysLabel.textContent = `跟随系统（当前${sys === "dark" ? "深色" : "浅色"}）`;
  }
  $$('input[name="theme-mode"]').forEach(radio => {
    radio.checked = radio.value === mode;
  });
  const toggleLabel = $("#theme-toggle-label");
  if (toggleLabel) {
    const rendered = getRenderedScheme();
    toggleLabel.textContent = rendered === "dark" ? "切换至浅色主题" : "切换至深色主题";
  }
}

function applyTheme(mode, { persistServer = false } = {}) {
  const normalized = (mode === "light" || mode === "dark") ? mode : "system";
  try {
    if (normalized === "system") {
      localStorage.removeItem("color-scheme");
    } else {
      localStorage.setItem("color-scheme", normalized);
    }
  } catch (_) { /* 隐私模式不可写 localStorage 时仍更新 DOM */ }
  if (THEME_META) {
    THEME_META.content = normalized === "system" ? "light dark" : normalized;
  }
  syncThemeControls();
  if (persistServer) {
    fetch("/api/config", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ theme: normalized }),
    }).catch(() => {});
  }
}

if (darkMedia && typeof darkMedia.addEventListener === "function") {
  darkMedia.addEventListener("change", () => {
    // 遵循规范: 系统变化时只刷新显示文本, 绝不擅自清除用户已固定的覆盖值
    syncThemeControls();
  });
}

window.addEventListener("storage", e => {
  if (e.key === "color-scheme") {
    applyTheme(getStoredTheme(), { persistServer: false });
  }
});

$("#theme-toggle").addEventListener("click", () => {
  const target = getRenderedScheme() === "dark" ? "light" : "dark";
  const sys = getSystemScheme();
  // 目标与系统一致时回归 system(不隐式锁死), 否则显式存储目标
  const next = target === sys ? "system" : target;
  applyTheme(next, { persistServer: true });
  toast(next === "system" ? "已切回跟随系统主题" : `已切换至${next === "dark" ? "深色" : "浅色"}主题`, "info", 2000);
});

$$('input[name="theme-mode"]').forEach(radio => {
  radio.addEventListener("change", () => {
    if (!radio.checked) return;
    applyTheme(radio.value, { persistServer: true });
  });
});

/* =====================================================================
 * 侧边栏切换 + 文档标题同步 + 快捷键
 * =================================================================== */
const PAGE_META = {
  radar:    { title: "资讯雷达",     focus: "#radar-q" },
  chat:     { title: "AI 问答",      focus: "#chat-input" },
  models:   { title: "模型情报",     focus: "#verify-text" },
  pipeline: { title: "返图合版",     focus: "#pipe-input-dir" },
  settings: { title: "设置",         focus: "#p-name" },
};
const PAGE_ORDER = ["radar", "chat", "models", "pipeline", "settings"];

function switchPage(page) {
  if (!PAGE_META[page]) return;
  $$(".nav-btn").forEach(b => {
    const active = b.dataset.page === page;
    b.classList.toggle("active", active);
    if (active) b.setAttribute("aria-current", "page");
    else b.removeAttribute("aria-current");
  });
  $$(".page").forEach(p => p.classList.toggle("active", p.id === "page-" + page));
  const meta = PAGE_META[page];
  $("#page-heading").textContent = meta.title;
  document.title = `${meta.title} · LioDesktop`;

  if (page === "radar" && !window._radarLoaded) loadNewModels();
  if (page === "models" && !window._modelsLoaded) {
    window._modelsLoaded = true;
    loadModels();
    loadVerifyHistory();
  }
}

$$(".nav-btn").forEach(btn => {
  btn.addEventListener("click", () => switchPage(btn.dataset.page));
});

const SHORTCUTS_MODAL = $("#shortcuts-modal");
const MANIFEST_MODAL = $("#pipe-manifest-modal");
wireLightDismissDialog(SHORTCUTS_MODAL);
wireLightDismissDialog(MANIFEST_MODAL);

$("#shortcuts-btn").addEventListener("click", () => openDialog(SHORTCUTS_MODAL));
$("#shortcuts-modal-close").addEventListener("click", () => closeDialog(SHORTCUTS_MODAL));

document.addEventListener("keydown", e => {
  const mod = e.metaKey || e.ctrlKey;
  if (mod && /^[1-5]$/.test(e.key)) {
    e.preventDefault();
    switchPage(PAGE_ORDER[Number(e.key) - 1]);
    return;
  }
  if (mod && e.key.toLowerCase() === "k") {
    e.preventDefault();
    const activeBtn = $(".nav-btn.active");
    const page = activeBtn ? activeBtn.dataset.page : "radar";
    const target = $(PAGE_META[page].focus);
    if (target) { target.focus(); if (target.select) target.select(); }
    return;
  }
  const tag = (e.target && e.target.tagName || "").toUpperCase();
  if (!mod && e.key === "?" && tag !== "INPUT" && tag !== "TEXTAREA" && tag !== "SELECT") {
    e.preventDefault();
    openDialog(SHORTCUTS_MODAL);
  }
});

// 代码块复制事件委托(聊天区与核验报告共用)
document.addEventListener("click", async e => {
  const btn = e.target.closest(".md-code-copy");
  if (!btn) return;
  const codeEl = btn.closest(".md-code-wrap")?.querySelector("pre code");
  if (!codeEl) return;
  const ok = await copyText(codeEl.textContent || "");
  if (ok) {
    btn.textContent = "已复制 ✓";
    setTimeout(() => { btn.textContent = "复制代码"; }, 1800);
  } else {
    toast("复制失败，请手动选中代码", "warn");
  }
});

/* =====================================================================
 * 状态灯 + Tooltip + 顶栏徽标
 * =================================================================== */
const STATUS_TEXT = {
  online: "在线 · 服务可达",
  offline: "离线 · 服务不可达(可能是网络或未配置)",
  starting: "启动中 · 正在建立连接",
  error: "异常 · 探测时抛出错误",
  unknown: "未知 · 尚未探测",
};
const STATUS_TIP = {
  github: "GitHub 雷达数据源(api.github.com)\n用于搜索近 7-30 天新项目与官方仓库",
  models: "HuggingFace 模型库(huggingface.co)\n用于新模型追踪与核验证据采集",
  llm: "大模型服务\n在线 = 已配置可用的 API Key 或本地 Ollama",
  core: "内置内核(Flask + waitress, 仅监听 127.0.0.1)\n离线时请重启应用",
};

async function refreshStatus() {
  try {
    const r = await fetch("/status");
    const d = await r.json();
    for (const [name, st] of Object.entries(d)) {
      if (name === "network" || name === "demo") continue;
      const dot = $("#dot-" + name);
      const status = typeof st === "string" ? st : ((st && st.status) || "unknown");
      if (dot) dot.className = "dot " + status;
      const row = document.querySelector(`.status-row[data-svc="${name}"]`);
      if (row) {
        const err = st && st.error ? `\n最近错误: ${st.error}` : "";
        const demoNote = d.demo && (name === "github" || name === "models") ? "（演示模式内置库）" : "";
        row.dataset.tip = `${STATUS_TIP[name] || name}\n当前状态: ${STATUS_TEXT[status] || status}${demoNote}${err}`;
      }
    }
    const net = d.network || {};
    $("#dot-core").className = "dot online";
    const coreRow = document.querySelector('.status-row[data-svc="core"]');
    if (coreRow) coreRow.dataset.tip = STATUS_TIP.core + "\n当前状态: 在线 · 内核已就绪";
    $("#net-mode").textContent = d.demo
      ? "网络: 演示模式(离线可用)"
      : (net.mode === "proxy" ? `网络: 代理 ${net.proxy}` : "网络: 直连(未使用代理)");
  } catch (_) {
    $("#dot-core").className = "dot error";
  }
}

async function loadConfig() {
  try {
    const r = await fetch("/api/config");
    const d = await r.json();
    if (d.version) $("#app-version").textContent = "v" + d.version;
    if (typeof d.proxy === "string") {
      const el = $("#proxy-input");
      if (el && !el.value) el.value = d.proxy;
    }
    if (d.github_token_configured) {
      const ghEl = $("#gh-token-input");
      if (ghEl) ghEl.placeholder = "已配置 GitHub Token（留空保持现状）";
    }
    if (d.theme && getStoredTheme() === "system" && (d.theme === "dark" || d.theme === "light")) {
      applyTheme(d.theme, { persistServer: false });
    }
    setDemoUI(!!d.demo_mode);
  } catch (_) { /* 忽略 */ }
}

async function loadProviderBadge() {
  try {
    const r = await fetch("/api/providers");
    const d = await r.json();
    const badge = $("#provider-badge");
    if (!d.ok || !d.active) {
      badge.textContent = "未配置供应商";
      badge.className = "provider-badge none";
      return;
    }
    const cur = (d.providers || []).find(p => p.name === d.active) || {};
    const ok = cur.has_key || (cur.base_url || "").includes("127.0.0.1") || (cur.base_url || "").includes("localhost");
    badge.textContent = `${cur.label || d.active}${ok ? " · 已就绪" : " · 缺 Key"}`;
    badge.className = "provider-badge" + (ok ? "" : " none");
    badge.title = `${cur.base_url || ""}\n模型: ${cur.model || "-"}\n${ok ? "可用于真实问答与核验" : "尚未配置 API Key"}`;
  } catch (_) { /* 忽略 */ }
}

/* =====================================================================
 * 演示模式
 * =================================================================== */
let DEMO_ACTIVE = false;
function setDemoUI(active) {
  DEMO_ACTIVE = active;
  const banner = $("#demo-banner");
  if (banner) banner.hidden = !active;
  const btn = $("#demo-toggle");
  if (btn) {
    btn.textContent = active ? "🎭 演示模式已开启" : "🎭 加载演示数据";
    btn.classList.toggle("active", active);
  }
  const hint = $("#demo-hint");
  if (hint) {
    hint.className = "key-hint";
    hint.textContent = active ? "演示模式已开启 ✓" : "";
  }
}

async function demoLoad(showToast = true) {
  const btn = $("#demo-toggle");
  if (btn) btn.disabled = true;
  try {
    const r = await fetch("/api/demo/load", { method: "POST" });
    const d = await r.json();
    if (!d.ok) { toast(d.message || "演示数据加载失败", "error"); return; }
    setDemoUI(true);
    const s = d.stats || {};
    if (showToast) toast(`演示数据已就绪：${s.radar} 条资讯 · ${s.verify} 份核验报告 · ${s.chat} 轮问答`, "success", 4200);
    window._radarLoaded = true;
    window._modelsLoaded = true;
    loadNewModels();
    loadModels();
    loadVerifyHistory();
    loadChatHistory();
    loadConfig();
  } catch (e) {
    toast("演示数据加载失败: " + e.message, "error");
  } finally {
    if (btn) btn.disabled = false;
  }
}

async function demoClear(showToast = true) {
  try {
    const r = await fetch("/api/demo/clear", { method: "POST" });
    const d = await r.json();
    if (!d.ok) { toast(d.message || "退出演示失败", "error"); return; }
    setDemoUI(false);
    if (showToast) toast(d.message || "已退出演示模式", "success");
    window._radarLoaded = false;
    $("#radar-list").innerHTML = "";
    loadNewModels();
    loadModels();
    loadVerifyHistory();
    loadChatHistory();
    loadConfig();
  } catch (e) {
    toast("退出演示失败: " + e.message, "error");
  }
}

/* =====================================================================
 * 跨页联动: 一键核验 / 一键问 AI
 * =================================================================== */
function jumpToVerify(text) {
  switchPage("models");
  $("#verify-text").value = text;
  doVerify();
}

function jumpToAskAI(question) {
  switchPage("chat");
  $("#chat-input").value = question;
  sendChat();
}

/* =====================================================================
 * 资讯雷达
 * =================================================================== */
let LAST_RADAR_ITEMS = [];

function renderRepos(items) {
  LAST_RADAR_ITEMS = items || [];
  const box = $("#radar-list");
  const countEl = $("#radar-count");
  if (countEl) {
    countEl.textContent = items.length ? `共 ${items.length} 个项目` : "";
  }
  if (!items.length) {
    box.innerHTML = emptyState(
      "🛰",
      "这里还没有情报",
      "试试用关键词搜索，或者点下面任意一个热词看看最近的开源动态。",
      ["qwen", "deepseek", "agent", "llm", "MoE"]
    );
    bindRadarTags(box);
    return;
  }
  box.innerHTML = items.map((it, idx) => {
    const topics = (it.topics || []).slice(0, 3)
      .map(t => `<span class="topic-pill">${escapeHtml(t)}</span>`).join("");
    const safeLink = safeUrl(it.url) || "#";
    return `
      <article class="card">
        <div class="card-top">
          <h4><a href="${escapeHtml(safeLink)}" target="_blank" rel="noopener noreferrer">${escapeHtml(it.name)}</a></h4>
          <div class="card-actions">
            <button type="button" class="mini radar-verify-btn" data-idx="${idx}" title="用核验台验证此项目">🔬 核验</button>
            <button type="button" class="mini radar-ask-btn" data-idx="${idx}" title="让 AI 解读此项目">💬 问 AI</button>
          </div>
        </div>
        <div class="desc">${escapeHtml(it.desc || "—")}</div>
        <div class="meta">
          <span class="stars">★ ${formatCount(it.stars)}</span>
          ${it.lang ? `<span>${escapeHtml(it.lang)}</span>` : ""}
          <span>创建 ${escapeHtml(it.created || "-")}</span>
          <span>更新 ${escapeHtml(it.pushed || "-")}</span>
          ${topics}
        </div>
      </article>`;
  }).join("");

  box.querySelectorAll(".radar-verify-btn").forEach(btn => {
    btn.addEventListener("click", () => {
      const it = LAST_RADAR_ITEMS[Number(btn.dataset.idx)];
      if (!it) return;
      jumpToVerify(`核验开源项目 ${it.name}：${it.desc || "真实性与核心能力评估"}`);
    });
  });
  box.querySelectorAll(".radar-ask-btn").forEach(btn => {
    btn.addEventListener("click", () => {
      const it = LAST_RADAR_ITEMS[Number(btn.dataset.idx)];
      if (!it) return;
      jumpToAskAI(`请帮我快速解读开源项目 ${it.name}（${it.desc || ""}），它的核心亮点、技术定位和适用场景是什么？`);
    });
  });
}

function bindRadarTags(root) {
  root.querySelectorAll("[data-q]").forEach(b => b.addEventListener("click", () => {
    $("#radar-q").value = b.dataset.q;
    $("#radar-search").click();
  }));
}

async function radarFetch(qs, label) {
  $("#radar-list").innerHTML = skeleton(4);
  try {
    const r = await fetch("/api/radar?" + qs);
    const d = await r.json();
    if (!d.ok) {
      $("#radar-list").innerHTML = emptyState(
        "⚠️",
        "这次没取到数据",
        d.message || "数据源暂时不可达。可以点右上角「🎭 加载演示数据」先看内置精选情报。",
        ["qwen", "deepseek"],
        "data-q"
      );
      bindRadarTags($("#radar-list"));
      return;
    }
    renderRepos(d.items || []);
    if (d.demo) toast("演示模式：当前展示内置精选情报", "info", 2400);
    else if (!(d.items || []).length) toast(`${label} 没有匹配结果`, "info", 2400);
  } catch (_) {
    $("#radar-list").innerHTML = emptyState(
      "📡",
      "网络不可达",
      "当前无法连接外网。演示数据可以在完全离线的环境下展示完整情报能力。",
      ["qwen", "deepseek"],
      "data-q"
    );
    bindRadarTags($("#radar-list"));
  }
}

function currentRadarParams() {
  const days = ($("#radar-days") && $("#radar-days").value) || "7";
  const sort = ($("#radar-sort") && $("#radar-sort").value) || "stars";
  return { days, sort };
}

function loadNewModels() {
  window._radarLoaded = true;
  const { days, sort } = currentRadarParams();
  return radarFetch(`days=${encodeURIComponent(days)}&sort=${encodeURIComponent(sort)}`, `近 ${days} 天新项目`);
}

$("#radar-new").addEventListener("click", () => {
  $("#radar-q").value = "";
  loadNewModels();
});
$("#radar-search").addEventListener("click", () => {
  const q = $("#radar-q").value.trim();
  const { sort } = currentRadarParams();
  if (!q) { loadNewModels(); return; }
  radarFetch(`q=${encodeURIComponent(q)}&sort=${encodeURIComponent(sort)}`, "搜索");
});
$("#radar-days").addEventListener("change", () => {
  if (!$("#radar-q").value.trim()) loadNewModels();
});
$("#radar-sort").addEventListener("change", () => {
  const q = $("#radar-q").value.trim();
  if (q) $("#radar-search").click();
  else loadNewModels();
});
$("#radar-q").addEventListener("keydown", e => {
  if (e.key === "Enter" && !e.isComposing && e.keyCode !== 229) $("#radar-search").click();
});
bindRadarTags(document);

/* =====================================================================
 * 聊天(多轮上下文 + 流式输出 + AbortController 停止 + IME 防误触 + 一键复制)
 * =================================================================== */
let CHAT_TURNS = [];
let CHAT_ABORT = null;
const CHAT_STARTERS = [
  "MoE 和稠密模型到底差在哪？为什么大家都在做 MoE？",
  "帮我判断一下：Qwen2.5-72B 和 DeepSeek-V3 该怎么选？",
  "现场演示时没有网络也没有 API Key，怎么保证不翻车？",
];

function addMsg(who, text, time = "") {
  const m = document.createElement("div");
  m.className = "msg " + who;
  const bodyEl = document.createElement("div");
  bodyEl.className = "msg-content";
  safeSetHtml(bodyEl, mdRender(text));
  m.appendChild(bodyEl);

  const foot = document.createElement("div");
  foot.className = "msg-foot";
  const timeEl = document.createElement("span");
  timeEl.textContent = time;
  foot.appendChild(timeEl);

  if (who === "bot") {
    const copyBtn = document.createElement("button");
    copyBtn.type = "button";
    copyBtn.className = "msg-copy-btn";
    copyBtn.textContent = "📋 复制";
    copyBtn.addEventListener("click", async () => {
      const raw = m.dataset.raw || bodyEl.textContent || "";
      const ok = await copyText(raw);
      if (ok) {
        copyBtn.textContent = "已复制 ✓";
        setTimeout(() => { copyBtn.textContent = "📋 复制"; }, 1800);
      }
    });
    foot.appendChild(copyBtn);
  }

  m.dataset.raw = text;
  m.appendChild(foot);
  $("#chat-box").appendChild(m);
  scrollChat();
  return m;
}

function renderChatEmpty() {
  const box = $("#chat-box");
  box.innerHTML = emptyState(
    "💬",
    "开始一段新对话",
    "支持 SSE 逐块流式输出、GFM 对比表格与代码块复制；可随时切换供应商或在演示模式下离线体验。",
    CHAT_STARTERS,
    "data-starter"
  );
  box.querySelectorAll("[data-starter]").forEach(btn => {
    btn.addEventListener("click", () => {
      $("#chat-input").value = btn.dataset.starter;
      sendChat();
    });
  });
}

async function loadChatHistory() {
  try {
    const r = await fetch("/api/history?kind=chat&limit=20");
    const d = await r.json();
    CHAT_TURNS = [];
    if (!d.ok || !d.items.length) {
      renderChatEmpty();
      return;
    }
    const items = d.items.slice().reverse();
    $("#chat-box").innerHTML = '<div class="chat-divider">— 历史记录 —</div>';
    items.forEach(it => {
      addMsg("user", it.query, it.time);
      addMsg("bot", it.result, "");
      CHAT_TURNS.push({ role: "user", content: it.query });
      CHAT_TURNS.push({ role: "assistant", content: it.result });
    });
    CHAT_TURNS = CHAT_TURNS.slice(-20);
  } catch (_) { /* 历史读不到不影响当前会话 */ }
}

function setStreamingUI(streaming) {
  const sendBtn = $("#chat-send");
  const stopBtn = $("#chat-stop");
  if (sendBtn) sendBtn.disabled = streaming;
  if (stopBtn) stopBtn.hidden = !streaming;
}

function autoResizeChatInput() {
  const ta = $("#chat-input");
  if (!ta) return;
  ta.style.height = "auto";
  ta.style.height = Math.min(ta.scrollHeight, 140) + "px";
}

async function sendChat() {
  const ta = $("#chat-input");
  const q = ta.value.trim();
  if (!q || CHAT_ABORT) return;
  if ($("#chat-box").querySelector(".empty-state")) $("#chat-box").innerHTML = "";

  const useContext = $("#chat-context-toggle") ? $("#chat-context-toggle").checked : true;
  const historyPayload = useContext ? CHAT_TURNS.slice(-12) : [];

  addMsg("user", q);
  const wait = addMsg("bot", "");
  const bodyEl = wait.querySelector(".msg-content");
  ta.value = "";
  autoResizeChatInput();

  const cursor = document.createElement("span");
  cursor.className = "stream-cursor";
  bodyEl.appendChild(cursor);

  let full = "";
  const render = () => {
    safeSetHtml(bodyEl, mdRender(full));
    bodyEl.appendChild(cursor);
    wait.dataset.raw = full;
    scrollChat();
  };
  const renderFinal = () => {
    cursor.remove();
    safeSetHtml(bodyEl, mdRender(full));
    wait.dataset.raw = full;
    scrollChat();
  };

  CHAT_ABORT = new AbortController();
  setStreamingUI(true);

  try {
    const r = await fetch("/api/chat/stream", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ q, history: historyPayload }),
      signal: CHAT_ABORT.signal,
    });
    if (!r.ok || !r.body) throw new Error("http " + r.status);
    const reader = r.body.getReader();
    const decoder = new TextDecoder();
    let buf = "";
    let isDemo = false;

    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      buf += decoder.decode(value, { stream: true });
      let idx;
      while ((idx = buf.indexOf("\n\n")) >= 0) {
        const rawEvent = buf.slice(0, idx);
        buf = buf.slice(idx + 2);
        const lines = rawEvent.split("\n");
        const eventName = (lines.find(l => l.startsWith("event: ")) || "").slice(7).trim();
        const data = (lines.find(l => l.startsWith("data: ")) || "").slice(6).trim();
        if (!data) continue;
        if (eventName === "error") {
          const err = JSON.parse(data);
          cursor.remove();
          bodyEl.textContent = "⚠ " + (err.message || err.code || "请求失败");
          wait.className = "msg bot err";
          toast(err.message || "问答失败", "error");
          return;
        }
        if (data === "[DONE]") {
          renderFinal();
          CHAT_TURNS.push({ role: "user", content: q }, { role: "assistant", content: full });
          CHAT_TURNS = CHAT_TURNS.slice(-20);
          if (isDemo) toast("演示模式：该回答来自内置问答库", "info", 2400);
          return;
        }
        const d = JSON.parse(data);
        if (d.demo) isDemo = true;
        if (d.delta) { full += d.delta; render(); }
      }
    }
    cursor.remove();
    if (!full) {
      bodyEl.textContent = "⚠ 空回复";
      wait.className = "msg bot err";
    } else {
      renderFinal();
      CHAT_TURNS.push({ role: "user", content: q }, { role: "assistant", content: full });
      CHAT_TURNS = CHAT_TURNS.slice(-20);
    }
  } catch (e) {
    cursor.remove();
    if (e.name === "AbortError") {
      full = full ? `${full}\n\n_(已停止生成)_` : "_(已取消生成)_";
      renderFinal();
      toast("已停止生成", "info", 1800);
    } else {
      bodyEl.innerHTML = full ? mdRender(full) + "<p>⚠ 连接中断</p>" : "<p>⚠ 网络错误</p>";
      wait.className = "msg bot err";
    }
  } finally {
    CHAT_ABORT = null;
    setStreamingUI(false);
  }
}

function scrollChat() {
  const box = $("#chat-box");
  if (box) box.scrollTop = box.scrollHeight;
}

$("#chat-send").addEventListener("click", sendChat);
$("#chat-stop").addEventListener("click", () => {
  if (CHAT_ABORT) {
    try { CHAT_ABORT.abort(); } catch (_) {}
  }
});
$("#chat-input").addEventListener("input", autoResizeChatInput);
$("#chat-input").addEventListener("keydown", e => {
  // 防中文输入法选词按 Enter 误发送
  if (e.key === "Enter" && !e.shiftKey && !e.isComposing && e.keyCode !== 229) {
    e.preventDefault();
    sendChat();
  }
});
$("#chat-new-btn").addEventListener("click", () => {
  CHAT_TURNS = [];
  if (!$("#chat-box").querySelector(".empty-state")) {
    const div = document.createElement("div");
    div.className = "chat-divider";
    div.textContent = "— 已开启新对话（上下文已重置） —";
    $("#chat-box").appendChild(div);
    scrollChat();
  }
  toast("已开启新对话，下一轮不再携带旧上下文", "info", 2200);
});
$("#chat-clear-btn").addEventListener("click", async () => {
  try {
    const r = await fetch("/api/history/clear", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ kind: "chat" }),
    });
    const d = await r.json();
    if (d.ok) {
      CHAT_TURNS = [];
      renderChatEmpty();
      toast(`已清空 ${d.removed || 0} 条聊天历史`, "success", 2400);
    }
  } catch (e) {
    toast("清空历史失败: " + e.message, "error");
  }
});

/* =====================================================================
 * 核验台: 结构化报告 + 可恢复历史 + HuggingFace 模型追踪
 * =================================================================== */
let LAST_VERIFY = null;
let LAST_MODELS_ITEMS = [];
let VERIFY_HIST_CACHE = [];

function renderReport(d) {
  const box = $("#verify-result");
  if (!d || !d.ok) {
    box.innerHTML = emptyState("⚠️", "核验没能完成", (d && d.message) || "服务暂时不可用，请稍后重试。");
    return;
  }
  LAST_VERIFY = d;
  const rating = d.rating || { level: "insufficient", badge: "🔍 证据不足", confidence: 30 };
  const models = (d.models || []).join(" / ") || "未识别";
  const points = (d.key_points || []).map(p => `<li>${escapeHtml(p)}</li>`).join("");
  const angles = (d.inquiry_angles || []).map(a => `<li>${escapeHtml(a)}</li>`).join("");
  const sources = (d.sources || []).map(s => {
    const href = safeUrl(s.url) || "#";
    return `
      <a class="vr-source${String(s.kind || "").includes("miss") ? " miss" : ""}"
         href="${escapeHtml(href)}" target="_blank" rel="noopener noreferrer">
        <div class="vs-label">${escapeHtml(s.label)}</div>
        <div class="vs-detail">${escapeHtml(s.detail)}</div>
      </a>`;
  }).join("");
  const evidence = (d.evidence || []).length
    ? `<div class="vr-section">
         <div class="vr-section-title">原始证据记录</div>
         <div class="vr-evidence">${escapeHtml((d.evidence || []).join("\n")).replace(/\n/g, "<br>")}</div>
       </div>` : "";

  box.innerHTML = `
    <article class="verify-report">
      <div class="vr-head">
        <div class="vr-badge ${escapeHtml(rating.level)}">${escapeHtml(rating.badge)}</div>
        <div class="vr-conf">
          <span>置信度 ${Number(rating.confidence) || 0}%</span>
          <span class="vr-bar"><i style="width:${Math.max(0, Math.min(100, Number(rating.confidence) || 0))}%"></i></span>
          <span class="vr-models">识别模型: ${escapeHtml(models)}</span>
          ${d.demo ? '<span class="vr-demo-flag">演示数据</span>' : ""}
        </div>
        <div class="vr-actions">
          <button type="button" id="vr-copy-md">📋 复制 Markdown 报告</button>
          <button type="button" id="vr-copy-news" class="primary">📢 导出快讯播报稿</button>
        </div>
      </div>
      <div class="vr-body">
        <div class="vr-section">
          <div class="vr-section-title">一句话结论</div>
          <div class="vr-headline">${escapeHtml(d.headline || rating.summary || "")}</div>
        </div>
        ${points ? `<div class="vr-section">
          <div class="vr-section-title">核心事实 (Key Points)</div>
          <ul class="vr-points">${points}</ul>
        </div>` : ""}
        ${sources ? `<div class="vr-section">
          <div class="vr-section-title">证据链溯源 (点击跳转官方来源)</div>
          <div class="vr-sources">${sources}</div>
        </div>` : ""}
        ${angles ? `<div class="vr-section">
          <div class="vr-section-title">质询建议 (Inquiry Angles)</div>
          <ul class="vr-angles">${angles}</ul>
        </div>` : ""}
        ${d.report ? `<div class="vr-section">
          <div class="vr-section-title">详细分析</div>
          <div class="vr-report" id="vr-report-md"></div>
        </div>` : ""}
        ${evidence}
      </div>
    </article>`;

  if (d.report) {
    safeSetHtml($("#vr-report-md"), mdRender(d.report));
  }
  $("#vr-copy-md").addEventListener("click", () => exportReport("markdown", "已复制 Markdown 核验报告 📋"));
  $("#vr-copy-news").addEventListener("click", () => exportReport("broadcast", "已复制 50 秒快讯播报稿 📢"));
}

async function exportReport(format, okMsg) {
  if (!LAST_VERIFY) return;
  try {
    const r = await fetch("/api/verify/export", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ result: LAST_VERIFY, format }),
    });
    const d = await r.json();
    if (!d.ok) { toast(d.message || "导出失败", "error"); return; }
    const ok = await copyText(d.content);
    toast(ok ? okMsg : "复制失败，请手动选中文本复制", ok ? "success" : "warn");
  } catch (e) {
    toast("导出失败: " + e.message, "error");
  }
}

async function doVerify() {
  const t = $("#verify-text").value.trim();
  if (!t) { toast("请先贴上要核验的传闻内容", "warn", 2200); return; }
  $("#verify-result").innerHTML = skeleton(3);
  const btn = $("#verify-btn");
  btn.disabled = true;
  btn.textContent = "核验中…";
  try {
    const r = await fetch("/api/verify", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text: t }),
    });
    renderReport(await r.json());
  } catch (_) {
    $("#verify-result").innerHTML = emptyState("📡", "网络不可达", "核验需要联网采集证据，请检查网络或开启演示模式。");
  } finally {
    btn.disabled = false;
    btn.textContent = "开始核验";
    loadVerifyHistory();
  }
}

$("#verify-btn").addEventListener("click", doVerify);
$("#verify-text").addEventListener("keydown", e => {
  if (e.key === "Enter" && !e.isComposing && e.keyCode !== 229) doVerify();
});
$$("[data-verify]").forEach(b => b.addEventListener("click", () => {
  $("#verify-text").value = b.dataset.verify;
  doVerify();
}));

async function loadModels() {
  $("#models-list").innerHTML = skeleton(3);
  const q = ($("#models-q") && $("#models-q").value.trim()) || "";
  try {
    const url = q ? `/api/models?q=${encodeURIComponent(q)}` : "/api/models";
    const r = await fetch(url);
    const d = await r.json();
    if (!d.ok) {
      $("#models-list").innerHTML = emptyState("⚠️", "模型列表取不到", d.message || "数据源暂时不可达。");
      return;
    }
    const items = d.items || [];
    LAST_MODELS_ITEMS = items;
    $("#models-list").innerHTML = items.length ? items.map((it, idx) => {
      const href = safeUrl(it.url) || "#";
      return `
        <article class="card">
          <div class="card-top">
            <h4><a href="${escapeHtml(href)}" target="_blank" rel="noopener noreferrer">${escapeHtml(it.id)}</a></h4>
            <div class="card-actions">
              <button type="button" class="mini model-verify-btn" data-idx="${idx}">🔬 核验</button>
              <button type="button" class="mini model-ask-btn" data-idx="${idx}">💬 问 AI</button>
            </div>
          </div>
          <div class="meta">
            <span class="stars">♥ ${formatCount(it.likes)}</span>
            <span>↓ ${formatCount(it.downloads)}</span>
            ${it.size ? `<span>${escapeHtml(it.size)}</span>` : ""}
            ${it.pipeline ? `<span class="topic-pill">${escapeHtml(it.pipeline)}</span>` : ""}
            <span>更新 ${escapeHtml(it.modified || "-")}</span>
          </div>
        </article>`;
    }).join("") : emptyState("🔬", "没有匹配的模型", "换个关键词或清空筛选，或者先加载演示数据。");

    $$(".model-verify-btn").forEach(btn => {
      btn.addEventListener("click", () => {
        const it = LAST_MODELS_ITEMS[Number(btn.dataset.idx)];
        if (!it) return;
        jumpToVerify(`核验模型 ${it.id}（参数规模 ${it.size || "未知"}）的发布状态与部署门槛`);
      });
    });
    $$(".model-ask-btn").forEach(btn => {
      btn.addEventListener("click", () => {
        const it = LAST_MODELS_ITEMS[Number(btn.dataset.idx)];
        if (!it) return;
        jumpToAskAI(`请介绍 HuggingFace 模型 ${it.id} 的架构特点、显存门槛和典型适用场景。`);
      });
    });
  } catch (_) {
    $("#models-list").innerHTML = emptyState("📡", "网络不可达", "无法连接 HuggingFace，可开启演示模式离线展示。");
  }
}

let _modelsTimer = null;
$("#models-refresh").addEventListener("click", loadModels);
$("#models-q").addEventListener("input", () => {
  clearTimeout(_modelsTimer);
  _modelsTimer = setTimeout(loadModels, 260);
});

async function loadVerifyHistory() {
  const q = ($("#verify-hist-q") && $("#verify-hist-q").value.trim()) || "";
  try {
    const url = `/api/history?kind=verify&limit=12${q ? `&q=${encodeURIComponent(q)}` : ""}`;
    const r = await fetch(url);
    const d = await r.json();
    if (!d.ok || !d.items.length) {
      VERIFY_HIST_CACHE = [];
      $("#verify-history").innerHTML = emptyState(
        "🗂",
        q ? "没有匹配的历史核验记录" : "还没有核验记录",
        q ? "试试换个关键词。" : "贴一条传闻到上面的输入框，30 秒内就能拿到带证据链的核验报告。"
      );
      return;
    }
    VERIFY_HIST_CACHE = d.items.map(it => {
      let parsed = null;
      try { parsed = JSON.parse(it.result); } catch (_) { parsed = null; }
      return { ...it, parsed };
    });

    $("#verify-history").innerHTML = VERIFY_HIST_CACHE.map((it, i) => {
      const p = it.parsed;
      const rating = (p && p.rating) || { level: "insufficient", badge: "🔍 记录", confidence: 0 };
      const headline = (p && p.headline) || String(it.result || "").slice(0, 120);
      return `
        <article class="card hist" data-i="${i}">
          <div class="hist-head">
            <h4>${escapeHtml((it.query || "").slice(0, 72))}</h4>
            <div class="card-actions">
              <span class="hist-badge vr-badge ${escapeHtml(rating.level)}">${escapeHtml(rating.badge)}</span>
              ${it.id ? `<button type="button" class="mini danger-ghost hist-del-btn" data-id="${it.id}" title="删除此条记录">删除</button>` : ""}
            </div>
          </div>
          <div class="hist-headline">${escapeHtml(headline)}</div>
          <div class="meta">
            <span>${escapeHtml(it.time || "")}</span>
            ${rating.confidence ? `<span>置信度 ${rating.confidence}%</span>` : ""}
            ${it.tag === "demo" ? '<span class="vr-demo-flag">演示数据</span>' : ""}
            <span>点击恢复完整报告 ↗</span>
          </div>
        </article>`;
    }).join("");

    $$("#verify-history .hist").forEach(el => {
      el.addEventListener("click", e => {
        if (e.target.closest(".hist-del-btn")) return;
        const item = VERIFY_HIST_CACHE[Number(el.dataset.i)];
        if (!item) return;
        $("#verify-text").value = item.query || "";
        if (item.parsed && typeof item.parsed === "object") {
          renderReport({ ok: true, text: item.query, ...item.parsed });
          $("#verify-result").scrollIntoView({ behavior: "smooth", block: "nearest" });
          toast("已恢复历史核验报告", "info", 1800);
        }
      });
    });

    $$("#verify-history .hist-del-btn").forEach(btn => {
      btn.addEventListener("click", async e => {
        e.stopPropagation();
        const id = btn.dataset.id;
        try {
          const r2 = await fetch(`/api/history/${encodeURIComponent(id)}`, { method: "DELETE" });
          const d2 = await r2.json();
          if (d2.ok) {
            toast("已删除历史记录", "success", 2000);
            loadVerifyHistory();
          }
        } catch (err) {
          toast("删除失败: " + err.message, "error");
        }
      });
    });
  } catch (_) { /* 历史读不到不影响主流程 */ }
}

let _histTimer = null;
$("#verify-hist-q").addEventListener("input", () => {
  clearTimeout(_histTimer);
  _histTimer = setTimeout(loadVerifyHistory, 240);
});

/* =====================================================================
 * 设置: 供应商 / 代理 / GitHub Token / 诊断 / 演示
 * =================================================================== */
const PRESETS = {
  deepseek:   { base: "https://api.deepseek.com",                                   model: "deepseek-chat" },
  qwen:       { base: "https://dashscope.aliyuncs.com/compatible-mode/v1",          model: "qwen-plus" },
  openai:     { base: "https://api.openai.com/v1",                                  model: "gpt-4o-mini" },
  kimi:       { base: "https://api.moonshot.cn/v1",                                 model: "moonshot-v1-8k" },
  glm:        { base: "https://open.bigmodel.cn/api/paas/v4",                       model: "glm-4-flash" },
  ollama:     { base: "http://127.0.0.1:11434/v1",                                  model: "qwen2.5:7b" },
  openrouter: { base: "https://openrouter.ai/api/v1",                               model: "openai/gpt-4o-mini" },
};

let PROVIDERS_CACHE = [];

$("#preset-apply").addEventListener("click", () => {
  const key = $("#preset-select").value;
  const p = PRESETS[key];
  if (!p) return;
  $("#p-name").value = key;
  $("#p-base").value = p.base;
  $("#p-model").value = p.model;
  $("#p-key").value = "";
  $("#p-key").placeholder = key === "ollama" ? "本地 Ollama 无需 Key" : "sk-...";
  toast(`已填入 ${key} 预设，补上 API Key 后保存即可`, "info", 2400);
});

async function loadProviders() {
  try {
    const r = await fetch("/api/providers");
    const d = await r.json();
    if (!d.ok) return;
    PROVIDERS_CACHE = d.providers || [];
    $("#provider-list").innerHTML = PROVIDERS_CACHE.map((pv, idx) => `
      <div class="card provider-item">
        <div>
          <div class="pname">
            ${escapeHtml(pv.label || pv.name)}
            <span class="pipe-rel">${escapeHtml(pv.name)}</span>
            ${pv.name === d.active ? '<span class="active-badge">当前</span>' : ""}
          </div>
          <div class="pmeta">
            ${escapeHtml(pv.base_url)} · ${escapeHtml(pv.model)} ·
            ${pv.has_key ? `已配 Key (${escapeHtml(pv.key_masked || "****")})` : "无 Key"}
          </div>
        </div>
        <div class="provider-actions">
          <button type="button" class="mini" data-edit-idx="${idx}">编辑</button>
          ${pv.name !== d.active ? `<button type="button" class="mini primary" data-act="${escapeHtml(pv.name)}">设为当前</button>` : ""}
          <button type="button" class="mini danger-ghost" data-del="${escapeHtml(pv.name)}">删除</button>
        </div>
      </div>`).join("") || emptyState(
      "🤖",
      "还没配置任何供应商",
      "在上面的表单里选一个预设，填入 API Key 就能用了。完全离线也可以选 Ollama 本地模型。"
    );

    $$("[data-edit-idx]").forEach(b => b.addEventListener("click", () => {
      const pv = PROVIDERS_CACHE[Number(b.dataset.editIdx)];
      if (!pv) return;
      $("#p-name").value = pv.name;
      $("#p-base").value = pv.base_url || "";
      $("#p-model").value = pv.model || "";
      $("#p-key").value = "";
      $("#p-key").placeholder = pv.has_key
        ? `已保存 (${pv.key_masked || "****"})，留空则沿用原 Key`
        : "sk-...";
      $("#p-name").focus();
      toast(`已载入 ${pv.name}，修改后保存即可（Key 留空不会清空原密钥）`, "info", 2800);
    }));

    $$("[data-act]").forEach(b => b.addEventListener("click", async () => {
      await fetch("/api/providers", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ set_active: b.dataset.act }),
      });
      toast(`已切换到 ${b.dataset.act}`, "success", 2200);
      loadProviders();
      loadProviderBadge();
      refreshStatus();
    }));

    $$("[data-del]").forEach(b => b.addEventListener("click", async () => {
      const name = b.dataset.del;
      const r2 = await fetch(`/api/providers/${encodeURIComponent(name)}`, { method: "DELETE" });
      const d2 = await r2.json();
      if (d2.ok) {
        toast(`已删除供应商 ${name}`, "success", 2200);
        loadProviders();
        loadProviderBadge();
        refreshStatus();
      } else {
        toast(d2.message || "删除失败", "error");
      }
    }));
  } catch (_) { /* 忽略 */ }
}

$("#p-test").addEventListener("click", async () => {
  const hint = $("#p-hint");
  hint.className = "key-hint";
  hint.textContent = "测试中…";
  try {
    const r = await fetch("/api/providers/test", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        name: $("#p-name").value.trim(),
        base_url: $("#p-base").value.trim(),
        api_key: $("#p-key").value.trim(),
        model: $("#p-model").value.trim(),
      }),
    });
    const d = await r.json();
    hint.className = "key-hint" + (d.ok ? "" : " err");
    hint.textContent = d.ok ? "✓ 连接成功" : "✗ " + (d.error || d.message || "失败");
    toast(d.ok ? "连接成功 ✓" : "连接失败: " + (d.error || d.message || ""), d.ok ? "success" : "error");
  } catch (_) {
    hint.className = "key-hint err";
    hint.textContent = "✗ 网络错误";
  }
});

$("#p-save").addEventListener("click", async () => {
  const hint = $("#p-hint");
  const name = $("#p-name").value.trim();
  if (!name) { hint.className = "key-hint err"; hint.textContent = "✗ 请填写供应商名称"; return; }
  try {
    const r = await fetch("/api/providers", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        name,
        base_url: $("#p-base").value.trim(),
        api_key: $("#p-key").value.trim(),
        model: $("#p-model").value.trim(),
        make_active: true,
      }),
    });
    const d = await r.json();
    hint.className = "key-hint" + (d.ok ? "" : " err");
    hint.textContent = d.ok ? "已保存并设为当前 ✓" : "✗ " + (d.message || d.error || "失败");
    toast(d.ok ? "已保存并设为当前 ✓" : "保存失败: " + (d.message || d.error || ""), d.ok ? "success" : "error");
    if (d.ok) {
      $("#p-key").value = "";
      loadProviders();
      loadProviderBadge();
      refreshStatus();
    }
  } catch (_) {
    hint.className = "key-hint err";
    hint.textContent = "✗ 网络错误";
  }
});

$("#proxy-save").addEventListener("click", async () => {
  const hint = $("#proxy-hint");
  const payload = { proxy: $("#proxy-input").value.trim() };
  const ghTok = $("#gh-token-input").value.trim();
  if (ghTok) payload.github_token = ghTok;
  try {
    const r = await fetch("/api/config", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const d = await r.json();
    hint.className = "key-hint" + (d.ok ? "" : " err");
    hint.textContent = d.ok ? "网络设置已保存 ✓ 下次请求立即生效" : "✗ 保存失败";
    toast(d.ok ? "网络设置已保存 ✓" : "网络设置保存失败", d.ok ? "success" : "error");
    if (d.ok) {
      if (ghTok) {
        $("#gh-token-input").value = "";
        $("#gh-token-input").placeholder = "已配置 GitHub Token（留空保持现状）";
      }
      refreshStatus();
    }
  } catch (_) {
    hint.className = "key-hint err";
    hint.textContent = "✗ 网络错误";
  }
});

$("#diag-copy-btn").addEventListener("click", async () => {
  const hint = $("#diag-hint");
  try {
    const r = await fetch("/api/diagnostics");
    const d = await r.json();
    const ok = await copyText(JSON.stringify(d, null, 2));
    hint.className = "key-hint";
    hint.textContent = ok ? "已复制脱敏诊断报告 ✓" : "复制失败";
    toast(ok ? "已复制脱敏诊断报告（不含密钥）📋" : "复制失败", ok ? "success" : "warn");
  } catch (e) {
    hint.className = "key-hint err";
    hint.textContent = "获取诊断信息失败";
    toast("获取诊断信息失败: " + e.message, "error");
  }
});

$("#demo-load-btn").addEventListener("click", () => demoLoad());
$("#demo-clear-btn").addEventListener("click", () => demoClear());
$("#demo-toggle").addEventListener("click", () => (DEMO_ACTIVE ? demoClear() : demoLoad()));
$("#demo-exit").addEventListener("click", () => demoClear());

/* =====================================================================
 * 漫展返图流水线助手 V1: 扫描 / 人物分组 / 排版预览 / 12000×12000 合版 / Manifest
 * =================================================================== */
let PIPE_PHOTOS = [];
let PIPE_GROUPS = [];
let PIPE_LAST_PLAN = null;
let PIPE_LAST_MERGE = null;
let PIPE_PLAN_REQ_ID = 0;
let PIPE_PLAN_ABORT = null;

function collectPipeOverrides() {
  return PIPE_PHOTOS.map((p, idx) => ({
    rel_path: p.rel_path,
    group_id: p.group_id || "未分组",
    order: idx,
    included: p.included !== false,
  }));
}

function ensureGroupList() {
  const seen = new Set(PIPE_GROUPS);
  PIPE_PHOTOS.forEach(p => { if (p.group_id) seen.add(p.group_id); });
  if (!seen.size) seen.add("未分组");
  PIPE_GROUPS = Array.from(seen);
}

function orientLabel(oc) {
  if (oc === "portrait") return "竖构图";
  if (oc === "landscape") return "横构图";
  if (oc === "square") return "方形构图";
  return "未知";
}

function renderExcludedPhotosCard(excludedPhotos, titleText = "📋 本次排除照片摘要（原图未删除、未移动、未修改）") {
  const list = Array.isArray(excludedPhotos) ? excludedPhotos : [];
  if (!list.length) return "";
  const rows = list.map((ex, idx) => {
    const sizeText = ex.effective_size || `${ex.effective_width || 0}×${ex.effective_height || 0}`;
    return `
      <tr>
        <td>${idx + 1}</td>
        <td><code>${escapeHtml(ex.rel_path || ex.filename || "-")}</code></td>
        <td>${escapeHtml(ex.group_id || "未分组")}</td>
        <td><code>${escapeHtml(sizeText)}</code></td>
        <td>${escapeHtml(ex.reason || "-")}</td>
      </tr>
    `;
  }).join("");
  return `
    <div class="card pipe-excluded-card">
      <div class="pipe-sheet-head">
        <div>
          <h4>${escapeHtml(titleText)} · 共 ${list.length} 张</h4>
          <div class="meta">
            <span>状态：仅从本次合版计划中排除，源目录原图保持原样</span>
          </div>
        </div>
      </div>
      <div class="pipe-table-wrap">
        <table class="pipe-excl-table">
          <thead>
            <tr>
              <th scope="col">#</th>
              <th scope="col">文件名 / 相对路径</th>
              <th scope="col">人物组</th>
              <th scope="col">实际尺寸 (有效宽高)</th>
              <th scope="col">排除 / 超限原因</th>
            </tr>
          </thead>
          <tbody>${rows}</tbody>
        </table>
      </div>
    </div>
  `;
}

function renderPipeScanList() {
  const bar = $("#pipe-group-bar");
  const summaryBox = $("#pipe-scan-summary");
  const listBox = $("#pipe-scan-list");
  if (!PIPE_PHOTOS.length) {
    if (bar) bar.hidden = true;
    listBox.innerHTML = emptyState(
      "📸",
      "尚未扫描照片",
      "选择或输入包含 Lightroom 导出 16-bit/8-bit RGB TIFF 的文件夹，点击「1. 扫描照片」开始人物分组与构图预检。"
    );
    return;
  }
  ensureGroupList();
  if (bar) bar.hidden = false;

  const validCount = PIPE_PHOTOS.filter(p => p.valid).length;
  const invalidCount = PIPE_PHOTOS.length - validCount;
  const oversizeCount = PIPE_PHOTOS.filter(p => p.oversize_for_cell).length;
  const includedCount = PIPE_PHOTOS.filter(p => p.valid && p.included !== false).length;
  const excludedCount = PIPE_PHOTOS.length - includedCount;

  summaryBox.innerHTML = `
    <span class="pipe-badge info">共 ${PIPE_PHOTOS.length} 张</span>
    <span class="pipe-badge ok">参与本次合版 ${includedCount} 张</span>
    ${excludedCount ? `<span class="pipe-badge warn">已排除 ${excludedCount} 张</span>` : `<span class="pipe-badge">已排除 0 张</span>`}
    ${oversizeCount ? `<span class="pipe-badge warn">⚠️ 超单元格上限 ${oversizeCount} 张（已默认不参与）</span>` : ""}
    ${invalidCount ? `<span class="pipe-badge err">格式异常 ${invalidCount} 张</span>` : ""}
    <span class="pipe-badge">人物组 ${PIPE_GROUPS.length} 个</span>
  `;

  const byGroup = new Map();
  PIPE_GROUPS.forEach(g => byGroup.set(g, []));
  PIPE_PHOTOS.forEach((p, idx) => {
    const g = p.group_id || "未分组";
    if (!byGroup.has(g)) byGroup.set(g, []);
    byGroup.get(g).push({ photo: p, globalIndex: idx });
  });

  let html = "";
  for (const [gid, entries] of byGroup.entries()) {
    if (!entries.length) continue;
    const pCount = entries.filter(e => e.photo.orientation_class === "portrait").length;
    const lCount = entries.filter(e => e.photo.orientation_class === "landscape").length;
    const sqCount = entries.filter(e => e.photo.orientation_class === "square").length;
    const grpIncluded = entries.filter(e => e.photo.valid && e.photo.included !== false).length;
    const grpExcluded = entries.length - grpIncluded;

    const rowsHtml = entries.map((entry, inGroupIdx) => {
      const p = entry.photo;
      const isIncluded = Boolean(p.valid && p.included !== false);
      const thumb = p.thumbnail_data_url
        ? `<img class="pipe-thumb" src="${p.thumbnail_data_url}" alt="${escapeHtml(p.filename)}" title="8-bit 界面预览缩略图（实际合版直接读取原始 16-bit/8-bit TIFF）">`
        : `<div class="pipe-thumb placeholder">${p.valid ? "TIFF" : "⚠️"}</div>`;

      const groupOptions = PIPE_GROUPS.map(g =>
        `<option value="${escapeHtml(g)}"${g === p.group_id ? " selected" : ""}>${escapeHtml(g)}</option>`
      ).join("");

      let oversizeBanner = "";
      if (p.oversize_for_cell) {
        const limitW = p.cell_limit ? p.cell_limit[0] : "";
        const limitH = p.cell_limit ? p.cell_limit[1] : "";
        const limitStr = (limitW && limitH) ? `（单元格上限 ${limitW}×${limitH}）` : "";
        oversizeBanner = `
          <div class="pipe-oversize-warn">
            ⚠️ <b>超尺寸警告：</b>实际尺寸 <code>${p.effective_width}×${p.effective_height}</code> ${escapeHtml(limitStr)} — ${escapeHtml(p.oversize_reason || "超出单格尺寸上限")}
            ${isIncluded
              ? `<span class="pipe-badge err">🚫 已勾选：将触发 OVERSIZE_FOR_CELL 门禁拦截</span>`
              : `<span class="pipe-badge warn">已默认不参与本次合版（原图保留不修改）</span>`}
          </div>
        `;
      } else if (p.valid && !isIncluded) {
        oversizeBanner = `
          <div class="pipe-excluded-note">
            ⏸ 已手动排除出本次合版（实际尺寸 <code>${p.effective_width}×${p.effective_height}</code> · 原图保留不修改）
          </div>
        `;
      }

      const statusBadges = p.valid
        ? `<span class="pipe-badge ${isIncluded ? "ok" : ""}">${isIncluded ? "✓ 参与合版" : "⏸ 不参与"}</span>
           <span class="pipe-badge ok">${p.bits_per_sample}-bit RGB</span>
           <span class="pipe-badge ${p.oversize_for_cell ? "warn" : "info"}">${orientLabel(p.orientation_class)} (${p.effective_width}×${p.effective_height})</span>
           <span class="pipe-badge">EXIF Orientation=${p.exif_orientation} (${escapeHtml(p.exif_op)})</span>
           <span class="pipe-badge ok">ICC: ${escapeHtml(p.icc_description)}</span>`
        : `<span class="pipe-badge err">❌ ${escapeHtml(p.error_code || "INVALID")}: ${escapeHtml(p.error_message || "格式不合法")}</span>`;

      const rowClass = [
        "pipe-photo-row",
        !p.valid ? "invalid" : "",
        !isIncluded ? "excluded" : "",
        p.oversize_for_cell ? "oversize" : "",
      ].filter(Boolean).join(" ");

      return `
        <div class="${rowClass}" data-rel="${escapeHtml(p.rel_path)}">
          ${thumb}
          <div class="pipe-photo-main">
            <div class="pipe-photo-title">
              <b>#${inGroupIdx + 1}</b> · <span>${escapeHtml(p.filename)}</span>
              <span class="pipe-rel">${escapeHtml(p.rel_path)}</span>
            </div>
            <div class="pipe-photo-badges">${statusBadges}</div>
            ${oversizeBanner}
          </div>
          <div class="pipe-photo-actions">
            <label class="pipe-include-toggle" title="${p.oversize_for_cell ? "超尺寸照片默认不参与；若强行勾选仍会接受 OVERSIZE_FOR_CELL 门禁校验" : "勾选或取消参与本次合版"}">
              <input type="checkbox" class="pipe-include-check" data-idx="${entry.globalIndex}"${isIncluded ? " checked" : ""}${!p.valid ? " disabled" : ""}>
              <span>参与本次合版</span>
            </label>
            <span class="pipe-mini-label">人物组</span>
            <select class="pipe-group-select" aria-label="选择人物组" data-idx="${entry.globalIndex}">${groupOptions}</select>
            <button type="button" class="mini pipe-move-up" data-idx="${entry.globalIndex}" title="在当前人物组内上移">↑</button>
            <button type="button" class="mini pipe-move-down" data-idx="${entry.globalIndex}" title="在当前人物组内下移">↓</button>
          </div>
        </div>
      `;
    }).join("");

    html += `
      <div class="card pipe-group-card">
        <div class="pipe-group-head">
          <h4>👤 人物组：${escapeHtml(gid)} <span class="pipe-rel">（共 ${entries.length} 张 · 参与 ${grpIncluded} / 排除 ${grpExcluded} · 竖 ${pCount} / 横 ${lCount}${sqCount ? ` / 方 ${sqCount}` : ""}）</span></h4>
        </div>
        <div class="pipe-photo-list">${rowsHtml}</div>
      </div>
    `;
  }
  listBox.innerHTML = html;

  listBox.querySelectorAll(".pipe-include-check").forEach(chk => {
    chk.addEventListener("change", () => {
      const i = Number(chk.dataset.idx);
      if (PIPE_PHOTOS[i]) {
        PIPE_PHOTOS[i].included = Boolean(chk.checked);
        renderPipeScanList();
        doPipePlan();
      }
    });
  });

  listBox.querySelectorAll(".pipe-group-select").forEach(sel => {
    sel.addEventListener("change", () => {
      const i = Number(sel.dataset.idx);
      if (PIPE_PHOTOS[i]) {
        PIPE_PHOTOS[i].group_id = sel.value;
        renderPipeScanList();
        doPipePlan();
      }
    });
  });

  listBox.querySelectorAll(".pipe-move-up").forEach(btn => {
    btn.addEventListener("click", () => movePhotoInGroup(Number(btn.dataset.idx), -1));
  });
  listBox.querySelectorAll(".pipe-move-down").forEach(btn => {
    btn.addEventListener("click", () => movePhotoInGroup(Number(btn.dataset.idx), 1));
  });
}

function movePhotoInGroup(index, delta) {
  const target = PIPE_PHOTOS[index];
  if (!target) return;
  const gid = target.group_id;
  const sameGroupIndices = PIPE_PHOTOS
    .map((p, idx) => (p.group_id === gid ? idx : -1))
    .filter(idx => idx >= 0);
  const pos = sameGroupIndices.indexOf(index);
  const swapPos = pos + delta;
  if (pos < 0 || swapPos < 0 || swapPos >= sameGroupIndices.length) return;
  const otherIndex = sameGroupIndices[swapPos];
  const tmp = PIPE_PHOTOS[index];
  PIPE_PHOTOS[index] = PIPE_PHOTOS[otherIndex];
  PIPE_PHOTOS[otherIndex] = tmp;
  renderPipeScanList();
  doPipePlan();
}

function renderPipePlan(plan) {
  const box = $("#pipe-plan-view");
  PIPE_LAST_PLAN = plan;
  if (!plan) {
    box.innerHTML = "";
    return;
  }

  const includedCount = plan.included_count ?? plan.total_photo_count ?? 0;
  const excludedPhotos = Array.isArray(plan.excluded_photos) ? plan.excluded_photos : [];
  const excludedCount = plan.excluded_count ?? excludedPhotos.length;
  const sheetCount = plan.sheet_count ?? 0;

  const mergeBtn = $("#pipe-merge-btn");
  if (mergeBtn) {
    mergeBtn.disabled = !(plan.ok && includedCount > 0 && sheetCount > 0);
  }

  const statsHtml = `
    <div class="pipe-plan-stats">
      <span class="pipe-badge ok">本次参与数量：<b>${includedCount}</b> 张</span>
      <span class="pipe-badge ${excludedCount > 0 ? "warn" : ""}">排除数量：<b>${excludedCount}</b> 张</span>
      <span class="pipe-badge info">预计合版数量：<b>${sheetCount}</b> 张</span>
      <span class="pipe-badge">90° 旋转槽位：<b>${plan.total_rotated_count ?? 0}</b> 个</span>
      <span class="pipe-badge">保留空槽位：<b>${plan.total_empty_slots ?? 0}</b> 个</span>
    </div>
  `;

  const errHtml = (plan.errors && plan.errors.length)
    ? `<div class="pipe-alert err">
         <div class="pipe-alert-title">⚠️ 预检拦截（共 ${plan.errors.length} 项问题，解决后方可执行合成）</div>
         <ul>${plan.errors.map(e => `<li><b>[${escapeHtml(e.code)}]</b> ${escapeHtml(e.message)}</li>`).join("")}</ul>
       </div>`
    : `<div class="pipe-alert ok">
         ✓ <b>预检全部通过</b> — 本次参与 <b>${includedCount}</b> 张照片，已排除 <b>${excludedCount}</b> 张，预计生成 <b>${sheetCount}</b> 张 12000×12000 合版（旋转 90° 槽位 ${plan.total_rotated_count} 个 · 保留空槽位 ${plan.total_empty_slots} 个）。
         <div class="pipe-sub-note">当前策略：${escapeHtml(plan.strategy_description || "")}</div>
       </div>`;

  const sheetsHtml = (plan.sheets || []).map(sh => {
    const guide = sh.pixelcake_manual_face_guide || {};
    const guideClass = guide.requires_manual_face_selection ? "warn" : "info";
    const gridClass = sh.layout === "A_PORTRAIT_3X2" ? "grid-3x2" : "grid-2x3";
    const layoutText = sh.layout === "A_PORTRAIT_3X2"
      ? "布局 A · 竖格 3列×2行 (单格 4000×6000)"
      : "布局 B · 横格 2列×3行 (单格 6000×4000)";

    const slotsHtml = (sh.slots || []).map(sl => {
      if (sl.is_empty) {
        return `
          <div class="pipe-slot empty">
            <div class="pipe-slot-head">
              <span>第 ${sl.slot_number} 格 (R${sl.row + 1}C${sl.col + 1})</span>
              <span class="pipe-badge">⬜ 空槽位</span>
            </div>
            <div class="pipe-slot-empty-text">保留空白 (${sl.cell_box[0]}, ${sl.cell_box[1]})</div>
          </div>
        `;
      }
      const rotBadge = sl.layout_rotation_deg === 90
        ? `<span class="pipe-badge warn">🔄 顺时针旋转 90° (需手动圈脸)</span>`
        : `<span class="pipe-badge ok">0° 原向</span>`;
      const padBadge = sl.pad_mode === "ONE_TO_ONE"
        ? `<span class="pipe-badge">1:1 满格</span>`
        : `<span class="pipe-badge info">居中 1:1 留边</span>`;
      const thumb = sl.thumbnail_data_url
        ? `<img class="pipe-slot-thumb${sl.layout_rotation_deg === 90 ? " rot90" : ""}" src="${sl.thumbnail_data_url}" alt="">`
        : "";

      return `
        <div class="pipe-slot${sl.layout_rotation_deg === 90 ? " rotated" : ""}">
          <div class="pipe-slot-head">
            <b>第 ${sl.slot_number} 格 (R${sl.row + 1}C${sl.col + 1})</b>
            ${rotBadge}
          </div>
          <div class="pipe-slot-body">
            ${thumb}
            <div class="pipe-slot-meta">
              <div class="pipe-slot-fn">${escapeHtml(sl.source_filename)}</div>
              <div>有效尺寸: ${sl.effective_width}×${sl.effective_height} (${orientLabel(sl.orientation_class)})</div>
              <div>粘贴区域: [${(sl.paste_box || []).join(", ")}]</div>
              <div>${padBadge}</div>
            </div>
          </div>
        </div>
      `;
    }).join("");

    return `
      <div class="card pipe-sheet-card">
        <div class="pipe-sheet-head">
          <div>
            <h4>🗂 ${escapeHtml(sh.sheet_id)} · 人物组「${escapeHtml(sh.group_id)}」（第 ${sh.group_batch_index} 批）</h4>
            <div class="meta">
              <span>${layoutText}</span>
              <span>位深: ${sh.bits_per_sample}-bit RGB</span>
              <span>ICC: ${escapeHtml(sh.icc_description)}</span>
              <span>照片: ${sh.photo_count}/6（空槽位 ${sh.empty_slot_count}）</span>
            </div>
          </div>
        </div>
        <div class="pipe-face-banner ${guideClass}">
          🎯 <b>PixelCake 圈脸提示：</b>${escapeHtml(guide.notice_text || "")}
        </div>
        <div class="pipe-slot-grid ${gridClass}">${slotsHtml}</div>
      </div>
    `;
  }).join("");

  const excludedHtml = renderExcludedPhotosCard(
    excludedPhotos,
    "📋 合成前排除照片清单（原图不删除、不移动、不修改）"
  );

  box.innerHTML = `<div class="sub-title">📐 合成前排版与旋转槽位预览</div>${statsHtml}${errHtml}${sheetsHtml}${excludedHtml}`;
}

function renderPipeMergeResult(res) {
  const box = $("#pipe-merge-result");
  PIPE_LAST_MERGE = res;
  if (!res) {
    box.innerHTML = "";
    return;
  }

  const includedCount = res.included_count ?? 0;
  const excludedPhotos = Array.isArray(res.excluded_photos) ? res.excluded_photos : [];
  const excludedCount = res.excluded_count ?? excludedPhotos.length;

  const noticesHtml = (res.manual_face_notices || []).map(n => `<li>${escapeHtml(n)}</li>`).join("");
  const cardsHtml = (res.results || []).map(r => {
    if (!r.ok) {
      return `
        <div class="card pipe-res-card err">
          <h4>❌ ${escapeHtml(r.sheet_id)} · 人物组「${escapeHtml(r.group_id)}」合成失败</h4>
          <div class="desc">[${escapeHtml(r.error_code || "ERROR")}] ${escapeHtml(r.error_message || "")}</div>
        </div>
      `;
    }
    const guide = r.pixelcake_manual_face_guide || {};
    const mm = r.memory_metrics || {};
    return `
      <div class="card pipe-res-card ok">
        <div class="pipe-sheet-head">
          <div>
            <h4>✅ ${escapeHtml(r.output_filename)} <span class="pipe-rel">（${escapeHtml(r.sheet_id)} · 人物组「${escapeHtml(r.group_id)}」）</span></h4>
            <div class="meta">
              <span>${r.bits_per_sample}-bit RGB TIFF</span>
              <span>ICC: ${escapeHtml(r.icc_description)}</span>
              <span>SHA-256: ${escapeHtml((r.output_tiff_sha256 || "").slice(0, 16))}…</span>
              <span>耗时: ${r.elapsed_seconds}s</span>
              ${mm.rss_peak_after_encode_mib ? `<span>峰值 RSS: ${mm.rss_peak_after_encode_mib} MiB</span>` : ""}
            </div>
          </div>
          <div>
            <button type="button" class="mini primary pipe-view-manifest" data-path="${escapeHtml(r.manifest_path)}">📄 查看 Manifest</button>
          </div>
        </div>
        <div class="pipe-face-banner ${guide.requires_manual_face_selection ? "warn" : "info"}">
          🎯 ${escapeHtml(guide.notice_text || "")}
        </div>
      </div>
    `;
  }).join("");

  const excludedHtml = renderExcludedPhotosCard(
    excludedPhotos,
    "📋 本次合版排除照片结果摘要（原图未删除、未移动、未修改）"
  );

  box.innerHTML = `
    <div class="sub-title">🚀 合版执行结果与 PixelCake 手动圈脸清单</div>
    <div class="pipe-alert ${res.ok ? "ok" : "err"}">
      <div><b>${res.ok ? "✅ 全部合版已完成并校验通过" : "⚠️ 部分或全部合版未完成"}</b> — 成功合版 ${res.succeeded_count || 0} 张 / 失败 ${res.failed_count || 0} 张 · 本次参与照片 <b>${includedCount}</b> 张 · 排除照片 <b>${excludedCount}</b> 张 · 输出目录：<code>${escapeHtml(res.output_dir || "")}</code></div>
      ${noticesHtml ? `<div style="margin-top:8px"><b>PixelCake 圈脸核对汇总：</b><ul>${noticesHtml}</ul></div>` : ""}
    </div>
    ${cardsHtml}
    ${excludedHtml}
  `;

  box.querySelectorAll(".pipe-view-manifest").forEach(btn => {
    btn.addEventListener("click", () => openManifestModal(btn.dataset.path));
  });
}

async function openManifestModal(manifestPath) {
  try {
    const r = await fetch("/api/pipeline/manifest?path=" + encodeURIComponent(manifestPath));
    const d = await r.json();
    if (!d.ok) {
      toast(d.message || "无法读取 Manifest", "error");
      return;
    }
    $("#pipe-modal-title").textContent = "Manifest 详情 · " + (d.manifest.output_filename || d.path);
    $("#pipe-modal-body").textContent = JSON.stringify(d.manifest, null, 2);
    openDialog(MANIFEST_MODAL);
  } catch (e) {
    toast("读取 Manifest 失败: " + e.message, "error");
  }
}

async function pickFolderInto(inputSelector, promptText) {
  try {
    const r = await fetch("/api/pipeline/pick-folder", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ prompt: promptText }),
    });
    const d = await r.json();
    if (d.ok && d.path) {
      $(inputSelector).value = d.path;
      toast("已选择目录: " + d.path, "success", 2400);
    } else if (!d.cancelled && d.message) {
      toast(d.message, "warn");
    }
  } catch (_) {
    toast("无法唤起文件夹选择器，请直接在输入框粘贴路径", "warn");
  }
}

async function doPipeScan() {
  const inputDir = $("#pipe-input-dir").value.trim();
  if (!inputDir) {
    toast("请先填写或选择包含 TIFF 照片的输入目录", "warn");
    return;
  }
  const btn = $("#pipe-scan-btn");
  btn.disabled = true;
  btn.textContent = "扫描中…";
  $("#pipe-scan-list").innerHTML = skeleton(3);
  $("#pipe-plan-view").innerHTML = "";
  $("#pipe-merge-result").innerHTML = "";
  try {
    const r = await fetch("/api/pipeline/scan", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ input_dir: inputDir, include_thumbnails: true }),
    });
    const d = await r.json();
    if (!d.ok) {
      $("#pipe-scan-list").innerHTML = emptyState("⚠️", "扫描失败", d.message || "请检查输入目录是否存在。");
      toast(d.message || "扫描失败", "error");
      return;
    }
    PIPE_PHOTOS = (d.photos || []).map(p => ({
      ...p,
      included: p.included !== undefined ? Boolean(p.included) : Boolean(p.valid && !p.oversize_for_cell),
    }));
    PIPE_GROUPS = (d.groups || []).map(g => g.group_id);
    renderPipeScanList();
    if ((d.oversize_count || 0) > 0) {
      toast(
        `已扫描 ${d.total_count} 张：默认参与 ${d.included_count} 张，超尺寸默认不参与 ${d.oversize_count} 张`,
        "warn",
        4200
      );
    } else {
      toast(`已扫描 ${d.total_count} 张 TIFF 照片（参与 ${d.included_count ?? d.valid_count} 张）`, "success");
    }
    if (d.total_count > 0) {
      await doPipePlan();
    }
  } catch (e) {
    toast("扫描请求异常: " + e.message, "error");
  } finally {
    btn.disabled = false;
    btn.textContent = "🔍 1. 扫描照片";
  }
}

async function doPipePlan() {
  const inputDir = $("#pipe-input-dir").value.trim();
  if (!inputDir) {
    toast("请先填写输入目录并扫描照片", "warn");
    return;
  }
  const strategy = $("#pipe-strategy").value;
  const btn = $("#pipe-plan-btn");
  btn.disabled = true;
  btn.textContent = "计算排版中…";

  if (PIPE_PLAN_ABORT) {
    try { PIPE_PLAN_ABORT.abort(); } catch (_) {}
  }
  PIPE_PLAN_ABORT = new AbortController();
  const currentReqId = ++PIPE_PLAN_REQ_ID;

  try {
    const r = await fetch("/api/pipeline/plan", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        input_dir: inputDir,
        strategy,
        group_overrides: collectPipeOverrides(),
      }),
      signal: PIPE_PLAN_ABORT.signal,
    });
    const d = await r.json();

    if (currentReqId !== PIPE_PLAN_REQ_ID) return;

    if (d.code && !d.sheets && !d.errors) {
      toast(d.message || "排版计算失败", "error");
      return;
    }
    renderPipePlan(d);
    if (d.ok) {
      toast(
        `预览已就绪：参与 ${d.included_count ?? d.total_photo_count} 张，排除 ${d.excluded_count ?? 0} 张，预计 ${d.sheet_count} 张合版`,
        "info",
        2800
      );
    } else {
      toast("存在未通过预检的文件或没有任何可参与合版的照片，请查看提示框", "warn", 3800);
    }
  } catch (e) {
    if (e.name === "AbortError") return;
    if (currentReqId === PIPE_PLAN_REQ_ID) {
      toast("生成预览失败: " + e.message, "error");
    }
  } finally {
    if (currentReqId === PIPE_PLAN_REQ_ID) {
      btn.disabled = false;
      btn.textContent = "📐 2. 生成合成前预览";
    }
  }
}

async function doPipeMerge() {
  const inputDir = $("#pipe-input-dir").value.trim();
  const outputDir = $("#pipe-output-dir").value.trim();
  if (!inputDir || !outputDir) {
    toast("请同时填写输入目录和独立的输出目录", "warn");
    return;
  }
  const includedValidCount = PIPE_PHOTOS.filter(p => p.valid && p.included !== false).length;
  if (PIPE_PHOTOS.length > 0 && includedValidCount === 0) {
    const msg = "没有任何合格且已勾选「参与本次合版」的照片，已禁止执行合版。请至少勾选 1 张尺寸合规的照片。";
    $("#pipe-merge-result").innerHTML = emptyState("🚫", "禁止执行合版", msg);
    toast(msg, "error", 4200);
    return;
  }
  const strategy = $("#pipe-strategy").value;
  const btn = $("#pipe-merge-btn");
  btn.disabled = true;
  btn.textContent = "正在合成 12000×12000 TIFF…";
  $("#pipe-merge-result").innerHTML = skeleton(2);
  try {
    const r = await fetch("/api/pipeline/merge", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        input_dir: inputDir,
        output_dir: outputDir,
        strategy,
        group_overrides: collectPipeOverrides(),
      }),
    });
    const d = await r.json();
    if (!r.ok && !d.results) {
      const detailErrors = (d.detail && Array.isArray(d.detail))
        ? d.detail.map(e => `[${e.code}] ${e.message}`).join("；")
        : "";
      const fullMsg = detailErrors ? `${d.message || "合版被拦截"}：${detailErrors}` : (d.message || "请先修正预检错误。");
      $("#pipe-merge-result").innerHTML = emptyState("⚠️", "合版被拦截", fullMsg);
      toast(fullMsg, "error", 4500);
      return;
    }
    renderPipeMergeResult(d);
    if (d.ok) {
      toast(
        `合版成功：参与 ${d.included_count ?? 0} 张，排除 ${d.excluded_count ?? 0} 张，已输出 ${d.succeeded_count} 张合版 TIFF`,
        "success",
        4200
      );
    } else {
      toast("部分合版执行失败，请检查结果详情", "error", 4200);
    }
  } catch (e) {
    toast("合版请求失败: " + e.message, "error");
  } finally {
    const canStillMerge = Boolean(
      PIPE_LAST_PLAN && PIPE_LAST_PLAN.ok && (PIPE_LAST_PLAN.included_count || 0) > 0
    );
    btn.disabled = PIPE_LAST_PLAN ? !canStillMerge : false;
    btn.textContent = "🚀 3. 确认并执行合版";
  }
}

$("#pipe-pick-in").addEventListener("click", () => pickFolderInto("#pipe-input-dir", "选择包含导出 TIFF 的输入目录"));
$("#pipe-pick-out").addEventListener("click", () => pickFolderInto("#pipe-output-dir", "选择独立的合版输出目录"));
$("#pipe-scan-btn").addEventListener("click", doPipeScan);
$("#pipe-plan-btn").addEventListener("click", doPipePlan);
$("#pipe-strategy").addEventListener("change", () => { if (PIPE_PHOTOS.length) doPipePlan(); });
$("#pipe-merge-btn").addEventListener("click", doPipeMerge);

$("#pipe-add-group-btn").addEventListener("click", () => {
  const name = $("#pipe-new-group").value.trim();
  if (!name) {
    toast("请输入新人物组名称", "warn");
    return;
  }
  if (!PIPE_GROUPS.includes(name)) PIPE_GROUPS.push(name);
  $("#pipe-new-group").value = "";
  renderPipeScanList();
  toast(`已创建人物组「${name}」，可在照片下拉框中分配照片`, "success");
});

$("#pipe-apply-suggest-btn").addEventListener("click", () => {
  let changed = 0;
  PIPE_PHOTOS.forEach(p => {
    if (p.suggested_group && p.group_id === "未分组") {
      p.group_id = p.suggested_group;
      changed += 1;
    }
  });
  ensureGroupList();
  renderPipeScanList();
  if (changed > 0) {
    toast(`已根据文件名前缀自动填充 ${changed} 张照片的人物组建议，请核对后生成预览`, "success");
    doPipePlan();
  } else {
    toast("当前没有处于「未分组」且含明显文件名前缀的照片", "info");
  }
});

$("#pipe-open-out").addEventListener("click", async () => {
  const outputDir = $("#pipe-output-dir").value.trim();
  if (!outputDir) {
    toast("请先填写输出目录路径", "warn");
    return;
  }
  const r = await fetch("/api/pipeline/open-output", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ output_dir: outputDir }),
  });
  const d = await r.json();
  toast(d.ok ? "已在 Finder 中打开输出目录" : (d.message || "无法打开输出目录"), d.ok ? "success" : "warn");
});

$("#pipe-export-btn").addEventListener("click", async () => {
  const outputDir = $("#pipe-output-dir").value.trim();
  if (!outputDir) {
    toast("请先填写输出目录并完成合版后再导出结果清单", "warn");
    return;
  }
  const r = await fetch("/api/pipeline/export-summary", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ output_dir: outputDir, save_to_file: true }),
  });
  const d = await r.json();
  if (!d.ok) {
    toast(d.message || "导出结果清单失败", "error");
    return;
  }
  $("#pipe-modal-title").textContent = "合版结果与 PixelCake 手动圈脸清单" + (d.saved_path ? `（已保存至 ${d.saved_path}）` : "");
  $("#pipe-modal-body").textContent = d.content;
  openDialog(MANIFEST_MODAL);
  await copyText(d.content);
  toast("结果清单已导出到输出目录并复制到剪贴板 📋", "success", 3600);
});

$("#pipe-modal-close").addEventListener("click", () => closeDialog(MANIFEST_MODAL));
$("#pipe-modal-copy").addEventListener("click", async () => {
  const ok = await copyText($("#pipe-modal-body").textContent || "");
  toast(ok ? "已复制到剪贴板 ✓" : "复制失败", ok ? "success" : "warn");
});

/* =====================================================================
 * 启动初始化
 * =================================================================== */
syncThemeControls();
setInterval(refreshStatus, 15000);
refreshStatus();
loadConfig();
loadProviderBadge();
loadProviders();
loadChatHistory();
loadNewModels();
renderPipeScanList();
