// LioDesktop UI 逻辑: 状态灯/雷达/问答/核验台/演示模式/设置
const $ = s => document.querySelector(s);
const $$ = s => Array.from(document.querySelectorAll(s));

/* =====================================================================
 * Toast: 非阻塞悬浮提示(替代 alert 与容易被忽略的静态小字)
 * =================================================================== */
const TOAST_ICON = { success: "✓", error: "✕", warn: "!", info: "i" };
function toast(msg, kind = "info", ms = 3200) {
  const box = $("#toast-box");
  if (!box) return;
  const el = document.createElement("div");
  el.className = "toast " + kind;
  el.innerHTML = `<span class="t-ico">${TOAST_ICON[kind] || "i"}</span><span class="t-msg"></span>`;
  el.querySelector(".t-msg").textContent = msg;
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
  if (now - _errToastAt > 8000) {   // 防轰炸: 8 秒内只提示一次
    _errToastAt = now;
    toast("检测到系统微小异常, 已自动记录错误日志", "warn", 4200);
  }
  try {
    fetch("/api/client-error", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ kind, detail: String(detail || "").slice(0, 1000) }) });
  } catch (e) { /* 记录失败也不能再抛 */ }
}
window.addEventListener("error", e => reportClientError("error", `${e.message} @ ${e.filename}:${e.lineno}`));
window.addEventListener("unhandledrejection", e => {
  const r = e.reason;
  reportClientError("unhandledrejection", (r && (r.stack || r.message)) || r);
});

/* =====================================================================
 * 通用工具
 * =================================================================== */
function escapeHtml(s) {
  return String(s == null ? "" : s)
    .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
}
function mdRender(text) {
  let h = escapeHtml(text);
  h = h.replace(/```(\w*)\n([\s\S]*?)```/g, "<pre><code>$2</code></pre>");
  h = h.replace(/`([^`]+)`/g, "<code>$1</code>");
  h = h.replace(/\*\*(.+?)\*\*/g, "<b>$1</b>");
  h = h.replace(/^### (.+)$/gm, "<h4>$1</h4>");
  h = h.replace(/^## (.+)$/gm, "<h3>$1</h3>");
  h = h.replace(/^- (.+)$/gm, "• $1");
  h = h.replace(/\[([^\]]+)\]\(([^)]+)\)/g, '<a href="$2" target="_blank">$1</a>');
  h = h.replace(/\n/g, "<br>");
  return h;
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
    ? `<div class="es-tags">${tags.map(t => `<button class="tag" ${attr}="${escapeHtml(t)}">${escapeHtml(t)}</button>`).join("")}</div>`
    : "";
  return `<div class="empty-state">
    <div class="es-icon">${icon}</div>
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
  } catch (e) { /* 落到下面的兜底 */ }
  const ta = document.createElement("textarea");
  ta.value = text;
  ta.style.position = "fixed"; ta.style.opacity = "0";
  document.body.appendChild(ta); ta.select();
  let ok = false;
  try { ok = document.execCommand("copy"); } catch (e) { ok = false; }
  ta.remove();
  return ok;
}

/* =====================================================================
 * 侧边栏切换
 * =================================================================== */
