let searchFilter=0,videoFilter="",leadOffset=0,leadRequest=0,radarTasks=[],previousFilters="";
function openSegment(index,platform="all",video="",pending=false,scope=0,recent=0){
  clearLeadFilters();
  videoFilter=video;searchFilter=scope;document.getElementById("filter-recent").value=String(recent);
  document.getElementById("filter-platform").value=platform;
  document.getElementById("filter-intent").value=index===1?"high":"all";
  document.getElementById("filter-status").value=pending?"pending":["all","all","reached","retained","visited"][index];
  activeLeadId=null;
  switchTab("leads");
  window.scrollTo(0,0);
}
function openVideoRadar(){
  switchTab("radar");switchRadarSub("tasks");
  document.getElementById("radar-type").value="video";
  document.getElementById("radar-platform").value="douyin";
  document.getElementById("radar-target").focus();
}
function bindDashboard(){
  function bind(node,fn,label){
    node.tabIndex=0;node.setAttribute("role","button");node.title=label;
    node.onclick=fn;
    node.onkeydown=e=>{if(e.key==="Enter"||e.key===" "){e.preventDefault();fn()}};
  }
  document.querySelectorAll(".kpi-card").forEach((el,i)=>bind(el,()=>openSegment([0,1,2,4][i]),"查看对应客户"));
  document.querySelectorAll("#funnel-box>div").forEach((el,i)=>bind(el,()=>openSegment(i),"查看该阶段客户"));
  document.querySelectorAll("#platform-status-list>div").forEach((el,i)=>bind(el,()=>openSegment(0,["douyin","xiaohongshu","kuaishou"][i]),"按平台查看客户"));
}
function taskLeads(id,segment=1){
  const t=radarTasks.find(x=>x.id===id);
  if(t?.task_type==="keyword")return openSegment(segment,"douyin","",false,id);
  if(t)openSegment(segment,"douyin",t.resolved||t.target_value);
}
async function changeWatch(id,enabled){
  try{
    await api("/api/radar/tasks/"+id+"/watch?enabled="+enabled,{method:"POST"});
    await loadRadarTasks();
    showToast(enabled?"已开启，可在任务列表查看下次检查时间":"自动扫描已关闭");
  }catch(e){showToast(e.message)}
}
function safeVideo(raw){
  try{
    const u=new URL(raw);
    if(u.protocol==="https:"&&["www.douyin.com","douyin.com","m.douyin.com","v.douyin.com"].includes(u.hostname)&&!u.port&&!u.username&&!u.password)return u.href;
  }catch{}
  return "";
}
function contactTools(l){
  if(l.demo)return '<div class="contact-panel">历史模拟评论 · 仅供演示，请勿联系。</div>';
  const url=safeVideo(l.source_video_url);
  const profile=/^[a-zA-Z0-9_-]{1,128}$/.test(l.profile_id||"")?"https://www.douyin.com/user/"+l.profile_id:"";
  return `<div class="contact-panel"><strong>人工私信</strong><p>核对昵称与原评论，在抖音内发送后再确认。复制不会改变跟进状态。</p>
    <div class="flex-row">
    ${profile?'<a class="btn btn-primary btn-sm" rel="noopener noreferrer" target="_blank" href="'+profile+'">打开用户主页</a>':""}
    ${url?'<a class="btn btn-secondary btn-sm" rel="noopener noreferrer" target="_blank" href="'+escapeHtml(url)+'">查看来源视频</a>':""}
    ${!url&&!profile?'<span>无来源链接，请在抖音核实用户身份。</span>':""}
    <button class="btn btn-secondary btn-sm" onclick="copyLeadInfo(${Number(l.id)})">复制昵称和评论</button>
    ${l.status==="pending"?'<button class="btn btn-success btn-sm" onclick="confirmContact('+Number(l.id)+')">我已发送私信</button>':""}
    </div></div>`;
}
async function copyText(text){
  try{await navigator.clipboard.writeText(text);showToast("已复制，尚未发送")}catch{window.prompt("请手动复制",text)}
}
function copyLeadInfo(id){
  const l=cachedLeads.find(x=>x.id===id);
  if(l)copyText(l.author_name+" · "+l.content);
}
async function confirmContact(id){
  if(confirm("确认已在抖音内发送私信？这将标记为已触达。"))await updateLeadStatus(id,"contacted");
}
let token = localStorage.getItem("ktv_token") || "";
let currentUser = null;
let selectedAssetIds = new Set();
let cachedLeads = [];
let activeLeadId = null;
let storePackages = [];
let trendChartInst = null;
let sceneChartInst = null;

const TAB_TITLES = {
  dashboard: "门店概览",
  radar: "线索雷达",
  leads: "客户跟进",
  dm: "私信客服",
  video: "视频工厂",
  settings: "门店设置",
};

const STATUS_LABELS = {
  pending: "待处理",
  contacted: "已私信", replied:"已回复", booked:"已预约", won:"已成交",
  wechat_added: "已加微/留资",
  visited: "已到店核销",
  invalid: "无效过滤",
};

function showToast(msg) {
  const el = document.getElementById("toast");
  el.textContent = msg;
  el.classList.remove("hidden");
  clearTimeout(window.__toastTimer);
  window.__toastTimer = setTimeout(() => el.classList.add("hidden"), 3200);
}

async function api(path, options = {}) {
  const headers = options.headers || {};
  if (token) headers["Authorization"] = `Bearer ${token}`;
  if (!(options.body instanceof FormData) && !headers["Content-Type"]) {
    headers["Content-Type"] = "application/json";
  }
  const resp = await fetch(path, { ...options, headers });
  if (resp.status === 401) {
    handleLogout();
    throw new Error("请重新登录");
  }
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) throw new Error(data.detail || "请求失败");
  return data;
}

async function handleLogin() {
  const username = document.getElementById("login-username").value.trim();
  const password = document.getElementById("login-password").value;
  try {
    const res = await api("/api/auth/login", {
      method: "POST",
      body: JSON.stringify({ username, password }),
    });
    token = res.access_token;
    localStorage.setItem("ktv_token", token);
    currentUser = res.user;
    enterApp();
  } catch (e) {
    showToast(e.message);
  }
}

function handleLogout() {
  salesBox.close();salesFeed=[];lastShown=0;document.getElementById('sales-feed').replaceChildren();
  currentBatch=null;document.getElementById("raw-box").hidden=true;document.getElementById("raw-list").replaceChildren();
  hideScreen();
  resetEdge();
  document.getElementById("edge-link").value="";
  token = "";
  currentUser = null;
  localStorage.removeItem("ktv_token");
  document.getElementById("app-view").classList.add("hidden");
  document.getElementById("login-view").classList.remove("hidden");
}

async function enterApp() {
  try {
    currentUser = await api("/api/auth/me");
    drawSales();checkSales();
    document.getElementById("login-view").classList.add("hidden");
    document.getElementById("app-view").classList.remove("hidden");
    document.getElementById("current-user-label").textContent = currentUser.display_name;
    document.getElementById("current-role-badge").textContent = currentUser.role === "admin" ? "门店管理员" : "运营员工";
    document.getElementById("user-avatar-letter").textContent = (currentUser.display_name || "U").slice(0, 1);
    switchTab("dashboard");
  } catch {
    handleLogout();
  }
}

function switchTab(tab, focusLeadId = null) {
  if(tab!=="radar")hideScreen();
  document.querySelectorAll(".nav-item").forEach((el) => {
    el.classList.toggle("active", el.dataset.tab === tab);
  });
  ["dashboard", "radar", "leads", "dm", "video", "settings"].forEach((t) => {
    document.getElementById(`tab-${t}`).classList.toggle("hidden", t !== tab);
  });
  document.getElementById("topbar-page-title").textContent = TAB_TITLES[tab] || "";

  if (tab === "dashboard") loadDashboard();
  if (tab === "radar") {
    loadRadarTasks();
    loadAccounts();
  }
  if (tab === "leads") {
    if (focusLeadId) { clearLeadFilters(); activeLeadId = focusLeadId; }
    loadLeads(focusLeadId);
  }
  if (tab === "dm") loadDMHistory();
  if (tab === "video") loadVideoStudio();
  if (tab === "settings") loadSettings();
}

