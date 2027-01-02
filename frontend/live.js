// Workbench authentication and the visible Douyin account are separate.
const loginStates={
  checking:["正在检查","正在读取抖音窗口状态…","查看窗口"],
  closed:["尚未打开抖音","先在这里打开抖音并确认登录，再启动采集。也可以先保存任务。","打开抖音"],
  login:["抖音未登录","请用抖音 App 扫码，按手机提示确认登录。","去扫码登录"],
  verification:["抖音要求安全验证","请本人在抖音页面完成验证。点击回执不代表短信已发送，未见发送提示时请勿重复点按。","去验证"],
  unknown:["暂未确认登录","请在抖音打开「我的」或展开头像菜单，工作台会自动检查。","查看并确认"],
  busy:["采集窗口正忙","正在执行其他操作或由其他管理员使用，请稍后再检查。","重试"],
  network_error:["抖音连接异常","暂时连不上抖音，请检查服务器网络后重试。","重新打开"],
  preview_active:["另一窗口正在使用","请先关闭另一个实时窗口，再启动采集。","重新检查"],
  logged_in:["抖音已登录","已确认登录，可以启动采集。","查看账号"],
};
const loginModal=document.getElementById("screen-box"),screenImage=document.getElementById("screen-img");
const screenStage=screenImage.parentElement;
let loginState="checking", statusVersion=0, afterLogin=null, modalVersion=0, checkingStart=false;
let backgroundCheck=0;
let streamSocket=null, screenPage=0, activePointer=null, pendingMove=0;
let pressTimeout=0, ignoreClickUntil=0, receipt=0, waitingReceipt=0, receiptTimeout=0;
let imageURL="", lastHover=0, streamError="", closing=Promise.resolve();
let desktopMode=false,desktopConnected=false,desktopClient=null,desktopTimer=0;
function setDesktopMode(enabled){
  desktopMode=enabled;
  desktopConnected=false;
  loginModal.classList.toggle("desktop-mode",enabled);
  byId("desktop-login").hidden=true;
  byId("live-viewport").hidden=enabled;
  byId("zoom-login").hidden=enabled;
  byId("check-login").hidden=enabled;
  resetDesktopUI();
}
function resetDesktopUI(){
  clearTimeout(desktopTimer);
  byId("desktop-screen").replaceChildren();
  loginModal.classList.remove("desktop-online");
}
function desktopError(ws,reason){
  if(ws!==streamSocket)return;
  const message=reason||streamError||"桌面连接已断开，请重新连接。";
  ++statusVersion;
  stopStream();
  screenNote("未连接");
  byId("login-state-text").textContent="桌面连接已断开";
  byId("login-guide").textContent=message;
  byId("reconnect").hidden=false;
}
function watchDesktop(ws){
  clearTimeout(desktopTimer);
  desktopTimer=setTimeout(()=>desktopError(ws,"连接桌面超时，请检查工作台连接后重试。"),20000);
}
function attachDesktop(ws,RFB,ticket){
  // Only the owner gets a fresh, short-lived credential over this same socket.
  if(typeof ticket!=="string"||ticket.length!==8){
    desktopError(ws,"桌面连接版本不匹配，请刷新工作台后重试。");
    return;
  }
  const client=desktopClient=new RFB(byId("desktop-screen"),ws,{
    shared:false, credentials:{password:ticket}
  });
  client.scaleViewport=true;
  client.resizeSession=false;
  client.focusOnClick=true;
  client.addEventListener("credentialsrequired",()=>{
    if(client===desktopClient)desktopError(ws,"桌面授权已失效，请重新连接。");
  });
  client.addEventListener("securityfailure",()=>{
    if(client===desktopClient)streamError="未能自动连接桌面，请重新连接。";
  });
  client.addEventListener("connect",()=>{
    if(client!==desktopClient)return;
    clearTimeout(desktopTimer);
    desktopConnected=true;
    loginModal.classList.add("desktop-online");
    byId("desktop-login").hidden=false;
    byId("zoom-login").hidden=byId("check-login").hidden=false;
    byId("zoom-login").textContent="原始大小";
    screenNote("桌面已连接");
    applyLoginState({login_state:"checking"});
    checkLogin(true);
  });
  client.addEventListener("disconnect",()=>{
    if(client===desktopClient)desktopError(ws);
  });
}
function resetAccount(){
  statusVersion++;
  loginState="checking";
  afterLogin=null;
  applyLoginState({login_state:"checking"});
}
function taskFeedback(text){
  const box=byId("task-feedback");
  box.hidden=false;
  box.textContent=text;
}
function blockedTitle(t){
  if(!t.can_manage)return "待负责人处理";
  if(t.mode==="browser"){
    if(loginState==="logged_in")return "等待恢复";
    if(loginState==="unknown")return "登录待确认";
    return loginStates[loginState][0];
  }
  return (loginStates[t.block_reason]||loginStates.unknown)[0];
}
function blockedDetail(t){
  if(!t.can_manage)return "此任务使用其他管理员的账号。"+(t.can_takeover?"接管后请用自己的账号登录。":"请联系任务负责人。");
  if(t.mode==="browser"){
    if(loginState==="logged_in")return t.block_reason==="verification"?"账号已登录。上次搜索遇到验证，任务仍暂停，可先试跑一次。":"账号已确认。试跑只检查一次，恢复定时采集后才会按间隔继续。";
    if(loginState==="unknown")return "任务已暂停。请在抖音个人主页确认登录后再恢复。";
    if(loginState==="verification")return "本次检查仍需本人在抖音完成安全验证。";
    return loginStates[loginState][1];
  }
  return t.block_reason==="verification"?"上次检查遇到抖音安全验证，任务已暂停。":(t.result||blockedTitle(t));
}
function blockedAction(t){
  if(t.mode==="browser"){
    if(loginState==="logged_in")return "恢复定时采集";
    if(loginState==="login")return "登录并恢复定时";
    if(loginState==="verification")return "处理验证";
    return "检查登录";
  }
  if(t.block_reason==="login")return "登录并恢复";
  return t.block_reason==="verification"?"处理验证":"检查并恢复";
}
function resolveBlockedTask(id){
  const t=radarTasks.find(t=>t.id===id);
  if(!t?.can_manage)return;
  if(loginState==="logged_in")return changeWatch(id,true);
  openLogin({resumeId:id,label:"恢复定时采集",action:()=>changeWatch(id,true,true),task:t});
}
function updateStartLabel(){
  const browser=byId("auto-mode").value==="browser";
  byId("auto-start").textContent=!browser||loginState==="logged_in"?"保存并启动":
    ({login:"先登录抖音",verification:"先处理验证",closed:"打开抖音并登录",busy:"重新检查账号",network_error:"重新连接抖音"})[loginState]||"检查账号并启动";
}
function applyLoginState(data){
  if(data.preview_active&&!streamSocket&&data.login_state!=="busy")data={login_state:"preview_active"};
  const state=Object.hasOwn(loginStates,data.login_state)?data.login_state:"unknown";
  const readinessChanged=state!==loginState;
  loginState=state;
  const [label,hint,action]=loginStates[state];
  byId("edge-state").textContent=label;
  byId("edge-state").dataset.state=state;
  byId("open-login").textContent=action;
  byId("edge-info").textContent=state==="verification"?"请在抖音窗口完成验证。通过前无法启动采集。":data.hint||hint;
  byId("login-state-text").textContent=label;
  byId("login-guide").textContent=state==="logged_in"&&afterLogin?
    "登录已确认。点击下方按钮继续"+(afterLogin.task?"「"+afterLogin.task.target_value+"」":"当前任务")+"。":
    state==="verification"?hint:data.hint||hint;
  if(!byId("native-help").hidden&&["login","verification"].includes(state)){
    byId("login-guide").textContent="请点击“切到本机 Chrome”查看待处理页面，完成后重新检查。工作台不会自动切换标签页。";
  }
  if(desktopMode){
    if(!desktopConnected){
      if(!streamSocket)byId("login-guide").textContent="正在用当前管理员账号连接桌面…";
    }else if(state==="unknown"){
      byId("login-guide").textContent=hint;
    }else if(state==="login"){
      byId("login-guide").textContent="请在下方 Chrome 中点击登录，使用抖音 App 扫码并确认。";
    }else if(state==="verification"){
      byId("login-guide").textContent="抖音要求本人验证，采集已暂停。如页面提示网络异常，请先检查网络。验证通过后再继续。";
    }else if(state==="logged_in"&&data.ready&&!afterLogin){
      byId("login-guide").textContent="抖音登录已确认。点击下方按钮返回工作台。";
    }
  }
  const next=byId("continue-after-login");
  if(!byId("dm-preview-note").hidden && ["logged_in","unknown"].includes(state)){
    byId("login-state-text").textContent="抖音私信";
    byId("login-guide").textContent="在下方抖音窗口确认发送。关闭窗口后定时扫描会继续。";
  }
  next.hidden=!byId("dm-preview-note").hidden||state!=="logged_in"||!data.ready||(desktopMode&&!desktopConnected);
  next.textContent=afterLogin?.label||"完成，返回工作台";
  updateStartLabel();
  if(readinessChanged&&currentUser&&!byId("radar-pane-tasks").classList.contains("hidden"))renderTasks();
}
async function windowCall(action,body={}){
  return api("/api/collector/window/"+action,{method:"POST",body:JSON.stringify(body)});
}
async function checkLogin(quiet=false,retry=0){
  if(!isManager()||(quiet&&backgroundCheck&&backgroundCheck===statusVersion))return;
  const seq=++statusVersion;
  if(quiet)backgroundCheck=seq;
  if(!quiet){
    byId("check-login").disabled=byId("refresh-account").disabled=true;
    if(!loginModal.open)byId("edge-state").textContent="正在检查…";
  }
  try{
    const response=await windowCall("status");
    if(seq!==statusVersion||!currentUser||(quiet&&activePointer!==null))return;
    applyLoginState(response);
    // Require two fresh status reads in the same visible preview.
    const pending=afterLogin;
    if(pending?.resumeId && loginModal.open){
      const ready=response.ready && response.login_state==="logged_in" &&
        !document.hidden && activePointer===null && byId("resume-confirmed").checked &&
        !byId("continue-after-login").hidden;
      if(!ready)pending.confirmedAt=0;
      else if(!pending.confirmedAt)pending.confirmedAt=Date.now();
      else if(Date.now()-pending.confirmedAt>=2000){
        const task=radarTasks.find(t=>t.id===pending.resumeId);
        byId("resume-confirmed").checked=false;
        if(task?.can_manage && task.state==="verification" && task.mode==="browser" &&
           task.target_value===pending.task.target_value)await continueLogin();
      }
    }
    // A slow first page load can outlast the status endpoint's timeout.
    // Retry only the read, never the pending action or a desktop connection.
    if(["busy","checking","unknown"].includes(response.login_state)&&!response.preview_active&&!loginModal.open&&retry<5){
      byId("edge-info").textContent=response.login_state==="unknown"?
        "暂未看到账号状态，工作台会自动重新检查。也可打开抖音「我的」确认。":
        "正在等待浏览器就绪，工作台会自动重新检查。";
      setTimeout(()=>{
        if(seq===statusVersion&&!document.hidden&&!loginModal.open&&!byId("tab-radar").classList.contains("hidden")){
          checkLogin(true,retry+1);
        }
      },Math.min(30000,3000*2**retry));
    }
    return response;
  }catch(e){
    if(seq===statusVersion&&currentUser)applyLoginState({login_state:"network_error",hint:"工作台暂时无法读取抖音状态。"+e.message});
  }finally{
    if(backgroundCheck===seq)backgroundCheck=0;
    if(!quiet)byId("check-login").disabled=byId("refresh-account").disabled=false;
  }
}
async function withLogin(label,action,task=null){
  if(checkingStart||loginModal.open)return;
  checkingStart=true;
  const view=modalVersion;
  const pane=task?byId("task-feedback"):byId("editor-feedback");
  pane.hidden=false;
  pane.textContent="正在检查抖音登录状态，尚未启动…";
  try{
    const state=await checkLogin();
    if(!currentUser||view!==modalVersion||byId("tab-radar").classList.contains("hidden"))return;
    if(state?.ready&&state.login_state==="logged_in"&&!state.preview_active){
      pane.textContent="";if(task)pane.hidden=true;
      await action();
    }else if(["checking","busy","preview_active"].includes(state?.login_state)||state?.preview_active){
      pane.textContent=state.preview_active?loginStates.preview_active[1]:state.hint||loginStates[state.login_state][1];
    }else{
      pane.textContent="本次操作尚未执行，请完成登录检查后继续。";
      await openLogin({label,action,task});
    }
  }finally{checkingStart=false}
}
function handleTaskError(e,action,label,task){
  if(e.status===428){
    applyLoginState({login_state:e.loginState||"unknown",hint:e.message});
    if(!loginModal.open&&!["checking","busy","preview_active"].includes(e.loginState))openLogin({label,action,task});
  }
  if(task)taskFeedback(e.message);
  else showToast(e.message);
}
let previewRetry=0;
async function openLogin(next=null,action="view",body={},retry=false){
  if(!retry)previewRetry=0;
  if(!isManager())return;
  const version=++modalVersion;
  ++statusVersion;
  byId("dm-preview-note").hidden=true;
  afterLogin=next;
  if(next)next.confirmedAt=0;
  byId("resume-option").hidden=!next?.resumeId;
  byId("resume-confirmed").checked=false;
  setDesktopMode(false);
  if(!loginModal.open)loginModal.showModal();
  byId("continue-after-login").hidden=true;
  byId("login-state-text").textContent="正在打开抖音…";
  byId("login-guide").textContent="请稍候，任务内容已保留。";
  byId("check-login").disabled=true;
  byId("reconnect").hidden=true;
  screenNote("正在连接");
  placeholder("正在打开实时画面…");
  await closing;
  if(version!==modalVersion)return;
  const loading=setTimeout(()=>{
    if(version===modalVersion&&loginModal.open){
      byId("login-guide").textContent="浏览器仍在加载，首次打开可能需要几十秒。请稍候，任务尚未启动。";
    }
  },5000);
  try{
    const result=await windowCall(action,body);
    if(version!==modalVersion)return;
    if(action==="conversation"&&result.conversation){
      const note=byId("dm-preview-note");
      note.hidden=false;
      note.textContent="收件人 · "+(cachedLeads.find(l=>l.id===body.lead_id)?.author_name||"请核对昵称")+"　"+result.conversation+" ";
      const copy=document.createElement("button");
      copy.className="btn btn-secondary btn-sm";copy.textContent="复制草稿";
      copy.onclick=()=>copyText(body.text);note.append(copy);
    }
    const canOpen=result.open&&(result.desktop||result.login_state!=="network_error")&&!result.preview_active;
    setDesktopMode(canOpen&&result.desktop===true);
    applyLoginState(result);
    if(canOpen){
      let RFB;
      if(desktopMode){
        byId("login-guide").textContent="正在用当前管理员账号连接桌面…";
        try{({default:RFB}=await import("/static/vendor/novnc.js?v=1.7.0"))}
        catch{throw new Error("无法加载桌面组件，请使用新版 Chrome、Edge、Safari 或 Firefox 刷新后重试。")}
        if(version!==modalVersion||!loginModal.open)return;
      }
      connectScreen(RFB);
    }else{
      if(result.preview_active)applyLoginState({login_state:"preview_active"});
      placeholder(byId("login-guide").textContent);
      screenNote("暂无画面");
      byId("reconnect").hidden=false;
    }
  }catch(e){
    if(version!==modalVersion)return;
    applyLoginState({login_state:e.loginState||"network_error",hint:e.message});
    if(desktopMode)byId("login-guide").textContent=e.message;
    placeholder(e.message);
    screenNote("连接失败");
    byId("reconnect").hidden=false;
  }finally{
    clearTimeout(loading);
    if(version===modalVersion)byId("check-login").disabled=false;
  }
}
async function continueLogin(){
  if(loginState!=="logged_in"||!loginModal.open||byId("continue-after-login").hidden)return;
  const next=afterLogin;
  const user=currentUser;
  byId("continue-after-login").hidden=true;
  await hideScreen();
  if(next && currentUser===user && !loginModal.open)await next.action();
}
function hideScreen(){
  ++modalVersion;
  if(loginModal.open){
    ++statusVersion;
    loginModal.close();
    byId("live-viewport").classList.remove("enlarged");
    byId("zoom-login").textContent="放大画面";
    byId("check-login").disabled=false;
  }
  afterLogin=null;
  byId("dm-preview-note").hidden=true;byId("dm-preview-note").replaceChildren();
  stopStream();
  setDesktopMode(false);
  return closing;
}
async function reconnectPreview(){
  stopStream();
  await openLogin(afterLogin,loginState==="network_error"?"open":"view");
}
function manualNavigate(){
  const text=byId("edge-link").value.trim();
  if(!text)return showToast("请先填写关键词或作品链接");
  openLogin(null,byId("auto-kind").value==="keyword"?"search":"open",{text,city_filter:byId("auto-city").value.trim()||defaultCity});
}
async function releaseBrowser(){
  if(!confirm("关闭当前抖音窗口？未完成的操作会中断，定时任务不会停用。"))return;
  try{resetEdge();applyLoginState(await windowCall("close"))}catch(e){showToast(e.message)}
}
function screenNote(text){byId("screen-status").textContent=text}
function placeholder(text){
  screenImage.hidden=true;
  byId("live-placeholder").hidden=false;
  byId("live-placeholder").textContent=text;
}
function togglePreviewZoom(){
  if(desktopMode){
    if(!desktopConnected)return;
    desktopClient.scaleViewport=!desktopClient.scaleViewport;
    byId("zoom-login").textContent=desktopClient.scaleViewport?"原始大小":"适应窗口";
    return;
  }
  const viewport=byId("live-viewport");
  const zoom=viewport.classList.toggle("enlarged");
  byId("zoom-login").textContent=zoom?"适应窗口":"放大画面";
  viewport.scrollLeft=(viewport.scrollWidth-viewport.clientWidth)/2;
  viewport.scrollTop=(viewport.scrollHeight-viewport.clientHeight)/2;
}
function inputNote(message,warning=false){
  const label=byId("input-note");
  label.textContent=message;
  label.classList.toggle("warning",warning);
}
let focusReceipt=0;
document.getElementById("native-focus").onclick=()=>{
  if(!screenPage||(screenImage.hidden&&byId("native-help").hidden))return inputNote("画面未就绪，请重新连接",true);
  focusReceipt=receipt+1;
  sendPointer("focus",{x:0,y:0});
};
function sendPointer(kind,point,wheel=0){
  if(desktopMode)return;
  const confirm=kind==="click"||kind==="up"||kind==="focus";
  if(!screenPage||!point||streamSocket?.readyState!==WebSocket.OPEN){
    if(confirm)inputNote("连接未就绪，请重新连接",true);
    return;
  }
  const cmd={kind,page:screenPage,x:point.x,y:point.y,wheel};
  if(confirm){
    waitingReceipt=cmd.receipt=++receipt;
    inputNote("正在发送…");
    clearTimeout(receiptTimeout);
    receiptTimeout=setTimeout(()=>{
      if(waitingReceipt===cmd.receipt)inputNote("未收到回执，请先核对画面",true);
    },3000);
    if(kind==="focus"){streamSocket.send(JSON.stringify(cmd));return}
    const dot=byId("input-dot");
    dot.style.left=(100*point.x/1280)+"%";
    dot.style.top=(100*point.y/800)+"%";
    dot.getAnimations?.().forEach(a=>a.cancel());
    dot.animate?.([{opacity:1,transform:"scale(.7)"},{opacity:0,transform:"scale(1.6)"}],450);
  }
  streamSocket.send(JSON.stringify(cmd));
}
function finishPointer(){
  clearTimeout(pressTimeout);
  cancelAnimationFrame(pendingMove);
  pendingMove=0;
  activePointer=null;
  ignoreClickUntil=performance.now()+700;
}
function cancelPointer(){
  if(!activePointer)return;
  if(activePointer.sent)sendPointer("cancel",activePointer.last);
  finishPointer();
}
function stopStream(){
  cancelPointer();
  const client=desktopClient;
  desktopClient=null;
  if(desktopMode){
    desktopConnected=false;
    byId("zoom-login").hidden=byId("check-login").hidden=true;
    byId("desktop-login").hidden=true;
    byId("continue-after-login").hidden=true;
  }
  clearTimeout(receiptTimeout);
  waitingReceipt=0;
  inputNote("");
  const socket=streamSocket;
  streamSocket=null;
  if(!byId("native-help").hidden){
    byId("live-viewport").hidden=false;
    byId("zoom-login").hidden=false;
  }
  byId("native-help").hidden=true;
  focusReceipt=0;
  if(client){
    try{client.disconnect()}catch{socket?.close(1000,"preview closed")}
  }
  resetDesktopUI();
  screenPage=0;
  screenImage.hidden=true;
  screenImage.removeAttribute("src");
  if(imageURL)URL.revokeObjectURL(imageURL);
  imageURL="";
  if(!socket||socket.readyState===WebSocket.CLOSED)return;
  closing=new Promise(resolve=>{
    const timeout=setTimeout(()=>{socket.close(1000,"timeout");resolve()},2200);
    socket.addEventListener("close",()=>{clearTimeout(timeout);resolve()},{once:true});
    if(socket.readyState===WebSocket.OPEN)socket.send("end");
    else socket.close(1000,"cancelled");
  });
}
function connectScreen(RFB){
  if(!loginModal.open||(document.hidden&&!desktopMode)||streamSocket)return;
  streamError="";
  const ws=new WebSocket((location.protocol==="https:"?"wss:":"ws:")+"//"+location.host+"/api/collector/live",desktopMode?["binary","workbench.v13"]:[]);
  streamSocket=ws;
  if(desktopMode){
    watchDesktop(ws);
    ws.binaryType="arraybuffer";
    ws.addEventListener("close",()=>queueMicrotask(()=>desktopError(ws)));
  }
  let pageNumber=0,reading=Promise.resolve();
  ws.onopen=()=>{if(ws===streamSocket)ws.send(JSON.stringify(desktopMode?{token,desktop:true}:{token}))};
  ws.onmessage=event=>{
    if(ws!==streamSocket)return;
    if(typeof event.data==="string"){
      const msg=JSON.parse(event.data);
      if(msg.error)streamError=msg.error;
      if(msg.desktop===true){
        if(!desktopMode){ws.close(1000,"unexpected mode");return}
        try{attachDesktop(ws,RFB,msg.ticket)}
        catch{desktopError(ws,"桌面组件启动失败，请重新连接。")}
        return;
      }
      if(desktopMode)return;
      if(msg.receipt&&msg.receipt===waitingReceipt){
        clearTimeout(receiptTimeout);
        waitingReceipt=0;
        inputNote(msg.applied?(msg.receipt===focusReceipt?"已选中抖音标签页，可按 Alt + Tab 切换":"远端浏览器已接收"):"画面已变化，操作未送达",!msg.applied);
      }
      if(msg.forReceipt===receipt&&msg.warning){
        const warning={network:"页面有网络请求失败",http:"页面有请求返回错误",script:"页面脚本发生错误"};
        if(warning[msg.warning])inputNote(warning[msg.warning]+"，请核对页面提示",true);
      }
      if(msg.nativeOnly){
        screenPage=msg.page;
        byId("native-help").hidden=false;
        byId("live-viewport").hidden=true;
        byId("zoom-login").hidden=true;
        byId("reconnect").hidden=false;
        screenNote("本机 Chrome 已连接 · 采集使用后台标签");
        return;
      }
      if(msg.page){byId("native-help").hidden=!msg.native;pageNumber=msg.page;cancelPointer();screenPage=0}
      return;
    }
    if(desktopMode)return;
    const version=pageNumber;
    reading=reading.then(async()=>{
      if(ws!==streamSocket)return;
      const url=URL.createObjectURL(event.data),img=new Image();
      img.src=url;
      try{
        await img.decode();
        if(ws!==streamSocket||version!==pageNumber)return;
        const old=imageURL;
        screenImage.src=imageURL=url;
        screenPage=version;
        screenImage.hidden=false;
        byId("live-placeholder").hidden=true;
        byId("reconnect").hidden=false;
        if(old)URL.revokeObjectURL(old);
        if(byId("screen-status").textContent!=="实时连接")screenNote("实时连接");
      }catch{screenNote("正在刷新画面")}
      finally{
        if(imageURL!==url)URL.revokeObjectURL(url);
        if(ws===streamSocket&&ws.readyState===WebSocket.OPEN)ws.send("ack");
      }
    });
  };
  ws.onclose=event=>{
    if(ws!==streamSocket)return;
    if(desktopMode)return desktopError(ws);
    stopStream();
    if(!streamError && !event.wasClean && loginModal.open && !document.hidden && previewRetry<2){
      const epoch=modalVersion;
      const delay=++previewRetry*1500;
      screenNote("画面中断，正在重连…");
      byId("continue-after-login").hidden=true;
      setTimeout(()=>{
        if(epoch===modalVersion&&loginModal.open&&!document.hidden&&!streamSocket)
          openLogin(afterLogin,"view",{},true);
      },delay);
      return;
    }
    screenNote("连接已断开");
    placeholder(streamError||"无法显示实时画面，请重新连接。");
    byId("reconnect").hidden=false;
  };
}
function point(e){
  const rect=screenImage.getBoundingClientRect();
  const coord=(v,base,size,n)=>Math.max(0,Math.min(n-1,Math.floor(n*(v-base)/size)));
  return {x:coord(e.clientX,rect.left,rect.width,1280),y:coord(e.clientY,rect.top,rect.height,800)};
}
// Capture on a stable element. The image source changes throughout a gesture.
// Only send a press if the user actually drags or holds the pointer down.
function startPress(press){
  if(press!==activePointer||press.sent)return;
  press.sent=true;
  sendPointer("down",press.origin);
}
function displaced(e,press){
  return Math.hypot(e.clientX-press.x,e.clientY-press.y)>3;
}
screenStage.onpointerdown=e=>{
  if(e.button!==0||!e.isPrimary||!screenPage||screenImage.hidden)return;
  if(activePointer)cancelPointer();
  e.preventDefault();
  const origin=point(e);
  const press=activePointer={id:e.pointerId,x:e.clientX,y:e.clientY,origin,last:origin,sent:false};
  try{screenStage.setPointerCapture(e.pointerId)}catch{
    // Window listeners still receive the release when pointer capture is unavailable.
  }
  pressTimeout=setTimeout(()=>startPress(press),160);
};
screenStage.onpointermove=e=>{
  if(!activePointer&&!screenImage.hidden&&e.pointerType==="mouse"&&performance.now()-lastHover>45){
    lastHover=performance.now();
    sendPointer("hover",point(e));
  }
};
window.addEventListener("pointermove",e=>{
  const press=activePointer;
  if(!press||press.id!==e.pointerId||(!press.moved&&!displaced(e,press)))return;
  press.moved=true;
  press.last=point(e);
  startPress(press);
  if(!pendingMove)pendingMove=requestAnimationFrame(()=>{
    pendingMove=0;
    if(activePointer===press)sendPointer("move",press.last);
  });
},true);
window.addEventListener("pointerup",e=>{
  const press=activePointer;
  if(!press||press.id!==e.pointerId)return;
  const moved=press.moved||displaced(e,press);
  if(moved)startPress(press);
  finishPointer();
  sendPointer(press.sent?"up":"click",moved?point(e):press.origin);
},true);
window.addEventListener("pointercancel",e=>{
  if(activePointer?.id===e.pointerId)cancelPointer();
},true);
// Some embedded browsers deliver a native click without pointer events.
// Do not resend a click already handled above, even if its receipt is delayed.
screenStage.onclick=e=>{
  if(e.button!==0||activePointer||performance.now()<ignoreClickUntil||screenImage.hidden)return;
  const rect=screenImage.getBoundingClientRect();
  if(e.clientX<rect.left||e.clientX>=rect.right||e.clientY<rect.top||e.clientY>=rect.bottom)return;
  sendPointer("click",point(e));
};
screenImage.addEventListener("wheel",e=>{
  if(activePointer!==null||e.ctrlKey||!e.deltaY||byId("live-viewport").classList.contains("enlarged"))return;
  e.preventDefault();
  sendPointer("wheel",point(e),Math.max(-680,Math.min(680,Math.round(e.deltaY*(e.deltaMode?30:1)))));
},{passive:false});
loginModal.oncancel=e=>{e.preventDefault();hideScreen()};
window.addEventListener("blur",cancelPointer);
window.addEventListener("pagehide",hideScreen);
let radarFocusTimer;
window.addEventListener("focus",()=>{
  clearTimeout(radarFocusTimer);
  radarFocusTimer=setTimeout(()=>{
    if(token&&currentUser&&!document.hidden&&!loginModal.open&&!byId("tab-radar").classList.contains("hidden")&&isManager())checkLogin(true);
  },500);
});
window.addEventListener("storage",event=>{
  if(token&&(event.key==="ktv_token"||event.key===null)&&!localStorage.getItem("ktv_token"))handleLogout();
});
document.addEventListener("visibilitychange",async()=>{
  if(!loginModal.open){
    if(!document.hidden&&["busy","checking","unknown"].includes(loginState)&&!byId("tab-radar").classList.contains("hidden"))checkLogin(true);
    return;
  }
  // A temporary switch to another app should not end the desktop lease.
  if(desktopMode){
    if(!document.hidden&&desktopConnected)checkLogin(true);
    return;
  }
  if(!byId("native-help").hidden&&streamSocket){
    if(!document.hidden)checkLogin(true);
    return;
  }
  if(document.hidden){stopStream();screenNote("暂停显示");return}
  await closing;
  if(loginModal.open)reconnectPreview();
});
setInterval(()=>{
  const active=!document.hidden&&(desktopMode?desktopConnected:screenPage);
  if(loginModal.open&&active&&activePointer===null&&!byId("check-login").disabled)checkLogin(true);
},3000);