$$(".nav-btn").forEach(btn => {
  btn.addEventListener("click", () => {
    $$(".nav-btn").forEach(b => b.classList.remove("active"));
    $$(".page").forEach(p => p.classList.remove("active"));
    btn.classList.add("active");
    $("#page-" + btn.dataset.page).classList.add("active");
    if (btn.dataset.page === "radar" && !window._radarLoaded) loadNewModels();
    if (btn.dataset.page === "models" && !window._modelsLoaded) {
      window._modelsLoaded = true; loadModels(); loadVerifyHistory();
    }
  });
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
  github: "GitHub 雷达数据源(api.github.com)\n用于搜索近 7 天新项目与官方仓库",
  models: "HuggingFace 模型库(huggingface.co)\n用于新模型追踪与核验证据采集",
  llm: "大模型服务\n在线 = 已配置可用的 API Key 或本地 Ollama",
  core: "内置内核(Flask + waitress, 仅监听 127.0.0.1)\n离线时请重启应用",
};
async function refreshStatus() {
  try {
    const r = await fetch("/status");
    const d = await r.json();
    for (const [name, st] of Object.entries(d)) {
      if (name === "network") continue;
      const dot = $("#dot-" + name);
      const status = (st && st.status) || "unknown";
      if (dot) dot.className = "dot " + status;
      const row = document.querySelector(`.status-row[data-svc="${name}"]`);
      if (row) {
        const err = st && st.error ? `\n最近错误: ${st.error}` : "";
        row.dataset.tip = `${STATUS_TIP[name] || name}\n当前状态: ${STATUS_TEXT[status] || status}${err}`;
      }
    }
    const net = d.network || {};
    $("#dot-core").className = "dot online";
    const coreRow = document.querySelector('.status-row[data-svc="core"]');
    if (coreRow) coreRow.dataset.tip = STATUS_TIP.core + "\n当前状态: 在线 · 内核已就绪";
    $("#net-mode").textContent = net.mode === "proxy"
      ? `网络: 走代理 ${net.proxy}`
      : "网络: 直连(未使用代理)";
  } catch (e) { $("#dot-core").className = "dot error"; }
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
    setDemoUI(!!d.demo_mode);
  } catch (e) { /* 配置读不到不阻塞界面 */ }
}

async function loadProviderBadge() {
  try {
    const r = await fetch("/api/providers");
    const d = await r.json();
    const badge = $("#provider-badge");
    if (!d.ok || !d.active) { badge.textContent = "未配置供应商"; badge.className = "provider-badge none"; return; }
    const cur = (d.providers || []).find(p => p.name === d.active) || {};
    const ok = cur.has_key || (cur.base_url || "").includes("127.0.0.1");
    badge.textContent = `${d.active}${ok ? " · 已就绪" : " · 缺 Key"}`;
    badge.className = "provider-badge" + (ok ? "" : " none");
    badge.title = `${cur.base_url || ""}\n模型: ${cur.model || "-"}\n${ok ? "可用于真实问答与核验" : "尚未配置 API Key"}`;
  } catch (e) { /* 忽略 */ }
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
    if (showToast) toast(`演示数据已就绪: ${s.radar} 条资讯 · ${s.verify} 份核验报告 · ${s.chat} 轮问答`, "success", 4200);
    // 刷新各页, 让演示数据立刻可见
    window._radarLoaded = true; window._modelsLoaded = true;
    loadNewModels(); loadModels(); loadVerifyHistory(); loadChatHistory(); loadConfig();
  } catch (e) {
    toast("演示数据加载失败: " + e.message, "error");
  } finally { if (btn) btn.disabled = false; }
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
    loadNewModels(); loadModels(); loadVerifyHistory(); loadChatHistory(); loadConfig();
  } catch (e) { toast("退出演示失败: " + e.message, "error"); }
}

/* =====================================================================
 * 资讯雷达
 * =================================================================== */
