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
  const wait = addMsg("bot", "思考中…");
  $("#chat-input").value = "";
  try {
    const r = await fetch("/api/chat", { method: "POST",
      headers: { "Content-Type": "application/json" }, body: JSON.stringify({ q }) });
    const d = await r.json();
    if (d.ok) {
      wait.innerHTML = mdRender(d.answer);
      if (d.demo) toast("演示模式: 该回答来自内置问答库", "info", 2600);
    } else {
      wait.textContent = "⚠ " + (d.message || "请求失败");
      wait.className = "msg bot err";
      toast(d.message || "问答失败", "error");
    }
  } catch (e) { wait.textContent = "⚠ 网络错误"; wait.className = "msg bot err"; }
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
 * 启动
 * =================================================================== */
setInterval(refreshStatus, 15000);
refreshStatus();
loadConfig();
loadProviderBadge();
loadProviders();
loadChatHistory();
loadNewModels();   // 首屏就是资讯雷达, 直接开扫, 别让甲方对着空白页等
