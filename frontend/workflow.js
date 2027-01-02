// The editor, home page and verification panel share one list of tasks.
const byId = id => document.getElementById(id);
const channelName = key => ({douyin:"抖音",xiaohongshu:"小红书",kuaishou:"快手"})[key] || "其他渠道";
const taskStates = {manual:"手动",paused:"已暂停",verification:"待登录验证",scanning:"扫描中",scheduled:"定时采集",error:"采集异常",unsupported:"未接入"};
const taskTime = value => new Date(value).toLocaleString("zh-CN", {month:"2-digit",day:"2-digit",hour:"2-digit",minute:"2-digit",hour12:false});
let defaultCity="", editingId=null, tasksVersion=0;
let checkingSearch=null;
const isManager=()=>currentUser?.role==="admin";

function taskButton(label, action, primary=false) {
  return `<button type="button" class="btn btn-sm ${primary?'btn-primary':'btn-secondary'}" onclick="${action}">${label}</button>`;
}
function showTasks(state="") {
  byId("task-state").value=state;
  byId("task-search").value="";
  switchTab("radar");
}
function renderNextStep() {
  const box=byId("next-action");
  const waiting=radarTasks.filter(t=>t.can_manage&&t.state==="verification").length;
  const otherOwners=radarTasks.filter(t=>!t.can_manage&&t.state==="verification").length;
  const failed=radarTasks.filter(t=>t.can_manage&&t.state==="error").length;
  const active=radarTasks.filter(t=>t.auto).length;
  const handle=waiting||failed;
  let title, description, button;
  if(handle) {
    title=waiting ? `${waiting} 个任务暂停，需检查抖音账号` : `${failed} 个任务采集异常`;
    description=waiting ? "在采集任务中查看暂停原因。负责人可以直接打开登录窗口，处理后再恢复。" : "打开任务列表查看最近结果，确认数据来源和配置。";
    button=taskButton("查看任务",waiting?"showTasks('verification')":"showTasks('error')",true);
  } else if(otherOwners) {
    title=`${otherOwners} 个任务待其他负责人处理`;
    description="这些任务由其他账号管理，请联系对应负责人确认。";
    button=taskButton("查看任务","showTasks('verification')",true);
  } else if(!active && radarTasks.length) {
    title="当前没有自动运行的任务";
    description="检查负责人、实际搜索词和采集方式，确认后即可启动。";
    button=taskButton("管理任务","showTasks()",true);
  } else if(!active && isManager()) {
    title="开始获取第一批客户";
    description="按城市和关键词创建抖音任务，或导入已授权的小红书评论。";
    button=taskButton("新建任务","openSearchPanel()",true);
  } else {
    box.hidden=true;
    return;
  }
  box.hidden=false;
  box.innerHTML=`<div><strong>${title}</strong><p>${description}</p></div>${button}`;
}
async function loadRadarTasks() {
  const request = ++tasksVersion;
  try {
    const tasks=await api("/api/radar/tasks");
    if(request!==tasksVersion||!currentUser)return;
    radarTasks=tasks;
    renderTasks();
    renderNextStep();
    if(byId("run-log").open)loadHistory();
  } catch(e) { if(currentUser)showToast(e.message); }
}
function renderTasks() {
  const filter=byId("task-state").value, q=byId("task-search").value.trim().toLowerCase();
  const rows=radarTasks.filter(t=>{
    const matches=!filter || (filter==="mine"?t.owner_id===currentUser.id:filter==="active"?t.auto:t.state===filter);
    return matches && [t.target_value,t.city_filter,t.owner_name,t.search_query].join(" ").toLowerCase().includes(q);
  });
  const count=key=>radarTasks.filter(t=>t.state===key).length;
  const otherOwners=radarTasks.filter(t=>!t.can_manage&&t.state==="verification").length;
  const summary=[`共 ${radarTasks.length} 项`,`定时运行 ${radarTasks.filter(t=>t.auto).length}`];
  const totals=[["采集异常",count("error")],["待验证",count("verification")-otherOwners],["待其他负责人处理",otherOwners],["已暂停",count("paused")]];
  for(const [name,total] of totals)if(total)summary.push(`${name} ${total}`);
  byId("watch-summary").textContent=summary.join("　");
  const list=byId("task-list");
  const expanded=new Set([...list.querySelectorAll("details[open]")].map(el=>el.closest(".task-item")?.id));
  if(!rows.length){
    list.innerHTML='<p class="task-none">'+(radarTasks.length?'没有匹配的任务，请调整筛选条件。':'暂无任务。新建抖音任务或从已授权的评论开始。')+'</p>';
    return;
  }
  list.innerHTML=rows.map(t=>{
    const id=Number(t.id), busy=t.state==="scanning"||pendingTrials.has(id);
    const actions=[];
    if(t.can_takeover)actions.push(taskButton("接管任务",`takeoverTask(${id})`,true));
    if(t.can_manage && !busy && t.state!=="unsupported"){
      if(checkingSearch===id){
        actions.push('<button type="button" class="btn btn-sm btn-secondary" disabled>正在检查搜索页…</button>');
      } else {
        if(t.mode==="browser"&&t.task_type==="keyword"&&!t.auto&&t.state==="error"){
          actions.push(taskButton("检查搜索页",`checkTaskSearch(${id})`,true));
        }
        if(t.state==="verification"){
          if(t.mode==="browser")actions.push(taskButton("试跑一次",`runRadarTask(${id})`,true));
          actions.push(taskButton(blockedAction(t),`resolveBlockedTask(${id})`,t.mode!=="browser"));
        } else {
          if(t.mode || t.task_type==="video"){
            actions.push(taskButton(t.auto?"暂停":"开启定时采集",`changeWatch(${id},${!t.auto})`,!t.auto&&t.mode!=="browser"));
          }
          if(t.mode||t.task_type!=="keyword")actions.push(taskButton(t.mode==="browser"&&!t.auto?"试跑一次":"立即扫描",`runRadarTask(${id})`,t.auto||t.mode==="browser"&&t.state!=="error"));
        }
        if(isManager() && (t.mode||t.task_type==="keyword"))actions.push(taskButton("编辑",`editRule(${id})`));
      }
    }
    const more=[
      ...(isManager()?[taskButton("查看原文",`openBatch(${id})`)]:[]),
      ...(!t.total_leads?[taskButton("全部线索",`taskLeads(${id},0)`)]:[]),
      taskButton("近 1 小时待跟进",`recentTask(${id})`)
    ];
    if(t.mode==="browser" && t.can_manage){
      if(t.task_type==="keyword"&&!t.auto&&t.state!=="error"&&!busy&&checkingSearch!==id)
        more.push(taskButton("检查搜索页",`checkTaskSearch(${id})`));
      more.push(taskButton("查看浏览器",`openLogin()`));
    }
    if(t.can_manage && !busy && checkingSearch!==id)more.push(taskButton("删除任务",`deleteRadarTask(${id})`));
    if(t.total_leads)actions.push(taskButton("全部线索",`taskLeads(${id},0)`));
    const type=t.task_type==="keyword"?"关键词":t.task_type==="video"?"指定作品":"账号";
    const mode=t.mode==="browser"?"内置浏览器":t.mode==="api"?"授权 API":"直接读取";
    let result=t.state==="verification"?blockedDetail(t):(t.auto&&t.result?t.result:t.last_result||t.result||"尚无扫描记录");
    if(t.state==="error"&&t.mode==="browser"&&t.task_type==="keyword"&&/^(没有识别到可见作品，|搜索页未显示可读取的作品链接。)/.test(result)){
      result="上次搜索未识别到可用链接。"+(t.can_manage&&!t.auto?"点击「检查搜索页」可单独检查链接，不会读取评论。":"本次未读取评论。");
    }
    const query=t.search_query?`<p>${t.expand?"基础词 · 轮换中":"实际搜索词"} <b>${escapeHtml(t.search_query)}</b></p>`:"";
    return `<article class="task-item" id="watch-${id}">
      <div class="task-main">
        <div><h3>${escapeHtml(t.target_value)}</h3> <span class="task-flag" data-state="${busy?"scanning":escapeHtml(t.state)}">${busy?"扫描中":t.state==="verification"?blockedTitle(t):taskStates[t.state]||"待确认"}</span></div>
        <p>${channelName(t.platform)} · ${type} · ${escapeHtml(t.city_filter||"未填城市")} · ${mode} · ${escapeHtml(t.owner_name||"共享任务")}</p>
        ${defaultCity&&t.city_filter&&t.city_filter.replace(/市$/,"")!==defaultCity.replace(/市$/,"")?'<p style="color:#a45100">任务城市与门店（'+escapeHtml(defaultCity)+'）不同，请核对接待范围。</p>':""}
        ${query}
      </div>
      <div class="task-recent">
        <strong>累计 ${Number(t.total_leads)} 条</strong>　${t.auto?`每 ${t.minutes} 分钟`:t.mode?"定时采集未开启":""}
        <p>${t.recent_minutes?"仅近 "+Number(t.recent_minutes)+" 分钟评论":"全部时间"}</p>
        <p>${escapeHtml(busy?(t.progress||"正在检查作品和评论…"):result)}</p>
        <p>${t.last_attempt_at?'上次检查 '+taskTime(t.last_attempt_at)+'　':''}${t.next_run&&!busy?'下次 '+taskTime(t.next_run):''}</p>
      </div>
      <div class="task-actions flex-row">${actions.join("")}${taskButton("高意向",`taskLeads(${id})`)}</div>
      <details class="task-more" ${expanded.has("watch-"+id)?"open":""}><summary>筛选条件与更多操作</summary>
        ${t.keywords?.length?'<b>近 7 天搜索表现</b><p>转化率按升级后首次识别为 A/B 的有账号客户计算，剔除无效客户，按首次命中词归属。</p>'+t.keywords.map(k=>`<p>${escapeHtml(k.word)} · ${k.runs} 轮 · 读取 ${k.read} 条 · 一小时内 ${k.fresh} 条 · 新增 ${k.added} 条 · 高意向 ${k.high} 条 · 新客 ${k.customers} 人 · 成交 ${k.won} 人（${k.rate==null?"暂无转化数据":k.rate+"%"}）</p>`).join(""):""}
        ${t.mode==="browser"&&t.task_type==="keyword"?"<p>手动扫描最多检查 10 部，定时每轮最多 3 部，每部最多读取 50 条评论。近期无新评论的作品会减少复查。</p>":""}
        <p>评论筛选　${t.terms?.length>90?escapeHtml(t.terms.slice(0,70))+"… 共 "+t.terms.split(/[,，、;；\n]+/).length+" 个，编辑时可查看":escapeHtml(t.terms||"不限关键词")}</p>
        <div class="flex-row">${more.join("")}</div>
      </details></article>`;
  }).join("");
}