function renderRepos(items) {
  const box = $("#radar-list");
  if (!items.length) {
    box.innerHTML = emptyState("🛰", "这里还没有情报",
      "试试用关键词搜索, 或者点下面任意一个热词看看最近的开源动态。",
      ["qwen", "deepseek", "agent", "llm", "MoE"]);
    bindRadarTags(box);
    return;
  }
  box.innerHTML = items.map(it => `
    <div class="card">
      <h4><a href="${escapeHtml(it.url)}" target="_blank" rel="noopener">${escapeHtml(it.name)}</a></h4>
      <div class="desc">${escapeHtml(it.desc || "—")}</div>
      <div class="meta">
        <span class="stars">★ ${it.stars}</span>
        <span>${escapeHtml(it.lang || "")}</span>
        <span>创建 ${escapeHtml(it.created || "")}</span>
        <span>更新 ${escapeHtml(it.pushed || "")}</span>
      </div>
    </div>`).join("");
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
      $("#radar-list").innerHTML = emptyState("⚠️", "这次没取到数据",
        (d.message || "数据源暂时不可达。可以点右上角「🎭 加载演示数据」先看内置精选情报。"),
        ["qwen", "deepseek"], "data-q");
      bindRadarTags($("#radar-list"));
      return;
    }
    renderRepos(d.items || []);
    if (d.demo) toast("演示模式: 当前展示内置精选情报", "info", 2600);
    else if (!(d.items || []).length) toast(`${label} 没有匹配结果`, "info", 2400);
  } catch (e) {
    $("#radar-list").innerHTML = emptyState("📡", "网络不可达",
      "当前无法连接外网。演示数据可以在完全离线的环境下展示完整情报能力。",
      ["qwen", "deepseek"], "data-q");
    bindRadarTags($("#radar-list"));
  }
}
function loadNewModels() { window._radarLoaded = true; return radarFetch("days=7", "近 7 天新项目"); }
$("#radar-new").addEventListener("click", loadNewModels);
$("#radar-search").addEventListener("click", () => {
  const q = $("#radar-q").value.trim();
  if (!q) { toast("请先输入搜索关键词", "warn", 2200); return; }
  radarFetch("q=" + encodeURIComponent(q), "搜索");
});
$("#radar-q").addEventListener("keydown", e => { if (e.key === "Enter") $("#radar-search").click(); });
bindRadarTags(document);

/* =====================================================================
 * 聊天(带历史 + Markdown)
 * =================================================================== */
function addMsg(who, text, time) {
  const m = document.createElement("div");
  m.className = "msg " + who;
  m.innerHTML = mdRender(text);
  if (time) {
    const t = document.createElement("div");
    t.className = "msg-time"; t.textContent = time;
    m.appendChild(t);
  }
  $("#chat-box").appendChild(m);
  $("#chat-box").scrollTop = 99999;
  return m;
}
async function loadChatHistory() {
  try {
    const r = await fetch("/api/history?kind=chat&limit=20");
    const d = await r.json();
    if (!d.ok || !d.items.length) {
      $("#chat-box").innerHTML = emptyState("💬", "还没有对话记录",
        "直接问点别的也行, 比如「MoE 和稠密模型差在哪」「Qwen2.5-72B 和 DeepSeek-V3 怎么选」。");
      return;
    }
    const items = d.items.slice().reverse();
    $("#chat-box").innerHTML = '<div class="msg-time" style="text-align:center">— 历史记录 —</div>';
    items.forEach(it => { addMsg("user", it.query, it.time); addMsg("bot", it.result, ""); });
  } catch (e) { /* 历史读不到不影响当前会话 */ }
}
async function sendChat() {
  const q = $("#chat-input").value.trim();
  if (!q) return;
  if ($("#chat-box").querySelector(".empty-state")) $("#chat-box").innerHTML = "";
  addMsg("user", q);
  const wait = addMsg("bot", "");
  $("#chat-input").value = "";
  const cursor = document.createElement("span");
  cursor.className = "stream-cursor";
  wait.appendChild(cursor);
  let full = "";
  const render = () => { wait.innerHTML = mdRender(full); wait.appendChild(cursor); scrollChat(); };
  const renderFinal = () => { wait.innerHTML = mdRender(full); scrollChat(); };
  try {
    const r = await fetch("/api/chat/stream", { method: "POST",
      headers: { "Content-Type": "application/json" }, body: JSON.stringify({ q }) });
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
        const rawEvent = buf.slice(0, idx); buf = buf.slice(idx + 2);
        const lines = rawEvent.split("\n");
        const eventName = (lines.find(l => l.startsWith("event: ")) || "").slice(7).trim();
        const data = (lines.find(l => l.startsWith("data: ")) || "").slice(6).trim();
        if (!data) continue;
        if (eventName === "error") {
          const err = JSON.parse(data);
          cursor.remove();
          wait.textContent = "⚠ " + (err.message || err.code || "请求失败");
          wait.className = "msg bot err";
          toast(err.message || "问答失败", "error");
          return;
        }
        if (data === "[DONE]") {
          cursor.remove();
          renderFinal();
          if (isDemo) toast("演示模式: 该回答来自内置问答库", "info", 2600);
          return;
        }
        const d = JSON.parse(data);
        if (d.demo) isDemo = true;
        if (d.delta) { full += d.delta; render(); }
      }
    }
    cursor.remove();
    if (!full) { wait.textContent = "⚠ 空回复"; wait.className = "msg bot err"; }
  } catch (e) {
    cursor.remove();
    wait.innerHTML = full ? mdRender(full) + "<br>⚠ 连接中断" : "⚠ 网络错误";
    wait.className = "msg bot err";
  }
}
function scrollChat() {
  $("#chat-box").scrollTop = 99999;
}
$("#chat-send").addEventListener("click", sendChat);
$("#chat-input").addEventListener("keydown", e => { if (e.key === "Enter") sendChat(); });