/* ================= 1. Dashboard ================= */
async function loadDashboard() {
  document.getElementById("overview-date").textContent = new Date().toLocaleDateString("zh-CN",{year:"numeric",month:"long",day:"numeric",weekday:"long"});
  try {
    const s = await api("/api/dashboard/stats");
    document.getElementById("topbar-store-pill").textContent = `${s.store_name || "KTV门店"} · ${s.city || ""}`;
    document.getElementById("topbar-llm-pill").innerHTML = s.llm_connected
      ? `<span class="status-dot"></span> 大模型在线 (${escapeHtml(s.llm_model)})`
      : `<span class="status-dot" style="background:#6776d6;"></span> 内置规则引擎模式`;

    const pct = n => s.total_leads ? Number((100*n/s.total_leads).toFixed(1)) : 0;
    const highRate = pct(s.high_intent_leads);
    document.getElementById("kpi-cards").innerHTML = `
      <div class="kpi-card">
        <div class="kpi-top">
          <span class="kpi-label">累计线索</span>
          <div class="kpi-icon violet"><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="9"/><path d="M12 12 18 6"/></svg></div>
        </div>
        <div class="kpi-value">${Number(s.total_leads).toLocaleString("zh-CN")}</div>
        <div class="kpi-meta"><span>活跃雷达 ${s.active_tasks} 个</span><span style="color:#0b4bbd;">在线账号 ${s.online_accounts} 个</span></div>
      </div>
      <div class="kpi-card">
        <div class="kpi-top">
          <span class="kpi-label">高意向客户</span>
          <div class="kpi-icon pink"><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 2l3.09 6.26L22 9.27l-5 4.87 1.18 6.88L12 17.77l-6.18 3.25L7 14.14 2 9.27l6.91-1.01L12 2z"/></svg></div>
        </div>
        <div class="kpi-value" style="color:#0b4bbd;">${s.high_intent_leads}</div>
        <div class="kpi-meta"><span>A级 ${s.a_leads} · B级 ${s.b_leads}</span><span style="color:#0b4bbd;">占比 ${highRate}%</span></div>
      </div>
      <div class="kpi-card">
        <div class="kpi-top">
          <span class="kpi-label">已触达客户</span>
          <div class="kpi-icon cyan"><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/></svg></div>
        </div>
        <div class="kpi-value" style="color:#0e638f;">${s.contacted}</div>
        <div class="kpi-meta"><span>私信客服接待 ${s.dm_count} 条</span><span style="color:#0e638f;">已留资 ${s.wechat_added} 人</span></div>
      </div>
      <div class="kpi-card">
        <div class="kpi-top">
          <span class="kpi-label">到店核销</span>
          <div class="kpi-icon emerald"><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="2" y="4" width="20" height="16" rx="2"/><polygon points="10 9 15 12 10 15 10 9"/></svg></div>
        </div>
        <div class="kpi-value" style="color:#08725b;">${s.visited}</div>
        <div class="kpi-meta"><span>核销率 ${s.total_leads ? pct(s.visited)+"%" : "—"}</span><span style="color:#08725b;">视频 ${s.total_videos} 条</span></div>
      </div>
    `;

    

    const feed = document.getElementById("hot-leads-feed");
    if (!s.recent_hot_leads || !s.recent_hot_leads.length) {
      feed.innerHTML = `<div style="text-align:center;color:var(--text-muted);padding:40px 0;">近 1 小时暂无待处理的高意向评论。时间不明的评论可在「全部线索」查看。</div>`;
    } else {
      feed.innerHTML = s.recent_hot_leads
        .map(
          (l) => `
          <button type="button" class="lead-line" onclick="switchTab('leads', ${Number(l.id)})">
            <span class="monogram" aria-hidden="true">${escapeHtml(Array.from(l.author_name||"客")[0])}</span>
            <span class="lead-copy"><strong>${escapeHtml(l.author_name||"匿名客户")}</strong><small>${timeBadge(l)} ${escapeHtml(l.scene_tags||"")}</small><span>${escapeHtml(l.content)}</span></span>
            <span class="badge badge-${l.intent_level}">${l.intent_level} 级 · ${l.intent_score} 分</span>
            <span class="lead-stage">${escapeHtml(STATUS_LABELS[l.status] || l.status)}</span>
            <span class="go" aria-hidden="true">›</span>
          </button>`
        )
        .join("");
    }


    document.getElementById("funnel-box").innerHTML = [
      ["累计线索", s.total_leads, pct(s.total_leads), "#2064e7"],
      ["高意向客户", s.high_intent_leads, pct(s.high_intent_leads), "#129bb9"],
      ["已触达", s.contacted, pct(s.contacted), "#4787ef"],
      ["已留资", s.wechat_added, pct(s.wechat_added), "#6776d6"],
      ["已到店核销", s.visited, pct(s.visited), "#11947c"],
    ]
      .map(
        ([label, val, p, color]) => `
        <div style="margin-bottom:10px;">
          <div class="flex-between" style="font-size:12px;margin-bottom:4px;">
            <span style="color:var(--text-secondary);">${label}</span><strong>${Number(val).toLocaleString("zh-CN")}<span class="percent">${p}%</span></strong>
          </div>
          <div style="height:7px;background:#f3f7fe;border-radius:99px;overflow:hidden;">
            <div style="width:${p}%;height:100%;background:${color};border-radius:99px;"></div>
          </div>
        </div>`
      )
      .join("");

    document.getElementById("platform-status-list").innerHTML = s.platforms
      .map(
        (p) => `
        <div class="flex-between" style="padding:7px 0;font-size:12.5px;">
          <div class="flex-row"><strong>${escapeHtml(p.name)}</strong><span class="badge ${p.key === "douyin" ? "badge-ok" : "badge-platform"}">${escapeHtml(p.status)}</span></div>
          <span style="color:var(--text-secondary);">线索：<strong>${p.leads}</strong></span>
        </div>`
      )
      .join("");
    bindDashboard();
    if (typeof Chart !== "undefined") renderDashboardCharts(s);
    else for(const id of ["trendChart","sceneChart"]){
      const box=document.getElementById(id).parentElement;
      if(!box.querySelector("p"))box.insertAdjacentHTML("afterbegin","<p>图表未加载，请检查网络后刷新。</p>");
      document.getElementById(id).hidden=true;
    }
  } catch (e) {
    showToast(e.message);
  }
}

function renderDashboardCharts(s) {
  if(!window.Chart)return;
  if (typeof Chart === "undefined") return;
  const tCtx = document.getElementById("trendChart");
  if (trendChartInst) trendChartInst.destroy();
  trendChartInst = new Chart(tCtx, {
    type: "line",
    data: {
      labels: s.trend_7d.labels,
      datasets: [
        {
          label: "采集线索总量",
          data: s.trend_7d.total,
          borderColor: "#2064e7",
          backgroundColor: "rgba(36,104,230,0.18)",
          fill: true,
          tension: 0.35,
          borderWidth: 2,
        },
        {
          label: "A/B级高意向",
          data: s.trend_7d.high_intent,
          borderColor: "#129bb9",
          backgroundColor: "rgba(18,155,185,0.10)",
          fill: true,
          tension: 0.35,
          borderWidth: 2,
        },
      ],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      plugins: { legend: { labels: { color: "#60738e", boxWidth: 12 } } },
      scales: {
        x: { ticks: { color: "#64748b" }, grid: { color: "rgba(35,71,130,0.04)" } },
        y: { beginAtZero: true, ticks: { color: "#64748b", precision: 0 }, grid: { color: "rgba(35,71,130,0.05)" } },
      },
    },
  });

  const sCtx = document.getElementById("sceneChart");
  if (sceneChartInst) sceneChartInst.destroy();
  const labels = Object.keys(s.scene_distribution || {});
  const values = Object.values(s.scene_distribution || {});
  const hasData = values.some((v) => v > 0);
  sceneChartInst = new Chart(sCtx, {
    type: "doughnut",
    data: {
      labels: hasData ? labels : ["暂无数据"],
      datasets: [
        {
          data: hasData ? values : [1],
          backgroundColor: hasData
            ? ["#129bb9", "#2064e7", "#4787ef", "#6776d6", "#11947c", "#6366f1"]
            : ["#dfe8f6"],
          borderWidth: 0,
        },
      ],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      cutout: "66%",
      plugins: {
        legend: { position: "right", labels: { color: "#60738e", boxWidth: 10, font: { size: 11 } } },
      },
    },
  });
}

/* ================= 2. Radar & Matrix Accounts ================= */
function switchRadarSub(sub) {
  if(sub!=="browser")hideScreen();
  ["tasks", "accounts", "import", "browser"].forEach((k) => {
    document.getElementById(`radar-st-${k}`).classList.toggle("active", k === sub);
    document.getElementById(`radar-pane-${k}`).classList.toggle("hidden", k !== sub);
  });
  if (sub === "accounts") loadAccounts();
  if(sub==="browser"){edgeAction("status");loadRadarTasks()}
}

