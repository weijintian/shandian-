const vf=id=>document.getElementById("vf-"+id);
function resetStudio(){
  resultId=null;renderResult(null);resetPictures();clearTimeout(studioTimer);studioCache=[];imageVersion++;
  vf("key").value="";imagePreview("");writePrompt("");
  byId("aigen-title").value="";byId("video-tasks-list").replaceChildren();
}
let studioCache=[], studioTimer, studioImage="", imageVersion=0, studioReady=false, sendingVideo=false;
const videoPrompt=document.getElementById("aigen-prompt");
function writePrompt(text){
  videoPrompt.value=text.slice(0,30000);
  vf("count").textContent=videoPrompt.value.length+" / 30000";
}
videoPrompt.oninput=()=>vf("count").textContent=videoPrompt.value.length+" / 30000";
for(const [name,text] of Object.entries({
  "门店探店":"傍晚的门店入口，镜头平稳穿过大门，暖光沿走廊逐渐亮起，最后停在精心布置的包厢全景。真实摄影，保留原有装修，不添加文字。",
  "包厢展示":"从桌上的金属麦克风缓慢拉远，露出深蓝丝绒沙发与弧形灯带，蓝紫色光影轻轻掠过桌面。稳定广角镜头，无人物，无文字。",
  "生日布置":"从点亮的蛋糕蜡烛开始，镜头向右环绕，展现气球、礼盒和暖色串灯。柔和浅景深，保留参考图的空间布局，无文字。"
})){
  const b=document.createElement("button");
  b.textContent=name;
  b.onclick=()=>{if(!videoPrompt.value||confirm("用模板替换当前提示词？"))writePrompt(text)};
  vf("presets").append(b);
}
function imagePreview(src,name){
  studioImage=src;
  vf("image").hidden=!src;
  if(src)vf("image").src=src;else vf("image").removeAttribute("src");
  vf("empty").hidden=!!src;
  vf("remove").hidden=!src;
  vf("filename").textContent=name||"留空即可使用文字生成视频";
  vf("mode").textContent=src?"图生视频":"文生视频";
}
async function studioFile(file){
  if(!file)return;
  const version=++imageVersion;
  vf("submit").disabled=true;
  try{
    if(!["image/jpeg","image/png","image/webp"].includes(file.type)||file.size>12*1024*1024)throw Error("请选择 12 MB 内的 JPG、PNG 或 WebP 图片");
    const img=await createImageBitmap(file);
    if(version!==imageVersion){img.close();return}
    const canvas=document.createElement("canvas"), scale=Math.min(1,1600/Math.max(img.width,img.height));
    canvas.width=Math.max(1,Math.round(img.width*scale));canvas.height=Math.max(1,Math.round(img.height*scale));
    const ctx=canvas.getContext("2d");ctx.fillStyle="#fff";ctx.fillRect(0,0,canvas.width,canvas.height);
    ctx.drawImage(img,0,0,canvas.width,canvas.height);img.close();
    imagePreview(canvas.toDataURL("image/jpeg",.91),file.name);
  }catch(e){if(version===imageVersion){imagePreview("");showToast(e.message||"图片读取失败")}}
  finally{if(version===imageVersion)vf("submit").disabled=!studioReady||sendingVideo||videoBusy}
}
vf("drop").onclick=()=>vf("file").click();
vf("file").onchange=e=>{studioFile(e.target.files[0]);e.target.value=""};
vf("drop").ondragover=e=>e.preventDefault();
vf("drop").ondrop=e=>{e.preventDefault();studioFile(e.dataTransfer.files[0])};
vf("remove").onclick=()=>{imageVersion++;imagePreview("");vf("submit").disabled=!studioReady||sendingVideo||videoBusy};
function fillModels(c){
  vf("select").replaceChildren(...c.models.map(m=>new Option(m,m)));
  vf("select").value=c.model;
}
async function videoConfig(admin){
  try{
    const c=await api("/api/video/relay");
    studioReady=c.configured;
    vf("model").textContent=c.configured?"当前模型 · "+c.model:"请管理员先配置视频中转站";
    vf("submit").disabled=!studioReady||sendingVideo||videoBusy;
    if(admin&&isManager()){
      vf("key").value="";vf("origin").value=c.origin;fillModels(c);
      vf("status").textContent=c.configured?"密钥已加密保存。更换地址时需填写新密钥。":"尚未配置";
    }
  }catch(e){vf(admin?"status":"model").textContent=e.message}
}
async function saveVideoConnection(save){
  vf("check").disabled=vf("save").disabled=true;
  vf("status").textContent="正在验证模型列表…";
  try{
    const c=await api("/api/video/relay",{method:"POST",body:JSON.stringify({origin:vf("origin").value,key:vf("key").value,model:vf("select").value||"grok-imagine-video",save})});
    fillModels(c);
    if(save)vf("key").value="";
    vf("status").textContent=(save?"配置已保存":"连接正常，尚未保存")+" · 可用视频模型 "+c.models.length+" 个";
  }catch(e){vf("status").textContent=e.message}
  finally{vf("check").disabled=vf("save").disabled=false}
}
vf("check").onclick=()=>saveVideoConnection(false);
vf("save").onclick=()=>saveVideoConnection(true);
vf("submit").onclick=async()=>{
  const prompt=videoPrompt.value.trim();
  if(!prompt){videoPrompt.focus();return showToast("请描述你想生成的画面")}
  if(sendingVideo||!studioReady)return;
  const duration=Number(vf("duration").value),ratio=vf("ratio").value;
  const count=Math.max(1,duration/10);
  const venue=duration>=20?Number(vf("venue").value):0;
  if(!confirm("生成一条 "+duration+" 秒视频？将发送提示词"+(studioImage?"和主图":"")+(venue?"及门店空镜图（第 2 段）":"")+"，按 "+count+" 次生成计费。"))return;
  sendingVideo=true;vf("submit").disabled=true;
  try{
    const task=await api("/api/video/relay/generate",{method:"POST",body:JSON.stringify({title:byId("aigen-title").value,prompt,duration,ratio,image:studioImage,venue})});
    resultId=task.id;
    renderResult({status:"processing"});
    vf("result").scrollIntoView({block:"nearest",behavior:"smooth"});
    loadVideoStudio().catch(()=>studioTasks([{mode:"relay",id:resultId,status:"processing",mine:true}]));

  }catch(e){showToast(e.message)}
  finally{sendingVideo=false;vf("submit").disabled=!studioReady||videoBusy}
};
let resultId=null,videoBusy=false;
function setVenueOptions(assets){
  const select=vf("venue"),old=select.value;
  select.replaceChildren(new Option("继续沿用主图","0"));
  for(const a of assets.filter(a=>a.media_type==="image")){
    const option=new Option(a.filename,String(a.id));
    option.dataset.url=a.file_url;
    select.add(option);
  }
  select.value=[...select.options].some(o=>o.value===old)?old:"0";
  venuePlan();
}
function venuePlan(){
  const seconds=Number(vf("duration").value),select=vf("venue"),img=vf("room-preview");
  vf("venue-box").hidden=seconds<20;
  if(seconds<20)select.value="0";
  const url=select.selectedOptions[0]?.dataset.url;
  img.hidden=!url;
  if(url)img.src=url;else img.removeAttribute("src");
  vf("story").textContent=url?(seconds===30?"主场景 → 门店空镜 → 回到主场景":"主场景 → 门店空镜收尾"):"默认各段沿用同一主图。可从素材库选一张门店实拍图，插入 10 秒空镜。";
}
vf("venue").onchange=venuePlan;
function durationLabel(){
  venuePlan();
  const seconds=Number(vf("duration").value);
  vf("cost").textContent=seconds>10?"自动合成一条 "+seconds+" 秒视频，按 "+seconds/10+" 次生成计费。":"按中转站规则计费，完成后在这里预览。";
  vf("submit").textContent=videoBusy?"正在制作视频…":"生成 "+seconds+" 秒视频";
}
vf("duration").onchange=durationLabel;
durationLabel();
function renderResult(task){
  const panel=vf("result"),player=vf("player"),link=vf("download");
  panel.hidden=!task;
  videoBusy=!!task&&["queued","processing"].includes(task.status);
  durationLabel();
  if(!sendingVideo)vf("submit").disabled=!studioReady||videoBusy;
  const url=task?.status==="completed"&&task.output_url?.startsWith("/media/outputs/")?task.output_url:"";
  player.hidden=link.hidden=!url;
  if(url){
    if(player.getAttribute("src")!==url)player.src=url;
    link.href=url;
  }else{
    link.removeAttribute("href");
    if(player.hasAttribute("src")){player.pause();player.removeAttribute("src");player.load()}
  }
  if(!task)return;
  panel.dataset.state=videoBusy?"busy":task.status;
  vf("progress").textContent=url?"成片已就绪":task.error_msg||(task.status==="queued"?"正在排队…":"正在生成视频…");
}
function studioTasks(tasks){
  const own=tasks.filter(t=>t.mode==="relay"&&t.mine);
  const latest=own.find(t=>t.id===resultId)||own[0];
  if(latest){resultId=latest.id;renderResult(latest)}
  else if(!resultId)renderResult(null);

  studioCache=tasks;recentPictures(tasks);
  clearTimeout(studioTimer);
  const busy=tasks.some(t=>["picture","relay"].includes(t.mode)&&["queued","processing"].includes(t.status));
  if(busy)studioTimer=setTimeout(async function poll(){
    if(!currentUser||byId("tab-video").classList.contains("hidden"))return;
    try{
      const next=await api("/api/video/tasks");
      if(next.some(t=>{const prev=studioCache.find(x=>x.id===t.id);return !prev||prev.status!==t.status||prev.error_msg!==t.error_msg}))await loadVideoStudio();
      else studioTimer=setTimeout(poll,3000);
    }catch(e){if(currentUser)studioTimer=setTimeout(poll,12000)}
  },3000);
}
async function mergeSaved(id){
  try{
    await api("/api/video/relay/"+id+"/merge",{method:"POST"});
    resultId=id;
    await loadVideoStudio();
  }catch(e){showToast(e.message)}
}
function studioCard(t){
  const parts=[];
  if(t.mode==="picture")return pictureCard(t);
  if(t.mode==="relay"&&t.status==="failed"&&t.captions_tags){
    try{JSON.parse(t.captions_tags).forEach((url,i)=>{if(url.startsWith("/media/outputs/"))parts.push('<a class="btn btn-secondary btn-sm" download href="'+escapeHtml(url)+'">下载第 '+(i+1)+' 段</a>')})}catch{}
  }
  if(t.can_merge)
    parts.push('<button class="btn btn-primary btn-sm" onclick="mergeSaved('+Number(t.id)+')">重新合成 · 不扣费</button>');
  if(t.relay_info)parts.push('<p class="vf-tip">'+escapeHtml(t.relay_info)+'</p>');
  if(t.ai_prompt)parts.push('<p class="vf-tip">'+escapeHtml(t.ai_prompt)+'</p><button class="btn btn-secondary btn-sm" onclick="reuseVideo('+t.id+')">复用提示词</button>');
  if(t.mode==="script"&&t.storyboard?.length)parts.push('<button class="btn btn-secondary btn-sm" onclick="reuseVideo('+t.id+')">用分镜生成视频</button>');
  if(t.output_url?.startsWith("/media/outputs/"))parts.push(' <a class="btn btn-primary btn-sm" download href="'+escapeHtml(t.output_url)+'">下载成片</a>');
  return parts.join("");
}
function reuseVideo(id){
  const t=studioCache.find(t=>t.id===id);
  if(!t)return;
  vf("venue").value="0";
  writePrompt(t.ai_prompt||t.storyboard.map(s=>s.ai_video_prompt||s.visual).join("。"));
  byId("aigen-title").value=t.title;
  vf("remove").click();
  const duration=t.relay_info?.match(/(5|10|20|30) 秒/);
  if(duration)vf("duration").value=duration[1];
  const ratio=t.relay_info?.match(/9:16|16:9|1:1/);
  if(ratio)vf("ratio").value=ratio[0];
  durationLabel();
  switchVideoSub("aigen");
}