async function checkTaskSearch(id,checked=false){
  const task=radarTasks.find(t=>t.id===id);
  if(checkingSearch!==null||!task?.can_manage||task.auto||task.mode!=="browser"||
      task.task_type!=="keyword"||pendingTrials.has(id))return;
  if(!checked)return withLogin("检查搜索页",()=>checkTaskSearch(id,true),task);
  const user=currentUser;
  checkingSearch=id;
  renderTasks();
  taskFeedback("正在检查「"+task.search_query+"」的搜索页。加载可能需要一分钟，不打开作品、不读取评论。");
  try{
    const data=await api("/api/collector/tasks/"+id+"/check-search",{method:"POST"});
    if(user!==currentUser)return;
    const note=data.count>0?`识别到 ${data.count} 个作品链接。未读取评论，未开启定时采集。`:data.message;
    taskFeedback(`「${data.query}」搜索页检查完成，等待 ${data.seconds} 秒。${note}`);
  }catch(e){
    if(user===currentUser)handleTaskError(e,()=>checkTaskSearch(id,true),"检查搜索页",task);
  }finally{
    checkingSearch=null;
    if(currentUser)renderTasks();
  }
}

async function takeoverTask(id) {
  const task=radarTasks.find(t=>t.id===id);
  if(!task?.can_takeover || !confirm(`确认从${task.owner_name}接管「${task.target_value}」？\n接管后任务会暂停，浏览器登录信息不会移交。若原管理员已无运行中的浏览器任务，将关闭其采集窗口。`))return;
  try {
    await api('/api/radar/tasks/'+id+'/takeover',{method:"POST",body:JSON.stringify({expected_owner_id:task.owner_id,confirm:true})});
    byId("task-state").value="";
    byId("task-search").value="";
    await loadRadarTasks();
    showToast("已接管并暂停，请核对城市和关键词，再使用自己的账号登录。");
  }catch(e){showToast(e.message);await loadRadarTasks()}
}
async function addPreset(group){
  const el=byId("comment-terms"),id=editingId;
  try{
    const data=await api("/api/radar/ktv-keywords");
    if(id!==editingId||el.disabled)return;
    const before=el.value.split(/[,，、;；\n]+/).map(w=>w.trim()).filter(Boolean);
    const words=[...new Set([...before,...(group==="all"?[...data.sales,...data.jobs]:data[group])])];
    if(words.join("，").length>el.maxLength)return showToast("关键词超过 4096 字，请精简");
    el.value=words.join("，");
    showToast("已合并为 "+words.length+" 个关键词，保存任务后生效");
  }catch(e){showToast(e.message)}
}
function resetTaskEditor(task=null) {
  editingId=task?.id||null;
  byId("expand-query").checked=!!task?.expand;
  byId("task-form-title").textContent=task?"编辑抖音任务":"新建抖音任务";
  byId("editor-feedback").textContent="";
  byId("advanced-options").open=!!task?.mode&&task.mode!=="browser";
  byId("auto-mode").value=task?.mode||"browser";
  byId("auto-mode").querySelector('[value=public]').disabled=!!task;
  byId("auto-city").value=task?.city_filter||defaultCity;
  byId("auto-minutes").value=String(task?.minutes||5);
  byId("auto-recent").value=String(task?.recent_minutes??60);
  byId("comment-terms").value=task?.terms||"";
  byId("auto-city").readOnly=byId("edge-link").readOnly=!!task?.total_leads;
  byId("task-hint").textContent=task?.total_leads?"已有线索，修改城市或目标请新建任务。仅保存会暂停本任务。":"扫描每轮最多新增 50 条。请只处理已获授权的评论，私信由员工确认发送。";
  chooseKind(task?.task_type||"keyword",task?.target_value||"");
}
function chooseKind(kind,value=""){
  byId("auto-kind").value=kind;
  byId("edge-link").value=value;
  updatePreview();
}
function updatePreview(){
  const mode=byId("auto-mode").value, direct=mode==="public";
  if(direct)byId("auto-kind").value="video";
  byId("auto-kind").disabled=direct||!!editingId;
  const video=byId("auto-kind").value==="video";
  const field=byId("edge-link");
  byId("expand-row").hidden=video||mode!=="browser";
  field.placeholder=video?"粘贴抖音作品链接或分享文本":"例如 生日聚会";
  field.maxLength=video?2048:80;
  byId("keyword-label").textContent=video?"作品链接":"搜索关键词";
  byId("account-strip").hidden=mode!=="browser"||!isManager();
  byId("manual-tools").hidden=mode!=="browser";
  byId("auto-minutes").disabled=direct;byId("auto-recent").disabled=direct;
  byId("comment-terms").disabled=direct;byId("ktv-presets").hidden=direct;
  byId("mode-label").textContent=direct?"公开作品":mode==="api"?"授权采集 API":"抖音登录账号";
  byId("source-note").textContent=direct?"仅支持指定公开作品，默认间隔 15 分钟。":mode==="api"?"使用门店配置的授权采集服务。":"使用本人的抖音登录状态，登录验证由本人完成。";
  updateStartLabel();
  const clean=v=>v.normalize("NFKC").trim().replace(/\s+/g," ");
  const city=clean(byId("auto-city").value)||defaultCity, text=clean(field.value);
  const prefix="天津 北京 上海 重庆 成都 广州 深圳 杭州 南京 武汉 西安 苏州 青岛 济南 长沙 郑州 合肥 厦门 哈尔滨 沈阳 大连 昆明 南宁 宁波 无锡 佛山 福州 石家庄 东莞 珠海 惠州 温州 南昌 贵阳 太原 海口 三亚 兰州 长春 南通 保定 唐山 廊坊".split(" ").find(c=>text.startsWith(c)&&text.slice(c.length).replace(/^市/,"").trim());
  if(!video&&prefix&&city.replace(/市$/,"")!==prefix){
    byId("search-preview").textContent="关键词包含"+prefix+"，保存时将使用"+prefix+"。实际搜索词　"+text;
    return;
  }
  const query=city&&!text.toLowerCase().includes(city.replace(/市$/,"").toLowerCase())?city+" "+text:text;
  byId("search-preview").textContent=video?"仅检查指定作品，城市用于标记来源。":text?`实际搜索词　${query}　·　城市参与搜索，不代表评论者所在地。`:"请填入关键词，城市会自动合并到搜索词中。";
}
function openSearchPanel(){
  if(byId("tab-radar").classList.contains("hidden"))switchTab("radar");
  switchRadarSub("browser");
}
function editRule(id) {
  const task=radarTasks.find(t=>t.id===id);
  if(!task?.can_manage)return;
  switchRadarSub("browser",task);
  byId("auto-city").focus();
}
async function startAuto(enabled,checked=false){
  if(!checked&&checkingStart)return;
  const text=byId("edge-link").value.trim(),kind=byId("auto-kind").value;
  const mode=byId("auto-mode").value, feedback=byId("editor-feedback");
  const city_filter=byId("auto-city").value.trim()||defaultCity;
  if(!text || (kind==="keyword"&&!city_filter)){
    if(enabled&&!checked&&mode==="browser"&&loginState!=="logged_in"){
      feedback.textContent="";
      return openLogin();
    }
    feedback.textContent=!text?"请填写监控目标":"请填写城市";return;
  }
  if(kind==="keyword"&&text.includes("douyin.com/")){feedback.textContent="请切换为指定作品后再粘贴链接";return}
  if(enabled&&mode==="browser"&&!checked)return withLogin("保存并启动",()=>startAuto(true,true));
  if(editingId&&!enabled&&radarTasks.find(t=>t.id===editingId)?.auto&&!confirm("仅保存将暂停正在运行的任务，确定继续？"))return;
  byId("auto-start").disabled=byId("auto-save").disabled=true;
  feedback.textContent="正在保存…";
  try{
    if(mode==="public"){
      const result=await api("/api/radar/tasks",{method:"POST",body:JSON.stringify({target_value:text,task_type:"video",city_filter})});
      if(enabled)await api("/api/radar/tasks/"+result.id+"/watch?enabled=true",{method:"POST"});
    }else{
      await api("/api/collector/auto",{method:"POST",body:JSON.stringify({text,kind,mode,city_filter,...(byId("expand-query").checked?{expand:true}:{}),
        minutes:Number(byId("auto-minutes").value),recent_minutes:Number(byId("auto-recent").value),task_id:editingId,terms:byId("comment-terms").value.trim(),enabled})});
    }
    showTasks();
    taskFeedback(enabled?"已启动，等待第一次检查。可在任务卡片查看结果。":"已保存，任务未启动。");
  }catch(e){ feedback.textContent=e.message;if(e.status===428)handleTaskError(e,()=>startAuto(true,true),"保存并启动") }
  finally{ byId("auto-start").disabled=byId("auto-save").disabled=false; }
}