async function loadRadarTasks() {
  const tasks = await api("/api/radar/tasks");
  radarTasks=tasks;
  renderAuto(tasks);
  if(document.getElementById("run-log").open)loadHistory();
  const typeMap = { keyword: "同城关键词", account: "对标账号", video: "指定视频" };
  const platMap = { douyin: "抖音", xiaohongshu: "小红书", kuaishou: "快手" };
  document.getElementById("radar-task-tbody").innerHTML = tasks
    .map(
      (t) => `
      <tr>
        <td><span class="badge badge-platform">${platMap[t.platform] || t.platform}</span></td>
        <td>${typeMap[t.task_type] || t.task_type}</td>
        <td class="task-target"><strong>${escapeHtml(t.target_value)}</strong><div>${escapeHtml(taskResult(t)||"")}</div></td>
        <td>${escapeHtml(t.city_filter || "-")}</td>
        <td><strong>${t.total_leads}</strong></td>
        <td style="color:var(--text-muted);font-size:12px;">${t.last_run_at ? new Date(t.last_run_at+"Z").toLocaleString("zh-CN",{hour12:false}) : "尚未扫描"}</td>
        <td>
          <div class="flex-row">
            ${!t.mode&&t.platform==="douyin"&&t.task_type==="keyword"?`<button class="btn btn-primary btn-sm" onclick="startExisting(${t.id})">登录并启动搜索</button>`:`<button class="btn btn-primary btn-sm" onclick="runRadarTask(${t.id})" ${t.result==="扫描中"?"disabled":""}>立即扫描</button>`}
            ${(t.task_type==="video"||t.mode)&&t.platform==="douyin"?`<button class="btn btn-secondary btn-sm" onclick="changeWatch(${t.id},${!t.auto})">${t.auto?"暂停自动扫描":"开启自动扫描"}</button>
            <button class="btn btn-secondary btn-sm" onclick="taskLeads(${t.id})">查看高意向</button>`:""}
            <button class="btn btn-danger btn-sm" onclick="deleteRadarTask(${t.id})">删除</button>
          </div>
        </td>
      </tr>`
    )
    .join("");
}

async function createRadarTask() {
  try {
  const target = document.getElementById("radar-target").value.trim();
  if (!target) return showToast("请输入监控目标关键词或链接");
  if(document.getElementById("radar-type").value==="keyword"&&document.getElementById("radar-platform").value==="douyin"){
    openSearchPanel();
    return startAuto();
  }
  const created=await api("/api/radar/tasks", {
    method: "POST",
    body: JSON.stringify({
      platform: document.getElementById("radar-platform").value,
      task_type: document.getElementById("radar-type").value,
      target_value: target,
      city_filter: document.getElementById("radar-city").value.trim(),
    }),
  });
  document.getElementById("radar-target").value = "";
  await loadRadarTasks();
  if(document.getElementById("radar-type").value==="video")await runRadarTask(created.id);
  else showToast("监控任务创建成功");
  }catch(e){showToast(e.message)}
}

async function runRadarTask(id) {
  showToast("正在读取评论并识别意向，请稍候…");
  try {
    const res = await api(`/api/radar/tasks/${id}/run?limit=20`, { method: "POST" });
    showToast(`扫描完成 (${res.mode})：新增 ${res.collected} 条线索，其中高意向 ${res.high_intent} 条！`);
    await loadRadarTasks();
    if(res.high_intent && document.getElementById("radar-pane-browser").classList.contains("hidden"))taskLeads(id);
  } catch (e) {
    showToast(e.message);
    await loadRadarTasks().catch(()=>{});
  }
}

async function deleteRadarTask(id) {
  await api(`/api/radar/tasks/${id}`, { method: "DELETE" });
  showToast("监控任务已删除");
  loadRadarTasks();
}

async function loadAccounts() {
  const list = await api("/api/accounts");
  const box = document.getElementById("accounts-grid");
  box.innerHTML = list
    .map((a) => {
      const pct = a.daily_reply_limit ? Math.min(100, Math.round((a.today_reply_used / a.daily_reply_limit) * 100)) : 0;
      return `
      <div class="card" style="margin-bottom:0;">
        <div class="flex-between" style="margin-bottom:10px;">
          <span class="badge badge-platform">${a.account_type === "enterprise" ? "蓝V企业号" : "员工矩阵号"}</span>
          <span class="badge ${a.status === "online" ? "badge-ok" : "badge-B"}">${a.status === "online" ? "正常在线" : "风控冷却中"}</span>
        </div>
        <div style="font-size:15px;font-weight:700;margin-bottom:4px;">${escapeHtml(a.account_name)}</div>
        <div style="font-size:12px;color:var(--text-muted);margin-bottom:12px;">同城 POI：${escapeHtml(a.city_poi || "未绑定")}</div>
        <div class="flex-between" style="font-size:12px;margin-bottom:5px;">
          <span style="color:var(--text-secondary);">今日安全触达配额</span>
          <strong>${a.today_reply_used} / ${a.daily_reply_limit}</strong>
        </div>
        <div style="height:6px;background:#f3f7fe;border-radius:99px;overflow:hidden;margin-bottom:12px;">
          <div style="width:${pct}%;height:100%;background:${pct > 80 ? "#f43f5e" : "#11947c"};"></div>
        </div>
        <div class="flex-between">
          <button class="btn btn-secondary btn-sm" onclick="toggleAccountStatus(${a.id}, '${a.status === "online" ? "cooling" : "online"}')">${a.status === "online" ? "切为冷却" : "恢复在线"}</button>
          <button class="btn btn-danger btn-sm" onclick="deleteAccount(${a.id})">移除</button>
        </div>
      </div>`;
    })
    .join("");
}

async function createSocialAccount() {
  const name = document.getElementById("acc-name").value.trim();
  if (!name) return showToast("请输入账号名称");
  await api("/api/accounts", {
    method: "POST",
    body: JSON.stringify({
      platform: document.getElementById("acc-platform").value,
      account_type: document.getElementById("acc-type").value,
      account_name: name,
      city_poi: document.getElementById("acc-poi").value.trim(),
      daily_reply_limit: parseInt(document.getElementById("acc-limit").value || "40", 10),
    }),
  });
  document.getElementById("acc-name").value = "";
  showToast("矩阵账号添加成功");
  loadAccounts();
}

async function toggleAccountStatus(id, status) {
  await api(`/api/accounts/${id}`, { method: "PATCH", body: JSON.stringify({ status }) });
  loadAccounts();
}

async function deleteAccount(id) {
  await api(`/api/accounts/${id}`, { method: "DELETE" });
  loadAccounts();
}

async function batchImportLeads() {
  const raw = document.getElementById("import-text").value.trim();
  if (!raw) return showToast("请先粘贴评论内容");
  const items = raw
    .split("\n")
    .map((l) => l.trim())
    .filter(Boolean)
    .map((line) => {
      const parts = line.split("|");
      return parts.length >= 2
        ? { author_name: parts[0].trim(), content: parts.slice(1).join("|").trim() }
        : { author_name: "抖音同城用户", content: line };
    });
  const source=document.getElementById("import-url").value.trim();
  if(source&&!safeVideo(source))return showToast("请填写有效的抖音视频链接");
  items.forEach(item=>item.source_video_url=source);
  showToast("正在分析导入的评论...");
  const res = await api("/api/leads/import", { method: "POST", body: JSON.stringify({ items }) });
  document.getElementById("import-text").value = "";
  showToast(`成功导入并分析 ${res.imported} 条线索！`);
  openSegment(1,"douyin",source);
}

