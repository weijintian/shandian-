let mediaLibrary=[];
const pic=id=>byId("pic-"+id);
function resetPictures(){
  mediaLibrary=[];
  setVenueOptions([]);
  for(const id of ["pic-key","pic-prompt","pic-title","lib-search"])byId(id).value="";
  for(const id of ["lib-items","quick-pics","pic-recent","asset-list"])byId(id).replaceChildren();
  selectedAssetIds.clear();
}
async function picConfig(admin){
  try{
    const info=await api("/api/video/images/config");
    pic("model").textContent=info.configured?info.model:"待配置";
    pic("go").disabled=!info.configured;
    if(admin&&isManager()){
      pic("origin").textContent=info.origin;
      pic("key").value="";
      pic("select").replaceChildren(new Option(info.model,info.model));
      pic("status").textContent=info.configured?"已加密保存 · 测试连接可刷新模型列表":"请填写密钥";
    }
  }catch(e){pic("model").textContent=e.message}
}
async function savePicture(save){
  pic("save").disabled=pic("test").disabled=true;
  pic("status").textContent="正在验证生图模型…";
  try{
    const result=await api("/api/video/images/config",{method:"POST",body:JSON.stringify({save,key:pic("key").value,model:pic("select").value})});
    pic("select").replaceChildren(...result.models.map(m=>new Option(m,m)));
    pic("select").value=result.model;
    if(save)pic("key").value="";
    pic("status").textContent=(save?"配置已保存":"连接正常")+" · "+result.models.length+" 个生图模型";
  }catch(e){pic("status").textContent=e.message}
  finally{pic("save").disabled=pic("test").disabled=false}
}
pic("test").onclick=()=>savePicture(false);
pic("save").onclick=()=>savePicture(true);
pic("prompt").oninput=()=>pic("count").textContent=pic("prompt").value.length+" / 30000";
for(const [label,kind,ratio,text] of [
  ["角色四视图","人物","16:9","成年东亚女性，28岁，黑色短发，红丝绒过膝晚礼服，黑色高跟鞋。左侧正脸肩部特写，右侧同一人物正面、侧面、背面全身三视图，发型服装一致，完整露出鞋跟。浅灰棚拍背景，无文字。"],
  ["人物出镜","人物","9:16","成熟优雅的成年门店主持人，香槟金礼服，手持麦克风，面带微笑看向镜头，站在暖光包厢入口，半身商业摄影，柔和轮廓光，无文字。"],
  ["包厢实景","门店","16:9","现代KTV包厢全景，弧形沙发、蓝紫色灯带、干净茶几，暖白顶灯，真实宽角摄影，无人无文字。"],
  ["活动海报","宣传图","9:16","竖版门店活动海报，金属麦克风和蓝紫舞台光束，标题「周末欢唱夜」，留出底部活动信息区域，简洁醒目。"]
]){
  const btn=document.createElement("button");btn.textContent=label;btn.className="btn btn-secondary btn-sm";
  btn.onclick=()=>{if(pic("prompt").value&&!confirm("替换当前图片提示词？"))return;
    pic("kind").value=kind;pic("ratio").value=ratio;pic("prompt").value=text;pic("prompt").oninput()};
  pic("presets").append(btn);
}
pic("go").onclick=async()=>{
  const prompt=pic("prompt").value.trim();
  if(!prompt)return showToast("请先填写图片提示词");
  if(!confirm("向图片中转站提交 1 张图片生成请求，可能产生费用。确认生成？"))return;
  pic("go").disabled=true;
  try{
    await api("/api/video/images",{method:"POST",body:JSON.stringify({prompt,title:pic("title").value,kind:pic("kind").value,ratio:pic("ratio").value})});
    pic("note").textContent="图片生成中，可在作品库查看";
    await loadVideoStudio();
  }catch(e){pic("note").textContent=e.message}
  finally{pic("go").disabled=false}
};
function pictureCard(t){
  const id=t.asset_ids?.[0];
  const preview=t.output_url?'<img class="pic-preview" src="'+escapeHtml(t.output_url)+'" alt="生成作品" loading="lazy"><button class="btn btn-primary btn-sm" onclick="usePicture('+Number(id)+')">用于视频</button> <a class="btn btn-secondary btn-sm" download href="'+escapeHtml(t.output_url)+'">下载原图</a> ':"";
  return preview+'<button class="btn btn-secondary btn-sm" onclick="reusePicture('+t.id+')">复用提示词</button>';
}
function recentPictures(tasks){
  const rows=tasks.filter(t=>t.mode==="picture").slice(0,3);
  pic("recent").innerHTML=rows.map(t=>'<div class="pic-entry"><strong>'+escapeHtml(t.title)+'</strong><p class="vf-tip">'+escapeHtml(t.error_msg||(t.status==="processing"?"正在生成，请稍候…":t.scene+" · "+t.target_platform))+"</p>"+pictureCard(t)+"</div>").join("")||'<p class="vf-tip">完成后可在这里预览图片，并一键带入视频。</p>';
  if(rows.length)pic("note").textContent=rows[0].status==="processing"?"正在生成，完成后自动刷新":rows[0].error_msg||"已保存至素材库";
}
function reusePicture(id){
  const t=studioCache.find(t=>t.id===id);
  if(!t)return;
  pic("prompt").value=t.ai_prompt;pic("prompt").oninput();
  pic("title").value=t.title;pic("ratio").value=t.target_platform;pic("kind").value=t.scene;
  switchVideoSub("picture");
}
async function usePicture(id){
  const asset=mediaLibrary.find(a=>a.id===id);
  if(!asset)return showToast("素材不存在，请刷新素材库");
  try{
    const res=await fetch(asset.file_url);
    if(!res.ok)throw Error("读取素材失败");
    const blob=await res.blob();
    if(blob.size>12*1024*1024)return showToast("主图最大 12 MB，请压缩后使用");
    await studioFile(new File([blob],asset.filename,{type:blob.type}));
    if(!studioImage)return;
    switchVideoSub("aigen");
    showToast("已设置视频主图");
  }catch(e){showToast(e.message)}
}
function useRemix(id){
  selectedAssetIds.add(id);switchVideoSub("remix");loadVideoStudio();
}
function renderLibrary(assets){
  mediaLibrary=assets;
  setVenueOptions(assets);
  byId("quick-pics").innerHTML=assets.filter(a=>a.media_type==="image").slice(0,4).map(a=>'<button title="用作视频主图" onclick="usePicture('+a.id+')"><img src="'+escapeHtml(a.file_url)+'" alt="'+escapeHtml(a.filename)+'"></button>').join("");
  filterAssets();
}
function filterAssets(){
  const kind=byId("lib-filter").value,q=byId("lib-search").value.toLowerCase();
  const assets=mediaLibrary.filter(a=>(kind==="全部素材"||a.tags===kind||a.media_type===({视频:"video",音频:"audio"})[kind])&&(a.filename+a.tags).toLowerCase().includes(q));
  byId("lib-items").innerHTML=assets.map(a=>{
    const img=a.media_type==="image",url=escapeHtml(a.file_url);
    const view=img?'<img loading="lazy" src="'+url+'" alt="">':a.media_type==="video"?'<video controls preload="metadata" src="'+url+'"></video>':'<audio controls src="'+url+'"></audio>';
    return '<article>'+view+'<strong>'+escapeHtml(a.filename)+'</strong><div class="vf-tip">'+escapeHtml(a.tags)+'</div><div class="flex-row">'+(img?'<button class="btn btn-primary btn-sm" onclick="usePicture('+a.id+')">用于视频</button>':'')+(a.media_type!=="audio"?'<button class="btn btn-secondary btn-sm" onclick="useRemix('+a.id+')">加入混剪</button>':'')+'<a download href="'+url+'">下载</a><button class="btn btn-secondary btn-sm" onclick="deleteAsset('+a.id+')">删除</button></div></article>';
  }).join("")||'<p class="vf-tip">暂无匹配素材</p>';
}
byId("lib-filter").onchange=byId("lib-search").oninput=filterAssets;
let uploadingMedia=false;
async function addMedia(files){
  if(uploadingMedia||!files.length)return;
  uploadingMedia=true;
  const tag=byId("lib-kind").value,errors=[];
  let done=0;
  for(const f of files){
    byId("lib-note").textContent="上传中 · "+f.name;
    try{
      if(f.size>150*1024*1024)throw Error("超过 150 MB");
      const fd=new FormData();fd.append("file",f);fd.append("tags",tag);
      await api("/api/video/assets/upload",{method:"POST",body:fd});done++;
    }catch(e){errors.push(f.name+" "+e.message)}
  }
  uploadingMedia=false;
  byId("lib-note").textContent="已上传 "+done+" 个素材 "+errors.join("；");
  await loadVideoStudio();
}
byId("lib-file").onchange=e=>{addMedia([...e.target.files]);e.target.value=""};
byId("lib-drop").ondragover=e=>e.preventDefault();
byId("lib-drop").ondrop=e=>{e.preventDefault();addMedia([...e.dataTransfer.files])};