function selectImport(){
  const xhs=byId("import-platform").value==="xiaohongshu";
  byId("import-url").placeholder=xhs?"小红书笔记链接或 xhslink.com 分享短链（必填）":"抖音作品链接（可选）";
  byId("import-description").textContent=xhs?"每批最多 20 条同一篇笔记的授权评论。重复提交会跳过。":"每批最多 20 条。只分析和入库，不自动发信。";
}
function openImport(platform){
  switchRadarSub("import");
  byId("import-platform").value=platform;
  selectImport();
}
async function batchImportLeads(){
  const platform=byId("import-platform").value, xhs=platform==="xiaohongshu";
  const source=byId("import-url").value.trim();
  if((source||xhs)&&!safeVideo(source,platform))return showToast("请填写有效的"+channelName(platform)+"来源链接");
  const items=byId("import-text").value.split("\n").map(v=>v.trim()).filter(Boolean).map(line=>{
    const parts=line.split("|"), name=parts.length>1?parts.shift().trim():"";
    const item={author_name:name||channelName(platform)+"用户",content:parts.join("|").trim(),source_video_url:source};
    if(!xhs)item.platform=platform;
    return item;
  });
  if(!items.length||items.length>20||items.some(x=>!x.content||x.content.length>4096))return showToast("请填写 1 至 20 条有效评论，每条不超过 4096 字");
  const btn=byId("import-submit");
  btn.disabled=true;
  btn.textContent="正在分析，请勿重复提交…";
  try{
    const res=await api(xhs?"/api/xiaohongshu/import":"/api/leads/import",{method:"POST",body:JSON.stringify({items})});
    byId("import-text").value="";
    showToast(`已导入 ${res.imported} 条${res.duplicates?"，跳过重复 "+res.duplicates+" 条":""}`);
    openSegment(0,platform,xhs?"":source);
  }catch(e){showToast(e.message)}
  finally{btn.disabled=false;btn.textContent="导入并启动 AI 分析"}
}
async function testLLM(){
  const box=byId("ai-result"),btn=byId("test-ai"),content=byId("test-content").value.trim();
  box.hidden=false;box.className="";
  if(!content){box.textContent="请填写模拟咨询";return}
  btn.disabled=true;
  box.textContent="正在调用已保存的模型，依次验证意向分级和话术…";
  try{
    const data=await api("/api/store/test-ai",{method:"POST",body:JSON.stringify({content})});
    const a=data.analysis;
    box.innerHTML=`<strong>${escapeHtml(data.model)} · ${(data.latency_ms/1000).toFixed(1)} 秒</strong>
      <p>${escapeHtml(a.intent_level)} 级 · ${Number(a.intent_score)} 分　${escapeHtml(a.scene_tags)}</p>
      <p>${escapeHtml(a.ai_reason)}</p>`+
      data.replies.map(r=>`<p><b>${escapeHtml(r.style)}</b>　${escapeHtml(r.text)}</p>`).join("");
    box.className="success";
  }catch(e){box.textContent=e.message;box.className="error"}
  finally{btn.disabled=false}
}