/* ================= 3. Split-Pane CRM ================= */
async function loadLeads(focus=null) {
  const params = new URLSearchParams({
    platform: document.getElementById("filter-platform").value,
    intent_level: document.getElementById("filter-intent").value,
    status: document.getElementById("filter-status").value,
    q: document.getElementById("filter-q").value.trim(),
  });
  const recent=document.getElementById("filter-recent").value;
  if(recent!=="0")params.set("recent",recent);
  if(searchFilter)params.set("search_task",searchFilter);
  if(videoFilter)params.set("video",videoFilter);
  if(Number.isInteger(focus)&&focus>0)params.set("focus",focus);
  if(previousFilters!==params.toString())leadOffset=0;
  previousFilters=params.toString();
  const request=++leadRequest;
  params.set("offset",leadOffset);
  const data=await api(`/api/leads?${params.toString()}`);
  if(request!==leadRequest)return;
  cachedLeads=data;
  document.getElementById("scope-label").textContent=searchFilter?"关键词 · "+(radarTasks.find(x=>x.id===searchFilter)?.target_value||"") : videoFilter?"当前视频 · "+videoFilter:"";
  document.getElementById("lead-pages").innerHTML=params.has("focus")?'<button class="btn btn-secondary btn-sm" onclick="loadLeads()">全部客户</button>':leadOffset||data.length===200?`<button class="btn btn-sm btn-secondary" ${leadOffset?"":"disabled"} onclick="leadOffset-=200;loadLeads()">上一页</button>第 ${leadOffset/200+1} 页<button class="btn btn-sm btn-secondary" ${data.length===200?"":"disabled"} onclick="leadOffset+=200;loadLeads()">下一页</button>`:"";
  document.getElementById("crm-list-count").textContent = `客户线索 · ${cachedLeads.length} 条　${recent==="0"?"按意向分排序":"按评论时间倒序"}`;

  const listEl = document.getElementById("crm-list-items");
  if (!cachedLeads.length) {
    listEl.innerHTML = `<div style="text-align:center;color:var(--text-muted);padding:40px 10px;">暂无符合条件的线索</div>`;
    document.getElementById("crm-detail-panel").innerHTML = `<div style="text-align:center;color:var(--text-muted);padding:120px 20px;">未标明发布时间的评论不进入近期列表，请切换「全部时间」查看。</div>`;
    return;
  }

  if (!activeLeadId || !cachedLeads.some((l) => l.id === activeLeadId)) {
    activeLeadId = cachedLeads[0].id;
  }

  listEl.innerHTML = cachedLeads
    .map(
      (l) => `
      <div role="button" tabindex="0" class="crm-row level-${l.intent_level} ${l.id === activeLeadId ? "active" : ""}" onclick="selectLead(${l.id})">
        <div class="flex-between" style="margin-bottom:5px;">
          <div class="flex-row">
            <span class="badge badge-${l.intent_level}">${l.intent_level}级 · ${l.intent_score}分</span>
            ${timeBadge(l)}<strong style="font-size:13px;">${l.demo?"[模拟] ":""}${escapeHtml(l.author_name)}</strong>
          </div>
          <span style="font-size:11px;color:var(--cyan);">${STATUS_LABELS[l.status] || l.status}</span>
        </div>
        <div style="font-size:12.5px;color:var(--text-secondary);display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden;">${escapeHtml(l.content)}</div>
        <div class="flex-between" style="margin-top:6px;font-size:11px;color:var(--text-muted);">
          <span>${escapeHtml(l.scene_tags || "一般咨询")}</span>
          <span>${escapeHtml(l.assignee_name || "待认领")}</span>
        </div>
      </div>`
    )
    .join("");

  renderLeadDetail();
}

function selectLead(id) {
  activeLeadId = id;
  document.querySelectorAll('#crm-list-items .crm-row').forEach((row,i)=>row.classList.toggle('active',cachedLeads[i].id===id));
  renderLeadDetail();
  if(matchMedia('(max-width: 1180px)').matches)document.getElementById('crm-detail-panel').scrollIntoView({block:'start'});
}

function renderLeadDetail() {
  const l = cachedLeads.find((x) => x.id === activeLeadId);
  const panel = document.getElementById("crm-detail-panel");
  if (!l) return;

  queueMicrotask(()=>{const el=panel.querySelector('#journey');if(el&&activeLeadId===l.id)loadJourney(l.id,el)});
  const steps = ["pending","contacted","replied","booked","won","invalid"];
  panel.innerHTML = `
    <div class="flex-between" style="padding-bottom:14px;border-bottom:1px solid var(--border-subtle);">
      <div>
        <div class="flex-row" style="margin-bottom:4px;">
          <span class="badge badge-${l.intent_level}">${l.intent_level}级意向 · ${l.intent_score}分</span>
          <span class="badge badge-platform">${l.platform}</span>
          <h3 style="font-size:18px;font-weight:700;">${escapeHtml(l.author_name)}</h3>${timeBadge(l)}
        </div>
        <div style="font-size:12px;color:var(--text-muted);">来源视频：${escapeHtml(l.source_video_title || "抖音同城")}</div>
      </div>
      <div class="flex-row">
        <span style="font-size:12.5px;color:var(--text-secondary);">跟进人：<strong>${escapeHtml(l.assignee_name || "未认领")}</strong></span>
        <button class="btn btn-secondary btn-sm" onclick="claimLead(${l.id})">我来认领</button>
      </div>
    </div>

    ${l.platform==="douyin"?contactTools(l):""}
    <div class="pipeline-stepper">
      ${steps
        .map(
          (st) => `<button type="button" class="step-chip ${l.status === st ? "active" : ""}" onclick="updateLeadStatus(${l.id}, '${st}')">${STATUS_LABELS[st]}</button>`
        )
        .join("")}
    </div>

    <div style="font-size:12px;color:var(--text-muted);margin-bottom:4px;">客户原评论 / 咨询内容</div>
    ${l.matched_terms?.length?'<p class="rule-title">命中评论词 · '+escapeHtml(l.matched_terms.join("、"))+'</p>':""}
    <details class="extra-stage"><summary>其他阶段</summary><div class="flex-row">
    <button class="btn btn-sm btn-secondary" onclick="updateLeadStatus(${l.id},'wechat_added')">已加微/留资</button>
    <button class="btn btn-sm btn-secondary" onclick="updateLeadStatus(${l.id},'visited')">已到店核销</button></div></details>
    <details id="journey"><summary>跟进记录</summary></details>
    <div class="quote-box" style="font-size:14.5px;">${escapeHtml(l.content)}</div>

    <div style="background:rgba(36,104,230,0.1);border:1px solid rgba(36,104,230,0.25);border-radius:10px;padding:11px 14px;margin-bottom:16px;font-size:12.5px;">
      <strong style="color:#0b4bbd;">AI 意图诊断：</strong>${escapeHtml(l.ai_reason)}
      ${l.extracted_needs ? `<span style="color:var(--text-secondary);"> ｜ 需求提炼：${escapeHtml(l.extracted_needs)}</span>` : ""}
    </div>

    <div class="flex-between" style="margin-bottom:8px;">
      <strong style="font-size:13.5px;">回复草稿 · 发送前请核对</strong>
      <button class="btn btn-secondary btn-sm" onclick="regenReplies(${l.id})">重新生成 3 套话术</button>
    </div>

    <div class="reply-grid">
      ${
        l.suggested_replies && l.suggested_replies.length
          ? l.suggested_replies
              .map(
                (r) => `
              <div class="reply-card">
                <div>
                  <div style="font-size:12px;font-weight:700;color:#0b4bbd;margin-bottom:6px;">${escapeHtml(r.style)}</div>
                  <div style="font-size:13px;color:var(--text-primary);">${escapeHtml(r.text)}</div>
                </div>
                <button class="btn btn-success btn-sm" style="width:100%;" onclick="copyText(this.closest('.reply-card').firstElementChild.lastElementChild.textContent)">复制回复</button>
              </div>`
              )
              .join("")
          : `<div style="grid-column:1/-1;color:var(--text-muted);font-size:12.5px;">暂无回复草稿，可点击右上角重新生成。</div>`
      }
    </div>

    <div style="margin-top:16px;padding-top:14px;border-top:1px solid var(--border-subtle);">
      <label style="display:block;font-size:12px;color:var(--text-secondary);margin-bottom:6px;">跟进备注（订房人数、预计到店时间、微信备注）</label>
      <div class="flex-row">
        <input id="detail-note-input" style="flex:1;" value="${escapeHtml(l.follow_up_notes || "")}" placeholder="例如：已私信发生日券，客户加微预订周六晚8点中包" />
        <button class="btn btn-primary btn-sm" onclick="saveLeadNote(${l.id})">保存备注</button>
      </div>
    </div>
  `;
}

async function claimLead(id) {
  await api(`/api/leads/${id}/claim`, { method: "POST" });
  showToast("认领成功，其他员工将看到你正在跟进");
  await loadLeads(new URLSearchParams(previousFilters).has("focus")?id:null);
}

async function updateLeadStatus(id, status) {
  await api(`/api/leads/${id}`, { method: "PATCH", body: JSON.stringify({ status }) });
  showToast(`已切换状态为【${STATUS_LABELS[status]}】`);
  await loadLeads(new URLSearchParams(previousFilters).has("focus")?id:null);
}

async function saveLeadNote(id) {
  const note = document.getElementById("detail-note-input").value;
  await api(`/api/leads/${id}`, { method: "PATCH", body: JSON.stringify({ follow_up_notes: note }) });
  showToast("跟进备注已保存");
  await loadLeads(new URLSearchParams(previousFilters).has("focus")?id:null);
}

async function regenReplies(id) {
  showToast("AI 正在结合门店知识库重写 3 种风格话术...");
  await api(`/api/leads/${id}/regenerate-replies`, { method: "POST" });
  showToast("新话术已生成");
  loadLeads();
}

async function exportLeadsCSV() {
  const resp = await fetch("/api/leads/export", { headers: { Authorization: `Bearer ${token}` } });
  const blob = await resp.blob();
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = "ktv_leads_export.csv";
  a.click();
  URL.revokeObjectURL(url);
  showToast("已导出 Excel (CSV) 客户线索表");
}