/* =====================================================================
 * 核验台: 结构化报告
 * =================================================================== */
let LAST_VERIFY = null;

function renderReport(d) {
  const box = $("#verify-result");
  if (!d.ok) {
    box.innerHTML = emptyState("⚠️", "核验没能完成", d.message || "服务暂时不可用, 请稍后重试。");
    return;
  }
  LAST_VERIFY = d;
  const rating = d.rating || { level: "insufficient", badge: "🔍 证据不足", confidence: 30 };
  const models = (d.models || []).join(" / ") || "未识别";
  const points = (d.key_points || []).map(p => `<li>${escapeHtml(p)}</li>`).join("");
  const angles = (d.inquiry_angles || []).map(a => `<li>${escapeHtml(a)}</li>`).join("");
  const sources = (d.sources || []).map(s => `
    <a class="vr-source${String(s.kind || "").includes("miss") ? " miss" : ""}"
       href="${escapeHtml(s.url)}" target="_blank" rel="noopener">
      <div class="vs-label">${escapeHtml(s.label)}</div>
      <div class="vs-detail">${escapeHtml(s.detail)}</div>
    </a>`).join("");
  const evidence = (d.evidence || []).length
    ? `<div class="vr-section">
         <div class="vr-section-title">原始证据记录</div>
         <div class="vr-evidence">${escapeHtml((d.evidence || []).join("\n")).replace(/\n/g, "<br>")}</div>
       </div>` : "";

  box.innerHTML = `
    <div class="verify-report">
      <div class="vr-head">
        <div class="vr-badge ${escapeHtml(rating.level)}">${escapeHtml(rating.badge)}</div>
        <div class="vr-conf">
          <span>置信度 ${rating.confidence}%</span>
          <span class="vr-bar"><i style="width:${Number(rating.confidence) || 0}%"></i></span>
          <span class="vr-models">识别模型: ${escapeHtml(models)}</span>
          ${d.demo ? '<span class="vr-demo-flag">演示数据</span>' : ""}
        </div>
        <div class="vr-actions">
          <button id="vr-copy-md">📋 复制 Markdown 报告</button>
          <button id="vr-copy-news" class="primary">📢 导出快讯播报稿</button>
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
          <div class="vr-section-title">证据链溯源 (点击可跳转官方来源)</div>
          <div class="vr-sources">${sources}</div>
        </div>` : ""}
        ${angles ? `<div class="vr-section">
          <div class="vr-section-title">质询建议 (Inquiry Angles)</div>
          <ul class="vr-angles">${angles}</ul>
        </div>` : ""}
        ${d.report ? `<div class="vr-section">
          <div class="vr-section-title">详细分析</div>
          <div class="vr-report">${mdRender(d.report)}</div>
        </div>` : ""}
        ${evidence}
      </div>
    </div>`;

  $("#vr-copy-md").addEventListener("click", () => exportReport("markdown", "已复制 Markdown 核验报告 📋"));
  $("#vr-copy-news").addEventListener("click", () => exportReport("broadcast", "已复制 50 秒快讯播报稿 📢"));
}

async function exportReport(format, okMsg) {
  if (!LAST_VERIFY) return;
  try {
    const r = await fetch("/api/verify/export", { method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ result: LAST_VERIFY, format }) });
    const d = await r.json();
    if (!d.ok) { toast(d.message || "导出失败", "error"); return; }
    const ok = await copyText(d.content);
    toast(ok ? okMsg : "复制失败, 请手动选中文本复制", ok ? "success" : "warn");
  } catch (e) { toast("导出失败: " + e.message, "error"); }
}

async function doVerify() {
  const t = $("#verify-text").value.trim();
  if (!t) { toast("请先贴上要核验的传闻内容", "warn", 2200); return; }
  $("#verify-result").innerHTML = skeleton(3);
  const btn = $("#verify-btn");
  btn.disabled = true; btn.textContent = "核验中…";
  try {
    const r = await fetch("/api/verify", { method: "POST",
      headers: { "Content-Type": "application/json" }, body: JSON.stringify({ text: t }) });
    renderReport(await r.json());
  } catch (e) {
    $("#verify-result").innerHTML = emptyState("📡", "网络不可达", "核验需要联网采集证据, 请检查网络或开启演示模式。");
  } finally { btn.disabled = false; btn.textContent = "核验"; loadVerifyHistory(); }
}
$("#verify-btn").addEventListener("click", doVerify);
$("#verify-text").addEventListener("keydown", e => { if (e.key === "Enter") doVerify(); });
$$("[data-verify]").forEach(b => b.addEventListener("click", () => {
  $("#verify-text").value = b.dataset.verify;
  doVerify();
}));

async function loadModels() {
  $("#models-list").innerHTML = skeleton(3);
  try {
    const r = await fetch("/api/models");
    const d = await r.json();
    if (!d.ok) {
      $("#models-list").innerHTML = emptyState("⚠️", "模型列表取不到", d.message || "数据源暂时不可达。");
      return;
    }
    const items = d.items || [];
    $("#models-list").innerHTML = items.length ? items.map(it => `
      <div class="card">
        <h4><a href="${escapeHtml(it.url)}" target="_blank" rel="noopener">${escapeHtml(it.id)}</a></h4>
        <div class="meta">
          <span class="stars">♥ ${it.likes}</span>
          <span>↓ ${it.downloads}</span>
          <span>${escapeHtml(it.size || "")}</span>
          <span>${escapeHtml(it.pipeline || "")}</span>
          <span>更新 ${escapeHtml(it.modified || "")}</span>
        </div>
      </div>`).join("") : emptyState("🔬", "近 7 天没有新模型", "换个时间窗口再看看, 或者先加载演示数据。");
  } catch (e) {
    $("#models-list").innerHTML = emptyState("📡", "网络不可达", "无法连接 HuggingFace, 可开启演示模式离线展示。");
  }
}
$("#models-refresh").addEventListener("click", loadModels);

async function loadVerifyHistory() {
  try {
    const r = await fetch("/api/history?kind=verify&limit=8");
    const d = await r.json();
    if (!d.ok || !d.items.length) {
      $("#verify-history").innerHTML = emptyState("🗂", "还没有核验记录",
        "贴一条传闻到上面的输入框, 30 秒内就能拿到带证据链的核验报告。");
      return;
    }
    $("#verify-history").innerHTML = d.items.map((it, i) => `
      <div class="card hist" data-i="${i}">
        <h4>${escapeHtml((it.query || "").slice(0, 60))}</h4>
        <div class="meta"><span>${escapeHtml(it.time || "")}</span>
          ${it.tag === "demo" ? '<span class="vr-demo-flag">演示数据</span>' : ""}</div>
        <div class="hist-report" style="display:none">${escapeHtml(it.result).slice(0, 800)}</div>
      </div>`).join("");
    $$(".hist").forEach(el => el.addEventListener("click", () => {
      const rp = el.querySelector(".hist-report");
      rp.style.display = rp.style.display === "none" ? "block" : "none";
    }));
  } catch (e) { /* 历史读不到不影响主流程 */ }
}

/* =====================================================================
 * 设置: 供应商 / 代理 / 演示
 * =================================================================== */
const PRESETS = {
  deepseek:   { base: "https://api.deepseek.com",                                    model: "deepseek-v4-flash" },
  qwen:       { base: "https://dashscope.aliyuncs.com/compatible-mode/v1",           model: "qwen-plus" },
  openai:     { base: "https://api.openai.com/v1",                                   model: "gpt-4o-mini" },
  kimi:       { base: "https://api.moonshot.cn/v1",                                  model: "moonshot-v1-8k" },
  glm:        { base: "https://open.bigmodel.cn/api/paas/v4",                        model: "glm-4-flash" },
  ollama:     { base: "http://127.0.0.1:11434/v1",                                   model: "qwen2.5:7b" },
  openrouter: { base: "https://openrouter.ai/api/v1",                                model: "openai/gpt-4o-mini" },
};
$("#preset-apply").addEventListener("click", () => {
  const key = $("#preset-select").value;
  const p = PRESETS[key];
  if (!p) return;
  $("#p-name").value = key;
  $("#p-base").value = p.base;
  $("#p-model").value = p.model;
  $("#p-key").value = "";
  toast(`已填入 ${key} 预设, 补上 API Key 后保存即可`, "info", 2600);
});

async function loadProviders() {
  try {
    const r = await fetch("/api/providers");
    const d = await r.json();
    if (!d.ok) return;
    $("#provider-list").innerHTML = (d.providers || []).map(pv => `
      <div class="card provider-item">
        <div>
          <div class="pname">${escapeHtml(pv.name)}${pv.name === d.active ? '<span class="active-badge">当前</span>' : ""}</div>
          <div class="pmeta">${escapeHtml(pv.base_url)} · ${escapeHtml(pv.model)} · ${pv.has_key ? "已配 Key" : "无 Key"}</div>
        </div>
        ${pv.name !== d.active ? `<button class="mini" data-act="${escapeHtml(pv.name)}">设为当前</button>` : ""}
      </div>`).join("") || emptyState("🤖", "还没配置任何供应商",
        "在上面的表单里选一个预设, 填入 API Key 就能用了。完全离线也可以选 Ollama 本地模型。");
    $$("[data-act]").forEach(b => b.addEventListener("click", async () => {
      await fetch("/api/providers", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ set_active: b.dataset.act }) });
      toast(`已切换到 ${b.dataset.act}`, "success", 2200);
      loadProviders(); loadProviderBadge(); refreshStatus();
    }));
  } catch (e) { /* 忽略 */ }
}

$("#p-test").addEventListener("click", async () => {
  const hint = $("#p-hint");
  hint.className = "key-hint"; hint.textContent = "测试中…";
  try {
    const r = await fetch("/api/providers/test", { method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ base_url: $("#p-base").value, api_key: $("#p-key").value,
                             model: $("#p-model").value }) });
    const d = await r.json();
    hint.className = "key-hint" + (d.ok ? "" : " err");
    hint.textContent = d.ok ? "✓ 连接成功" : "✗ " + (d.error || "失败");
    toast(d.ok ? "连接成功 ✓" : "连接失败: " + (d.error || ""), d.ok ? "success" : "error");
  } catch (e) { hint.className = "key-hint err"; hint.textContent = "✗ 网络错误"; }
});

$("#p-save").addEventListener("click", async () => {
  const hint = $("#p-hint");
  const name = $("#p-name").value.trim();
  if (!name) { hint.className = "key-hint err"; hint.textContent = "✗ 请填写供应商名称"; return; }
  try {
    const r = await fetch("/api/providers", { method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name, base_url: $("#p-base").value.trim(),
                             api_key: $("#p-key").value.trim(), model: $("#p-model").value.trim(),
                             make_active: true }) });
    const d = await r.json();
    hint.className = "key-hint" + (d.ok ? "" : " err");
    hint.textContent = d.ok ? "已保存并设为当前 ✓" : "✗ " + (d.error || "失败");
    toast(d.ok ? "已保存并设为当前 ✓" : "保存失败: " + (d.error || ""), d.ok ? "success" : "error");
    if (d.ok) { $("#p-key").value = ""; loadProviders(); loadProviderBadge(); refreshStatus(); }
  } catch (e) { hint.className = "key-hint err"; hint.textContent = "✗ 网络错误"; }
});

$("#proxy-save").addEventListener("click", async () => {
  const hint = $("#proxy-hint");
  try {
    const r = await fetch("/api/config", { method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ proxy: $("#proxy-input").value.trim() }) });
    const d = await r.json();
    hint.className = "key-hint" + (d.ok ? "" : " err");
    hint.textContent = d.ok ? "代理设置已保存 ✓ 下次请求立即生效" : "✗ 保存失败";
    toast(d.ok ? "代理设置已保存 ✓" : "代理设置保存失败", d.ok ? "success" : "error");
    if (d.ok) refreshStatus();
  } catch (e) { hint.className = "key-hint err"; hint.textContent = "✗ 网络错误"; }
});

$("#demo-load-btn").addEventListener("click", () => demoLoad());
$("#demo-clear-btn").addEventListener("click", () => demoClear());
$("#demo-toggle").addEventListener("click", () => DEMO_ACTIVE ? demoClear() : demoLoad());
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
              <th>#</th>
              <th>文件名 / 相对路径</th>
              <th>人物组</th>
              <th>实际尺寸 (有效宽高)</th>
              <th>排除 / 超限原因</th>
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

  // 按人物组展示照片卡片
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
            <label class="pipe-mini-label">人物组</label>
            <select class="pipe-group-select" data-idx="${entry.globalIndex}">${groupOptions}</select>
            <button class="mini pipe-move-up" data-idx="${entry.globalIndex}" title="在当前人物组内上移">↑</button>
            <button class="mini pipe-move-down" data-idx="${entry.globalIndex}" title="在当前人物组内下移">↓</button>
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

  // 绑定「参与本次合版」复选框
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

  // 绑定分组切换与组内顺序微调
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
            <button class="mini primary pipe-view-manifest" data-path="${escapeHtml(r.manifest_path)}">📄 查看 Manifest</button>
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
    $("#pipe-manifest-modal").hidden = false;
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
  } catch (e) {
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

  // 取消上一个进行中的排版请求，并递增请求序号，防止复选框频繁切换产生的网络竞态导致过期结果覆盖最新状态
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

    // 过期响应直接丢弃，不覆盖最新界面状态
    if (currentReqId !== PIPE_PLAN_REQ_ID) {
      return;
    }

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
    if (e.name === "AbortError") {
      // 被后续新请求打断，静默退出
      return;
    }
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
  $("#pipe-manifest-modal").hidden = false;
  await copyText(d.content);
  toast("结果清单已导出到输出目录并复制到剪贴板 📋", "success", 3600);
});

$("#pipe-modal-close").addEventListener("click", () => { $("#pipe-manifest-modal").hidden = true; });
$("#pipe-modal-copy").addEventListener("click", async () => {
  const ok = await copyText($("#pipe-modal-body").textContent || "");
  toast(ok ? "已复制到剪贴板 ✓" : "复制失败", ok ? "success" : "warn");
});

/* =====================================================================
 * 启动
 * =================================================================== */
setInterval(refreshStatus, 15000);
refreshStatus();
loadConfig();
loadProviderBadge();
loadProviders();
loadChatHistory();
loadNewModels();   // 首屏就是资讯雷达, 直接开扫, 别让甲方对着空白页等
renderPipeScanList();