/* ================= 4. DM Auto-Reply ================= */
async function loadDMHistory() {
  const msgs = await api("/api/dm/history");
  const box = document.getElementById("dm-chat-box");
  if (!msgs.length) {
    box.innerHTML = `<div style="color:var(--text-muted);text-align:center;margin-top:140px;">点击下方快捷提问或输入客户私信，测试 AI 客服自动接待效果</div>`;
    return;
  }
  box.innerHTML = msgs
    .map(
      (m) => `
      <div class="chat-msg ${m.direction}">
        <span style="font-size:11px;color:var(--text-muted);margin-bottom:4px;">${escapeHtml(m.user_name)}</span>
        <div class="chat-bubble">${escapeHtml(m.content)}</div>
      </div>`
    )
    .join("");
  box.scrollTop = box.scrollHeight;
}

function quickDM(text) {
  document.getElementById("dm-input").value = text;
  sendSimulatedDM();
}

async function sendSimulatedDM() {
  const input = document.getElementById("dm-input");
  const message = input.value.trim();
  if (!message) return;
  input.value = "";
  await api("/api/dm/simulate", {
    method: "POST",
    body: JSON.stringify({ user_name: "抖音潜在客户", message }),
  });
  loadDMHistory();
}

/* ================= 5. AI Video Studio ================= */
function switchVideoSub(sub) {
  ["script", "remix", "aigen", "gallery"].forEach((k) => {
    document.getElementById(`vid-st-${k}`).classList.toggle("active", k === sub);
    document.getElementById(`vid-pane-${k}`).classList.toggle("hidden", k !== sub);
  });
}

function applyScriptTemplate(scene, notes) {
  document.getElementById("vid-scene").value = scene;
  document.getElementById("vid-notes").value = notes;
  showToast(`已套用【${scene}】爆款模板，点击生成即可`);
}

async function loadVideoStudio() {
  const st = await api("/api/video/status");
  const badge = document.getElementById("ffmpeg-status-badge");
  badge.textContent = st.ffmpeg_available ? "FFmpeg 渲染引擎就绪" : "本地未装 FFmpeg（Docker服务器自动启用）";

  const assets = await api("/api/video/assets");
  document.getElementById("asset-list").innerHTML = assets.length
    ? assets
        .map(
          (a) => `
        <div class="asset-tile ${selectedAssetIds.has(a.id) ? "selected" : ""}" onclick="toggleAsset(${a.id})">
          <div class="asset-thumb">
            ${
              a.media_type === "image"
                ? `<img src="${a.file_url}" alt="" />`
                : `<video src="${a.file_url}" muted></video>`
            }
          </div>
          <div style="padding:8px;">
            <div style="font-size:12px;font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">${escapeHtml(a.filename)}</div>
            <div class="flex-between" style="margin-top:4px;">
              <span style="font-size:11px;color:var(--text-muted);">${escapeHtml(a.tags)}</span>
              <button class="btn btn-danger btn-sm" style="padding:2px 6px;font-size:11px;" onclick="event.stopPropagation();deleteAsset(${a.id})">删</button>
            </div>
          </div>
        </div>`
        )
        .join("")
    : `<div style="grid-column:1/-1;font-size:12.5px;color:var(--text-muted);padding:20px 0;">暂未上传门店实拍视频或图片素材</div>`;

  const tasks = await api("/api/video/tasks");
  document.getElementById("video-tasks-list").innerHTML = tasks.length
    ? tasks
        .map(
          (t) => `
        <div class="card">
          <div class="flex-between" style="margin-bottom:10px;">
            <div class="flex-row">
              <span class="badge badge-platform">${t.mode}</span>
              <strong>${escapeHtml(t.title)}</strong>
              <span class="badge ${t.status === "completed" ? "badge-ok" : "badge-B"}">${t.status}</span>
            </div>
            <button class="btn btn-danger btn-sm" onclick="deleteVideoTask(${t.id})">删除</button>
          </div>
          ${t.script_text ? `<div class="quote-box"><strong>口播文案：</strong>${escapeHtml(t.script_text)}</div>` : ""}
          ${t.captions_tags ? `<div style="font-size:12px;color:var(--brand-cyan);margin-bottom:8px;">${escapeHtml(t.captions_tags)}</div>` : ""}
          ${
            t.storyboard && t.storyboard.length
              ? `<div style="font-size:12.5px;color:var(--text-secondary);margin-bottom:8px;">
                  ${t.storyboard.map((s) => `<div style="margin-bottom:4px;">• <strong>${escapeHtml(s.sec)}</strong> [${escapeHtml(s.visual)}] → ${escapeHtml(s.voiceover)}</div>`).join("")}
                 </div>`
              : ""
          }
          ${t.output_url ? `<video controls src="${t.output_url}" style="max-height:280px;border-radius:10px;margin-top:8px;"></video>` : ""}
          ${t.error_msg ? `<div style="font-size:12px;color:#915000;margin-top:6px;">${escapeHtml(t.error_msg)}</div>` : ""}
        </div>`
        )
        .join("")
    : `<div class="card" style="text-align:center;color:var(--text-muted);padding:40px;">暂无视频产出记录</div>`;
}

function toggleAsset(id) {
  if (selectedAssetIds.has(id)) selectedAssetIds.delete(id);
  else selectedAssetIds.add(id);
  loadVideoStudio();
}

async function uploadAsset() {
  const fileInput = document.getElementById("asset-file");
  if (!fileInput.files.length) return showToast("请选择视频或图片文件");
  const fd = new FormData();
  fd.append("file", fileInput.files[0]);
  fd.append("tags", document.getElementById("asset-tags").value || "包厢实拍");
  await api("/api/video/assets/upload", { method: "POST", body: fd });
  fileInput.value = "";
  showToast("门店实拍素材上传成功");
  loadVideoStudio();
}

async function deleteAsset(id) {
  await api(`/api/video/assets/${id}`, { method: "DELETE" });
  selectedAssetIds.delete(id);
  loadVideoStudio();
}

async function generateScript() {
  showToast("AI 编导正在生成高完播脚本与分镜...");
  const res = await api("/api/video/scripts/generate", {
    method: "POST",
    body: JSON.stringify({
      scene: document.getElementById("vid-scene").value,
      target_platform: document.getElementById("vid-platform").value,
      extra_notes: document.getElementById("vid-notes").value,
    }),
  });
  document.getElementById("remix-title").value = res.title;
  document.getElementById("remix-script").value = res.script_text;
  showToast("脚本已生成并入库，已自动填入「实拍混剪」配音区！");
  await loadVideoStudio();
  switchVideoSub("gallery");
}

async function createRemixTask() {
  const res = await api("/api/video/tasks/remix", {
    method: "POST",
    body: JSON.stringify({
      title: document.getElementById("remix-title").value || "KTV实拍混剪",
      script_text: document.getElementById("remix-script").value,
      asset_ids: Array.from(selectedAssetIds),
    }),
  });
  showToast(res.status === "completed" ? "混剪完成！" : res.error_msg || "混剪失败");
  await loadVideoStudio();
  switchVideoSub("gallery");
}

async function createAIGenTask() {
  const prompt = document.getElementById("aigen-prompt").value.trim();
  if (!prompt) return showToast("请输入画面提示词");
  const res = await api("/api/video/tasks/ai-gen", {
    method: "POST",
    body: JSON.stringify({ title: document.getElementById("aigen-title").value || "AI氛围片头", prompt }),
  });
  showToast(res.error_msg || "任务已提交");
  await loadVideoStudio();
  switchVideoSub("gallery");
}

async function deleteVideoTask(id) {
  await api(`/api/video/tasks/${id}`, { method: "DELETE" });
  loadVideoStudio();
}

/* ================= 6. Settings & Visual Package Editor ================= */
async function loadSettings() {
  const s = await api("/api/store");
  document.getElementById("st-name").value = s.store_name || "";
  document.getElementById("st-city").value = s.city || "";
  document.getElementById("st-district").value = s.district || "";
  document.getElementById("st-address").value = s.address || "";
  document.getElementById("st-phone").value = s.phone || "";
  document.getElementById("st-hours").value = s.business_hours || "";
  document.getElementById("st-highlights").value = s.highlights || "";
  document.getElementById("st-forbidden").value = s.forbidden_words || "";
  document.getElementById("st-llm-key").value = s.llm_api_key || "";
  document.getElementById("st-llm-url").value = s.llm_base_url || "";
  document.getElementById("st-llm-model").value = s.llm_model || "";
  document.getElementById("st-kling-key").value = s.kling_api_key || "";
  document.getElementById("st-dy-url").value = s.douyin_collector_url || "";
  document.getElementById("st-dy-token").value = s.douyin_collector_token || "";

  try {
    storePackages = JSON.parse(s.packages_json || "[]");
  } catch {
    storePackages = [];
  }
  renderPackagesEditor();

  const users = await api("/api/auth/users");
  document.getElementById("users-tbody").innerHTML = users
    .map(
      (u) => `
      <tr>
        <td>${escapeHtml(u.username)}</td>
        <td>${escapeHtml(u.display_name)}</td>
        <td>${u.role === "admin" ? "管理员" : "员工"}</td>
        <td><span class="badge ${u.is_active ? "badge-ok" : "badge-C"}">${u.is_active ? "启用" : "停用"}</span></td>
        <td>${currentUser.role === "admin" && u.id !== currentUser.id ? `<button class="btn btn-secondary btn-sm" onclick="toggleStaff(${u.id})">切换状态</button>` : "-"}</td>
      </tr>`
    )
    .join("");
}

function renderPackagesEditor() {
  const el = document.getElementById("packages-editor");
  el.innerHTML = storePackages
    .map(
      (p, idx) => `
      <div class="flex-row" style="margin-bottom:8px;">
        <input value="${escapeHtml(p.name || "")}" placeholder="套餐名" style="flex:1.2;" onchange="storePackages[${idx}].name=this.value" />
        <input value="${escapeHtml(p.price || "")}" placeholder="价格(如198元/4h)" style="flex:0.9;" onchange="storePackages[${idx}].price=this.value" />
        <input value="${escapeHtml(p.detail || "")}" placeholder="包含内容" style="flex:1.8;" onchange="storePackages[${idx}].detail=this.value" />
        <button class="btn btn-danger btn-sm" onclick="removePackageRow(${idx})">删</button>
      </div>`
    )
    .join("");
}

function addPackageRow() {
  storePackages.push({ name: "新包厢套餐", price: "298元/4小时", detail: "含果盘+酒水" });
  renderPackagesEditor();
}

function removePackageRow(idx) {
  storePackages.splice(idx, 1);
  renderPackagesEditor();
}

async function saveStoreSettings() {
  try {
    await api("/api/store", {
      method: "PUT",
      body: JSON.stringify({
        store_name: document.getElementById("st-name").value,
        city: document.getElementById("st-city").value,
        district: document.getElementById("st-district").value,
        address: document.getElementById("st-address").value,
        phone: document.getElementById("st-phone").value,
        business_hours: document.getElementById("st-hours").value,
        highlights: document.getElementById("st-highlights").value,
        forbidden_words: document.getElementById("st-forbidden").value,
        packages_json: JSON.stringify(storePackages),
        llm_api_key: document.getElementById("st-llm-key").value,
        llm_base_url: document.getElementById("st-llm-url").value,
        llm_model: document.getElementById("st-llm-model").value,
        kling_api_key: document.getElementById("st-kling-key").value,
        douyin_collector_url: document.getElementById("st-dy-url").value,
        douyin_collector_token: document.getElementById("st-dy-token").value,
      }),
    });
    showToast("门店设置已保存并立即生效！");
  } catch (e) {
    showToast("保存失败：" + e.message);
  }
}

async function testLLM() {
  showToast("正在检测大模型连通性...");
  const res = await api("/api/store/test-llm", { method: "POST" });
  showToast(res.message);
}

async function createStaffUser() {
  try {
    await api("/api/auth/users", {
      method: "POST",
      body: JSON.stringify({
        username: document.getElementById("new-user-name").value,
        display_name: document.getElementById("new-user-display").value,
        password: document.getElementById("new-user-pass").value,
        role: "staff",
      }),
    });
    document.getElementById("new-user-name").value = "";
    document.getElementById("new-user-display").value = "";
    document.getElementById("new-user-pass").value = "";
    showToast("员工账号创建成功");
    loadSettings();
  } catch (e) {
    showToast(e.message);
  }
}

async function toggleStaff(id) {
  await api(`/api/auth/users/${id}/toggle`, { method: "PATCH" });
  loadSettings();
}

function escapeHtml(str) {
  return String(str || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}



function togglePassword(){
  const field=document.getElementById('login-password'), button=document.getElementById('reveal');
  const visible=field.type==='password';
  field.type=visible?'text':'password';
  button.textContent=visible?'隐藏':'显示';
}
function clearLeadFilters(){
  document.getElementById("filter-recent").value="0";
  searchFilter=0;videoFilter="";leadOffset=0;
  for(const key of ['platform','intent','status','q'])document.getElementById('filter-'+key).value=key==='q'?'':'all';
}
document.addEventListener('keydown',event=>{
  if(event.target.matches('.nav-item,.crm-row')&&['Enter',' '].includes(event.key)){
    event.preventDefault();
    event.target.click();
  }
});

setInterval(()=>{
  if(token&&!document.hidden&&!document.getElementById('tab-radar').classList.contains('hidden')&&!document.querySelector('#auto-list select:focus'))loadRadarTasks().catch(()=>{});
},30000);

let edgeData=null,edgeBusy=false;
const edgeEl=id=>document.getElementById('edge-'+id);
function resetEdge(){
  edgeData=null;
  edgeEl('preview').textContent='暂无预览，打开作品后点击读取。';
  edgeEl('save').hidden=edgeEl('results').hidden=true;
  edgeEl('all').checked=false;
  edgeEl('state').textContent='尚未连接';
  edgeEl('info').textContent='已释放浏览器，定时任务仍会运行。';
}
function edgeSelection(){
  const list=[...edgeEl('preview').querySelectorAll('input')];
  const items=list.flatMap((box,i)=>box.checked?[edgeData.items[i]]:[]);
  edgeEl('all').checked=items.length===list.length&&list.length>0;
  edgeEl('all').indeterminate=items.length>0&&items.length<list.length;
  edgeEl('submit').textContent='分析并导入选中评论（'+items.length+'）';
  edgeEl('submit').disabled=!items.length;
  return items;
}
edgeEl('all').onchange=()=>{
  edgeEl('preview').querySelectorAll('input').forEach(box=>box.checked=edgeEl('all').checked);
  edgeSelection();
};
async function edgeAction(action){
  if(edgeBusy)return;
  if(currentUser?.role!=='admin'||!['127.0.0.1','localhost','[::1]'].includes(location.hostname)){
    edgeEl('info').textContent='请通过本机安全入口使用管理员账号访问';
    return;
  }
  const save=action==='save';
  if(save&&!edgeData)return;
  const payload=action==="search"?{text:edgeEl("link").value.trim()}:save?{url:edgeData.url,items:edgeSelection()}:{text:document.getElementById("auto-kind").value==="keyword"?"":edgeEl("link").value.trim()};
  if(save&&!payload.items.length)return;
  if(action==='read'||action==='open')resetEdge();
  edgeBusy=true;
  const pane=document.getElementById('radar-pane-browser');
  pane.setAttribute('aria-busy','true');
  edgeEl('info').textContent=save?'正在去重并分析意向…':'正在连接浏览器…';
  try{
    const result=await api('/api/collector/'+(save?'import':'window/'+action),{method:'POST',body:JSON.stringify(payload)});
    if(!token)return;
    if(save){
      edgeEl('info').textContent='新增 '+result.collected+' 条，其中高意向 '+result.high_intent+' 条。重复评论已跳过。';
      edgeEl('save').hidden=true;
      edgeEl('results').hidden=false;
      edgeEl('preview').textContent='导入完成，可继续读取其他作品。';
      return;
    }
    if(!result.open){hideScreen();resetEdge();edgeEl('info').textContent='内置浏览器尚未启动。可点击打开，或等待后台任务启动。';return}
    edgeEl('state').textContent='内置 Chrome 已连接';
    if(['view','open','search'].includes(action))showScreen();
    edgeEl('info').textContent=result.hint||result.title||'可打开作品预览评论。收起画面后定时任务仍会运行。';
    if(result.items){
      edgeData=result;
      edgeEl('preview').replaceChildren();
      result.items.forEach(row=>{
        const label=document.createElement('label'),check=document.createElement('input'),name=document.createElement('strong'),body=document.createElement('span');
        check.type='checkbox';check.onchange=edgeSelection;
        name.textContent=row.author_name;body.textContent=row.content+(row.time_label?" · "+row.time_label:"");
        label.append(check,name,body);edgeEl('preview').append(label);
      });
      edgeEl('save').hidden=false;
      edgeSelection();
    }
  }catch(e){edgeEl('info').textContent=e.message}
  finally{pane.removeAttribute('aria-busy');edgeBusy=false;if(!screenBox.hidden)refreshScreen()}
}

async function startAuto(){
  const button=document.getElementById('auto-start'),mode=document.getElementById('auto-mode').value;
  const text=edgeEl('link').value.trim();
  const kind=text.includes('douyin.com/')?'video':document.getElementById('auto-kind').value;
  if(!text){edgeEl('link').focus();edgeEl('info').textContent='请输入搜索关键词或作品链接';return}
  button.disabled=true;
  edgeEl('info').textContent='正在准备自动采集…';
  try{
    await api('/api/collector/auto',{method:'POST',body:JSON.stringify({text,mode,kind,terms:document.getElementById("comment-terms").value.trim()})});
    await loadRadarTasks();
    edgeEl('info').textContent=mode==='browser'?'任务已开启。请在下方内置浏览器确认登录，随后自动读取，无需手动导入。':'已安排通过授权采集服务自动读取。';
    if(mode==='browser'){edgeEl('state').textContent='内置 Chrome 已连接';showScreen()}
  }catch(e){edgeEl('info').textContent=e.message}
  finally{button.disabled=false}
}
function needsVerification(t){
  return t.mode==='browser'&&!t.auto&&/验证|登录|扫码/.test(t.result||'');
}
function taskResult(t){
  return needsVerification(t)?'请打开内置浏览器完成登录或验证，再点击恢复':t.result;
}
function renderAuto(tasks){
  const rows=tasks.filter(t=>t.mode);
  const waiting=rows.filter(needsVerification).length;
  const active=rows.filter(t=>t.auto).length;
  const summary=document.getElementById('watch-summary');
  summary.hidden=!rows.length;
  summary.classList.toggle('attention',waiting>0);
  summary.textContent='已开启 '+active+' 项 · 待验证 '+waiting+' 项 · 手动暂停 '+(rows.length-active-waiting)+' 项';
  if(waiting)summary.textContent+='。请在内置浏览器完成验证，然后恢复对应任务。';
  const el=document.getElementById('auto-list');
  el.innerHTML=rows.sort((a,b)=>Number(needsVerification(b))-Number(needsVerification(a))).map(t=>`<div class="auto-row" id="watch-${t.id}">
    <div><span class="badge badge-platform">${t.mode==='browser'?'Google Chrome':'授权 API'}</span>
    <strong>${t.task_type==="keyword"?"关键词 · ":"作品 · "}${escapeHtml(t.target_value)}</strong>
    <p>评论筛选 · ${escapeHtml(t.terms||"不限关键词")}</p>
    <p>${escapeHtml(taskResult(t)||'已暂停')} · 累计 ${t.total_leads} 条</p>
    <small>${needsVerification(t)?'等待验证':t.result==='扫描中'?'正在读取评论':t.auto?'下次检查 '+new Date(t.next_run).toLocaleString('zh-CN',{hour12:false}):'已暂停'}</small></div>
    <div class="flex-row">
    <label class="period">每 <select aria-label="检测间隔" onchange="savePeriod(${t.id},this)">${[5,10,15,30,60].map(v=>'<option value="'+v+'" '+(t.minutes===v?'selected':'')+'>'+v+' 分钟</option>').join('')}</select></label>
    ${t.mode==='browser'?'<button class="btn btn-secondary btn-sm" onclick="edgeAction(&quot;view&quot;)">查看浏览器</button>':''}
    <button class="btn btn-secondary btn-sm" onclick="runRadarTask(${t.id})" ${t.result==="扫描中"?"disabled":""}>立即扫描</button>
    <button class="btn btn-secondary btn-sm" onclick="editRule(${t.id})">编辑筛选</button>
    <button class="btn btn-secondary btn-sm" onclick="changeWatch(${t.id},${!t.auto})">${t.auto?'暂停':'恢复'}</button>
    <button class="btn btn-primary btn-sm" onclick="openBatch(${t.id})">评论原文</button>
    <button class="btn btn-secondary btn-sm" onclick="taskLeads(${t.id},0)">已入库线索</button>
    <button class="btn btn-primary btn-sm" onclick="recentTask(${t.id})">近 1 小时待跟进</button>
    <button class="btn btn-primary btn-sm" onclick="taskLeads(${t.id})">查看高意向</button></div>
    </div>`).join('')||'输入关键词或作品链接并开启后，任务会显示在这里。';
}

function chooseKind(kind,value){
  document.getElementById("auto-kind").value=kind;
  edgeEl("link").placeholder=kind==="keyword"?"例如 天津 KTV":"粘贴视频或图文作品链接";
  edgeEl("link").value=value??(kind==="keyword"?"KTV":"");
}
function openSearchPanel(){
  const text=document.getElementById("radar-target").value.trim();
  switchTab("radar");
  if(text)chooseKind(text.includes("douyin.com/")?"video":"keyword",text);
  switchRadarSub("browser");
}

function startExisting(id){
  const t=radarTasks.find(x=>x.id===id);
  if(!t)return;
  chooseKind('keyword',t.target_value);
  document.getElementById('auto-mode').value='browser';
  switchRadarSub('browser');
  startAuto();
}
function recentTask(id){
  const t=radarTasks.find(x=>x.id===id);
  if(t)openSegment(1,'douyin',t.task_type==='keyword'?'':t.resolved||t.target_value,true,t.task_type==='keyword'?id:0,60);
}
function timeBadge(l){
  if(!l.commented_at)return l.source_type==='dm'?'':'<small>评论时间未知</small>';
  const dt=new Date(l.commented_at),m=Math.max(0,Math.floor((Date.now()-dt)/60000));
  const text=m<1?'刚刚':m<60?m+' 分钟前':m<1440?Math.floor(m/60)+' 小时前':dt.toLocaleDateString('zh-CN');
  return '<span class="badge '+(m<15?'badge-ok':'badge-platform')+'" title="'+dt.toLocaleString('zh-CN')+'">'+text+'</span>';
}
setInterval(()=>{
  if(!token||document.hidden)return;
  if(!document.getElementById('tab-dashboard').classList.contains('hidden'))loadDashboard();
  if(!document.getElementById('tab-leads').classList.contains('hidden')&&document.getElementById('filter-recent').value!=='0'){
    const note=document.getElementById('detail-note-input');
    if(!note||(!note.matches(':focus')&&note.value===note.defaultValue))loadLeads().catch(()=>{});
  }
},60000);

function editRule(id){
  const task=radarTasks.find(t=>t.id===id);
  if(!task)return;
  switchRadarSub('browser');
  chooseKind(task.task_type,task.target_value);
  document.getElementById('comment-terms').value=task.terms||'';
  document.getElementById('auto-mode').value=task.mode||'browser';
  document.getElementById('comment-terms').focus();
  showToast('修改后点击开启自动采集，更新此任务');
}

let currentBatch=null;
async function openBatch(id){
  const task=radarTasks.find(x=>x.id===id);
  try{
    const batch=await api('/api/radar/tasks/'+id+'/comments');
    if(!token)return;
    currentBatch=batch;
    document.getElementById('raw-title').textContent='评论原文 · '+(task?.target_value||'');
    document.getElementById('raw-filter').value='all';
    document.getElementById('raw-query').value='';
    const box=document.getElementById('raw-box');
    box.hidden=false;
    drawBatch();
    box.scrollIntoView({block:'center'});
  }catch(e){showToast(e.message)}
}
function drawBatch(){
  const data=currentBatch;
  if(!data)return;
  const mode=document.getElementById('raw-filter').value;
  const query=document.getElementById('raw-query').value.trim().toLowerCase();
  const age=x=>x.commented_at?Date.parse(x.commented_at):0;
  const rows=data.items.filter(x=>x.content.toLowerCase().includes(query)&&
    (mode==='all'||mode==='hour'&&age(x)>=Date.now()-3600000||mode==='hits'&&x.matches.length||mode==='miss'&&x.filtered&&!x.matches.length)).sort((a,b)=>age(b)-age(a));
  document.getElementById('raw-summary').textContent=data.captured?'最近一次非空采集 · '+new Date(data.captured).toLocaleString('zh-CN')+' · 共 '+data.items.length+' 条，当前显示 '+rows.length+' 条 · 最长保留 24 小时':'过去 24 小时暂无可预览的采集记录。';
  document.getElementById('raw-list').innerHTML=rows.map(x=>{
    const url=safeVideo(x.source);
    return `<div class="raw-comment"><span class="badge ${x.matches.length?'badge-ok':'badge-platform'}">${escapeHtml(x.matches.join('、')||(x.filtered?'未命中':'不限词'))}</span>
      <span>${escapeHtml(x.content)}</span>
      <small>${x.commented_at?timeBadge(x):escapeHtml(x.time_label?('采集时：'+x.time_label):'时间未知')}</small>
      ${url?'<a rel="noopener noreferrer" target="_blank" href="'+escapeHtml(url)+'">原作品 ↗</a>':''}</div>`;
  }).join('')||'没有符合当前条件的评论';
}

const screenBox=document.getElementById('screen-box'), screenImage=document.getElementById('screen-img');
let frameId='',frameBusy=false,frameEpoch=0,dragStart=null;
const screenNote=message=>document.getElementById('screen-status').textContent=message;
function hideScreen(){
  frameEpoch++;
  screenBox.hidden=true;
  screenImage.hidden=true;
  if(screenImage.src)URL.revokeObjectURL(screenImage.src);
  screenImage.removeAttribute('src');
  frameId='';dragStart=null;
}
function showScreen(){
  if(currentUser?.role!=='admin')return showToast('仅管理员可操作内置浏览器');
  screenBox.hidden=false;
  screenBox.scrollIntoView({block:'nearest'});
  refreshScreen();
}
async function refreshScreen(){
  if(!token||screenBox.hidden||document.hidden||frameBusy||dragStart||edgeBusy)return;
  const epoch=frameEpoch;
  frameBusy=true;
  const waiting=setTimeout(()=>{if(epoch===frameEpoch)screenNote('浏览器正在执行任务，完成后自动更新画面')},3500);
  try{
    const resp=await fetch('/api/collector/screen',{method:'POST',cache:'no-store',headers:{Authorization:'Bearer '+token}});
    if(epoch!==frameEpoch)return;
    if(resp.status===401){handleLogout();return}
    if(!resp.ok)throw Error((await resp.json()).detail||'暂时没有画面');
    const blob=await resp.blob();
    if(epoch!==frameEpoch||dragStart)return;
    const next=URL.createObjectURL(blob),old=screenImage.src;
    screenImage.src=next;
    screenImage.hidden=false;
    if(old)URL.revokeObjectURL(old);
    frameId=resp.headers.get('X-Frame-Id');
    screenNote('服务器画面 · '+new Date().toLocaleTimeString('zh-CN')+' 更新');
  }catch(e){if(epoch===frameEpoch){frameId='';screenImage.hidden=true;screenNote(e.message)}}
  finally{clearTimeout(waiting);frameBusy=false}
}
function point(e){
  const r=screenImage.getBoundingClientRect();
  return [Math.max(0,Math.min(1279,Math.floor(1280*(e.clientX-r.left)/r.width))),Math.max(0,Math.min(799,Math.floor(800*(e.clientY-r.top)/r.height)))];
}
async function gesture(start,end,wheel=0){
  if(!frameId||frameBusy)return;
  frameBusy=true;
  const frame=frameId;frameId='';
  try{
    await api('/api/collector/gesture',{method:'POST',body:JSON.stringify({frame,x:start[0],y:start[1],end_x:end[0],end_y:end[1],wheel})});
  }catch(e){screenNote(e.message)}
  finally{frameBusy=false;setTimeout(refreshScreen,400)}
}
screenImage.onpointerdown=e=>{
  if(e.button!==0||frameBusy||!frameId)return;
  screenImage.setPointerCapture(e.pointerId);dragStart=point(e);
};
screenImage.onpointerup=e=>{
  if(!dragStart)return;
  const start=dragStart;dragStart=null;
  gesture(start,point(e));
};
screenImage.onpointercancel=()=>{dragStart=null};
screenImage.addEventListener('wheel',e=>{
  if(!e.deltaY)return;
  e.preventDefault();gesture(point(e),point(e),Math.sign(e.deltaY)*420);
},{passive:false});
setInterval(refreshScreen,2500);
async function savePeriod(id,input){
  try{
    await api('/api/radar/tasks/'+id+'/interval?minutes='+Number(input.value),{method:'POST'});
    showToast('检测间隔已保存');
  }catch(e){showToast(e.message)}
  await loadRadarTasks();
}
async function loadHistory(){
  const el=document.getElementById('run-items');
  try{
    const items=await api('/api/radar/history');
    el.innerHTML=items.map(r=>'<div class="history-row"><time>'+new Date(r.ended).toLocaleString('zh-CN')+'</time><b>'+escapeHtml(radarTasks.find(t=>t.id===r.task_id)?.target_value||String(r.task_id))+'</b><span>'+escapeHtml(r.message)+'</span></div>').join('')||'暂时没有记录，首次扫描后自动更新。';
  }catch(e){el.textContent=e.message}
}

let salesFeed=[],lastShown=0,salesBusy=false;
const salesBox=document.getElementById('sales-dialog');
function readSalesIds(){
  try{return new Set(JSON.parse(localStorage.getItem(salesKey()+'-items')||'[]'))}catch{return new Set()}
}
const salesKey=()=> 'sales-read-'+currentUser.id;
function drawSales(){
  const seen=Number(localStorage.getItem(salesKey())||0);
  const read=readSalesIds();
  const count=salesFeed.filter(a=>a.id>seen&&!read.has(a.id)).length;
  document.getElementById('sales-badge').textContent=count?'提醒 '+count:'提醒';
  document.getElementById('sales-badge').classList.toggle('new-sales',count>0);
  document.getElementById('sales-feed').innerHTML=salesFeed.map(a=>`<button class="notice-row ${a.id>seen&&!read.has(a.id)?'fresh':''}" onclick="visitAlert(${a.id})"><strong>${escapeHtml(a.title)}</strong><time>${salesTime(a.time)}</time><span>${escapeHtml(a.detail)}</span></button>`).join('')||'<p>最近 7 天暂无提醒</p>';
}
const salesTime=t=>new Date(t).toLocaleString('zh-CN',{month:'numeric',day:'numeric',hour:'2-digit',minute:'2-digit'});
async function checkSales(){
  if(!token||!currentUser||salesBusy)return;
  salesBusy=true;
  const owner=token;
  try{
    const feed=await api('/api/sales/alerts');
    if(owner!==token)return;
    const newest=feed[0]?.id||0;
    const read=readSalesIds();
    const fresh=feed.filter(a=>!read.has(a.id)&&a.id>Math.max(lastShown,Number(localStorage.getItem(salesKey())||0)));
    if(newest!==(salesFeed[0]?.id||0)||salesFeed.length!==feed.length||document.getElementById("sales-badge").textContent==="提醒重连中"){
      salesFeed=feed;drawSales();
    }
    if(fresh.length){
      const text=fresh.length>1?'有 '+fresh.length+' 条新提醒':fresh[0].kind==='lead'?'收到高意向咨询':'采集任务需要处理';
      showToast(text+'，点击顶部提醒查看');
      if(document.hidden&&window.Notification?.permission==='granted'){
        try{const n=new Notification(text,{body:'打开工作台查看详情',tag:'sales'});n.onclick=()=>{window.focus();openSales()}}catch{}
      }
    }
    lastShown=newest;
  }catch{if(owner===token)document.getElementById('sales-badge').textContent='提醒重连中'}
  finally{salesBusy=false}
}
function openSales(){
  drawSales();salesBox.showModal();checkSales();
  document.getElementById('enable-sales').hidden=!window.Notification||Notification.permission==='granted';
}
function markSales(){
  if(salesFeed.length)localStorage.setItem(salesKey(),String(salesFeed[0].id));
  drawSales();
}
function visitAlert(id){
  const a=salesFeed.find(x=>x.id===id);
  if(!a)return;
  const read=readSalesIds();read.add(id);
  localStorage.setItem(salesKey()+'-items',JSON.stringify([...read].slice(-50)));
  drawSales();salesBox.close();
  if(a.kind==='lead')switchTab('leads',a.ref);
  else{
    openSearchPanel();
    const log=document.getElementById('run-log');log.open=true;loadHistory();
    loadRadarTasks().then(()=>document.getElementById('watch-'+a.ref)?.scrollIntoView({block:'center'}));
  }
}
async function enableSales(){
  const ok=await Notification.requestPermission()==='granted';
  document.getElementById('enable-sales').hidden=ok;
  document.getElementById('notice-help').textContent=ok?'桌面提醒已开启，请保持工作台登录':'请在浏览器设置中允许通知，站内提醒仍然有效';
}
async function loadJourney(id,el){
  try{
    const data=await api('/api/sales/customer/'+id);
    el.innerHTML=`<summary>跟进记录 · ${data.changes.length} 次　客户咨询 · ${data.count} 条</summary>`+
    data.changes.map(c=>`<p>${salesTime(c.time)}　${escapeHtml(c.actor)} · ${escapeHtml(STATUS_LABELS[c.stage]||c.stage)}</p>`).join('')+
    '<b>最近咨询 · 按入库时间</b>'+data.comments.map(c=>`<p>${salesTime(c.time)}　${escapeHtml(c.content)} ${safeVideo(c.url)?'<a target="_blank" rel="noopener noreferrer" href="'+escapeHtml(c.url)+'">查看作品</a>':''}</p>`).join('');
  }catch{el.textContent='记录暂时无法加载'}
}
setInterval(checkSales,5000);
window.addEventListener('focus',checkSales);

document.getElementById('hook-base').textContent=location.origin;
if(token)enterApp();
