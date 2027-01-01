"""Video relay. Only the configured origin receives its bearer token."""
import asyncio
import base64
import ipaddress
import json
import os
import re
import socket
import subprocess
import time
import uuid
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, SecretStr
from sqlalchemy import Column, Integer, String
from backend.auth import get_current_user, require_admin
from backend.config import DATA_DIR, OUTPUT_DIR
from backend.database import Base, SessionLocal
from backend.models import VideoTask

router = APIRouter(prefix="/api/video")
DEFAULT = "https://189.24.68.238"
MODEL = "grok-imagine-video"
CONFIG = DATA_DIR / "video-relay.json"
INITIAL = DATA_DIR / "video-relay.dpapi"
lock = asyncio.Lock()


class Job(Base):
    __tablename__ = "relay_video_jobs"
    id = Column(Integer, primary_key=True)
    remote = Column(String(192), default="")
    origin = Column(String(512))
    model = Column(String(128))
    started = Column(Integer)
    owner = Column(Integer)
    params = Column(String(32))


def protect(value, encrypt=False):
    # Pass secrets through stdin, never command line, logs or API responses.
    if os.name != "nt":
        raise HTTPException(503, "当前版本仅支持 Windows 本机加密存储")
    action = ("ConvertFrom-SecureString (ConvertTo-SecureString $v -AsPlainText -Force)" if encrypt else
              "([pscredential]::new('relay', (ConvertTo-SecureString $v))).GetNetworkCredential().Password")
    proc = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                           "$ErrorActionPreference='Stop';$v=[Console]::ReadLine();"+action],
                          input=value+"\n", text=True, capture_output=True, timeout=15,
                          creationflags=subprocess.CREATE_NO_WINDOW)
    if proc.returncode or not proc.stdout.strip():
        raise HTTPException(503, "本机无法读取视频密钥，请管理员重新配置")
    return proc.stdout.strip()


def config():
    if CONFIG.exists():
        return json.loads(CONFIG.read_text("utf8"))
    return dict(origin=DEFAULT, model=MODEL, models=[MODEL],
                cipher=INITIAL.read_text("ascii").strip() if INITIAL.exists() else "")


def public(cfg):
    return dict(origin=cfg["origin"], model=cfg["model"], models=cfg["models"], configured=bool(cfg["cipher"]))


def destination(url, origin=False):
    try:
        u=urlsplit(url)
        if (u.scheme!="https" or not u.hostname or u.username is not None or u.password is not None
            or u.fragment or u.port not in (None,443) or "\\" in url
            or (origin and (u.path not in ("","/","/v1","/v1/") or u.query))):
            raise ValueError
        addresses=socket.getaddrinfo(u.hostname,443,type=socket.SOCK_STREAM)
        if not addresses or not all(ipaddress.ip_address(a[4][0]).is_global for a in addresses):
            raise ValueError
        return "https://"+u.netloc
    except (ValueError,OSError,UnicodeError):
        raise HTTPException(422,"请使用可访问的公网 HTTPS 地址")


async def request(origin,key,path,payload=None):
    if not key:
        raise HTTPException(422,"请先在门店与 AI 设置配置视频密钥")
    if await asyncio.to_thread(destination,origin,True)!=origin:
        raise HTTPException(422,"视频服务地址异常")
    async with httpx.AsyncClient(base_url=origin,follow_redirects=False,trust_env=False,timeout=120 if payload else 20) as client:
        kw=dict(headers={"Authorization":"Bearer "+key})
        r=await client.get(path,**kw) if payload is None else await client.post(path,json=payload,**kw)
    if not r.is_success:
        msg={401:"密钥无效",403:"没有该模型权限",402:"余额不足",429:"请求过多或额度不足",
             400:"模型或素材参数不被接受",422:"请检查提示词与素材格式",404:"接口或任务不存在"}.get(r.status_code,"服务暂不可用")
        raise HTTPException(502,f"中转站 {r.status_code} · {msg}")
    data=r.json()
    if not isinstance(data,dict) or data.get("error"):
        raise HTTPException(502,"中转站返回异常，请检查任务记录")
    return data


class Settings(BaseModel):
    origin:str
    key:SecretStr=SecretStr("")
    model:str=MODEL
    save:bool=False


@router.get("/relay")
def read_settings(user=Depends(get_current_user)):
    value=public(config())
    if user.role!="admin":
        value.pop("origin")
    return value


@router.post("/relay")
async def settings(body:Settings,user=Depends(require_admin)):
    async with lock:
        cfg=config()
        origin=await asyncio.to_thread(destination,body.origin.strip(),True)
        key=body.key.get_secret_value().strip()
        if origin!=cfg["origin"] and key and cfg["cipher"]:
            if key==await asyncio.to_thread(protect,cfg["cipher"]):
                raise HTTPException(422,"请为新地址使用独立密钥")
        if not key and origin!=cfg["origin"]:
            raise HTTPException(422,"更换地址须同时填写新密钥")
        if key and not re.fullmatch(r"[!-~]{8,512}",key):
            raise HTTPException(422,"密钥格式不正确")
        try:
            cipher=await asyncio.to_thread(protect,key,True) if key else cfg["cipher"]
            if not key and cipher:
                key=await asyncio.to_thread(protect,cipher)
            data=await request(origin,key,"/v1/models")
            models=[m["id"] for m in data["data"] if isinstance(m,dict) and
                    re.fullmatch(r"grok-imagine-video[\w.-]*",str(m.get("id","")))]
            if not models:
                raise HTTPException(422,"未找到支持的 Grok 视频模型")
            result=dict(origin=origin,cipher=cipher,models=models,model=body.model if body.model in models else models[0])
            if body.save:
                with SessionLocal() as db:
                    if db.query(Job).join(VideoTask,Job.id==VideoTask.id).filter(VideoTask.status.in_(["queued","processing"])).first():
                        raise HTTPException(409,"请等待视频生成结束再修改连接")
                tmp=CONFIG.with_suffix(".tmp")
                tmp.write_text(json.dumps(result),"utf8")
                tmp.replace(CONFIG)
                INITIAL.unlink(missing_ok=True)
            return public(result)
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(502,"连接测试失败，请检查证书、网络和模型列表")


class Video(BaseModel):
    title:str=""
    prompt:str
    ratio:str="9:16"
    duration:int=5
    image:str=""
    references:list[int]=[]
    venue:int=0


def payload(body,model):
    if not 1<=len(body.prompt.strip())<=30000 or body.ratio not in ("9:16","16:9","1:1") or body.duration not in (5,10):
        raise HTTPException(422,"请填写 1 至 30000 字提示词，并检查画幅与时长")
    data=dict(model=model,prompt=body.prompt.strip(),duration=body.duration,aspect_ratio=body.ratio)
    if body.image:
        try:
            if len(body.image)>7000000 or not body.image.startswith("data:image/jpeg;base64,"):
                raise ValueError
            raw=base64.b64decode(body.image.split(",",1)[1],validate=True)
            if not raw.startswith(b"\xff\xd8\xff") or not raw.endswith(b"\xff\xd9"):
                raise ValueError
        except ValueError:
            raise HTTPException(422,"参考图格式不正确或超过 5 MB")
        data["image"]={"url":body.image}
    return data


async def download(url,task_id):
    # This provider also returns a relative video.url. Prefer its signed HTTPS output.
    if urlsplit(url).netloc!="pub-e12b7771cc13401ca0832583ab4e42ed.r2.dev" or not url.startswith("https://pub-e12b7771cc13401ca0832583ab4e42ed.r2.dev/generated"):
        await asyncio.to_thread(destination,url)
    name=f"relay-{task_id}-{uuid.uuid4().hex}.mp4"
    target=OUTPUT_DIR/name
    temp=DATA_DIR/(name+".part")
    try:
        async with httpx.AsyncClient(timeout=90,follow_redirects=False,trust_env=False) as client:
            async with client.stream("GET",url) as response:
                if response.status_code!=200:
                    raise HTTPException(502,"成片下载失败，请检查中转站文件链接")
                with temp.open("wb") as f:
                    async for block in response.aiter_bytes(131072):
                        if f.tell()+len(block)>200*1024*1024:
                            raise HTTPException(502,"成片超过 200 MB")
                        f.write(block)
        with temp.open("rb") as f:
            if f.read(12)[4:8]!=b"ftyp" or temp.stat().st_size<1024:
                raise HTTPException(502,"返回内容不是可识别的 MP4 文件")
        temp.replace(target)
        return "/media/outputs/"+name
    finally:
        temp.unlink(missing_ok=True)


def update(i,status,error="",url="",remote=None):
    with SessionLocal() as db:
        t=db.get(VideoTask,i)
        if not t:return
        t.status,t.error_msg,t.output_url=status,error,url
        if remote:db.get(Job,i).remote=remote
        db.commit()


def split_story(text,count):
    if count==1:return [text]
    parts=re.split(r"(?m)^---[ \t]*\r?$",text)
    if len(parts)==1:
        parts=[]
        for n in range(count-1):
            pos=len(text)//(count-n)
            split=max((text.rfind(mark,max(0,pos//2),pos+1)+1 for mark in "。！？；\n."),default=0) or pos
            parts.append(text[:split])
            text=text[split:]
        parts.append(text)
    if len(parts)!=count or not all(p.strip() for p in parts):
        raise HTTPException(422,f"请用单独一行 --- 分成 {count} 段，每段均需填写提示词")
    return [p.strip() for p in parts]


def shots(body):
    if body.duration not in (5,10,20,30) or len(body.prompt)>30000:
        raise HTTPException(422,"请检查时长或将提示词控制在 30000 字内")
    count=max(1,body.duration//10)
    text=body.prompt.strip()
    if not text:raise HTTPException(422,"请填写画面提示词")
    prompts=[text]
    if count>1:
        explicit=re.split(r"(?m)^---[ \t]*\r?$",text)
        if len(explicit)==count and all(p.strip() for p in explicit):
            prompts=[p.strip() for p in explicit]
        elif len(text)<29000:
            phases=["开场，展示环境与主体，镜头平稳引入","延续场景，展示主体互动与细节","延续场景，聚焦重点并自然收尾"]
            prompts=[]
            for n in range(count):
                phase=phases[-1] if n==count-1 else phases[n]
                prompts.append(f"以下是完整创作要求，只拍摄其中第 {10*n}–{10*n+10} 秒。{phase}。沿用相同人物、服装、场景和光线。不要显示时间码。\n{text}")
        else:
            prompts=split_story(text.replace("\n---","\n"),count)
    if body.venue:
        if count<2 or body.references:raise HTTPException(422,"门店插镜仅支持 20 秒或 30 秒视频")
        body=body.model_copy(update={"references":[0,body.venue]+[0]*(count-2)})
    if body.references and len(body.references)!=count:
        raise HTTPException(422,"请为每个分段指定参考素材或选择沿用主图")
    result=[]
    for index,text in enumerate(prompts):
        ref=body.references[index] if body.references else 0
        if count>1:
            if body.venue and index==1:
                guide="本段为门店实拍空镜，以本段参考图的空间布局和陈设为准，不出现人物。承接前段运镜方向，缓慢推进，末尾稳定停留。"
            elif body.venue and index==0:
                guide="本段展示主角和环境，结尾将视线引向门店内部，为门店空镜留出自然切点。"
            elif body.venue:
                guide="从门店细节切回主图主体，保持原造型和空间方向，稳定收尾。"
            else:
                guide="保持各段灯光色温和运镜方向一致，首尾各留半秒稳定画面，不做淡出或黑场。"
            if body.image and not ref:
                guide+="如主图含人物，严格保留其五官、发型、服饰和配饰，不更换身份。"
            if body.venue or "---" not in body.prompt:
                text=guide+"\n"+text
        image=body.image
        if ref:
            from backend.models import MediaAsset
            from backend.config import UPLOAD_DIR
            from PIL import Image,ImageOps
            import io
            with SessionLocal() as db:
                asset=db.get(MediaAsset,ref)
                if not asset or asset.media_type!="image" or not (UPLOAD_DIR/asset.stored_name).is_file():
                    raise HTTPException(422,"参考图片不存在，请重新选择")
                with Image.open(UPLOAD_DIR/asset.stored_name) as src:
                    if src.width*src.height>24000000:raise HTTPException(422,"图片尺寸太大")
                    im=ImageOps.exif_transpose(src).convert("RGB")
                    im.thumbnail((1600,1600))
                    out=io.BytesIO()
                    im.save(out,"JPEG",quality=91)
                    image="data:image/jpeg;base64,"+base64.b64encode(out.getvalue()).decode()
        result.append(body.model_copy(update=dict(duration=min(10,body.duration),prompt=text,image=image)))
    return result


def join_video(urls):
    from backend.agents.video_agent import ffmpeg_path
    import tempfile
    from pathlib import Path
    name="story-"+uuid.uuid4().hex+".mp4"
    with tempfile.TemporaryDirectory(dir=DATA_DIR) as folder:
        tmp=Path(folder)/name
        binary=ffmpeg_path()
        args=[binary,"-v","error","-y"]
        flags=getattr(subprocess,"CREATE_NO_WINDOW",0)
        filters=[]
        inputs=[]
        size=None
        for n,url in enumerate(urls):
            src=OUTPUT_DIR/url.split("/")[-1]
            info=subprocess.run([binary,"-hide_banner","-i",str(src)],capture_output=True,
                                timeout=15,creationflags=flags).stderr.decode(errors="replace")
            match=re.search(r"Video:.*?\b(\d{2,5})x(\d{2,5})\b",info)
            if not match:raise HTTPException(502,"无法读取视频片段，请在作品库查看已完成的内容")
            if not size:
                w,h=[int(x)//2*2 for x in match.groups()]
                size=f"{w}:{h}"
            args.extend(["-i",str(src)])
            filters.append(f"[{n}:v:0]scale={size}:force_original_aspect_ratio=decrease,pad={size}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=30,tpad=stop_mode=clone:stop_duration=10,trim=duration=10,setpts=PTS-STARTPTS[v{n}]")
            sound=f"[{n}:a:0]aresample=48000,aformat=channel_layouts=stereo,apad" if "Audio:" in info else "anullsrc=r=48000:cl=stereo"
            filters.append(f"{sound},atrim=duration=10,asetpts=PTS-STARTPTS[a{n}]")
            inputs.append(f"[v{n}][a{n}]")
        filters.append("".join(inputs)+f"concat=n={len(urls)}:v=1:a=1[video][audio]")
        args.extend(["-filter_complex",";".join(filters),"-map","[video]","-map","[audio]",
                     "-c:v","libx264","-crf","17","-preset","veryfast","-pix_fmt","yuv420p",
                     "-c:a","aac","-b:a","192k","-movflags","+faststart",str(tmp)])
        subprocess.run(args,capture_output=True,timeout=300,check=True,creationflags=flags)
        tmp.replace(OUTPUT_DIR/name)
    return "/media/outputs/"+name


async def one_clip(i,origin,key,model,body,remote,start,progress):
    result=await request(origin,key,"/v1/videos/generations",payload(body,model)) if body else {}
    body=None
    while True:
        obj=result.get("data") or result
        if isinstance(obj,list):obj=obj[0]
        status=str(obj.get("status","")).lower()
        if status in ("failed","error","cancelled","canceled","expired","rejected"):
            raise HTTPException(502,"云端生成失败或已取消，请核对素材和额度")
        video=obj.get("video") or {}
        url=obj.get("video_url") or obj.get("output_url") or obj.get("url") or (video.get("url") if isinstance(video,dict) else video)
        if url and status not in ("queued","pending","running","processing","in_progress"):
            return await download(url,i)
        if not remote:
            remote=str(obj.get("request_id") or obj.get("id") or obj.get("task_id") or "")
            if not re.fullmatch(r"[a-zA-Z0-9_-]{1,192}",remote):
                raise HTTPException(502,"未收到任务编号，请先核对云端记录")
            update(i,"queued",progress,remote=remote)
        if time.time()-start>1200:
            raise HTTPException(504,"等待超过 20 分钟，请先核对中转站记录")
        await asyncio.sleep(6)
        try:
            result=await request(origin,key,"/v1/videos/"+remote)
        except (httpx.TimeoutException,httpx.NetworkError):
            continue
        if result.get("status") in ("processing","in_progress","running"):update(i,"processing",progress)


async def generate(i,body=None):
    try:
        with SessionLocal() as db:
            j=db.get(Job,i)
            origin,remote,start,model=j.origin,j.remote,j.started,j.model
        cfg=config()
        if origin!=cfg["origin"] or not cfg["cipher"]:
            raise HTTPException(409,"视频连接已更改，请核对原任务")
        key=await asyncio.to_thread(protect,cfg["cipher"])
        if not remote and not body:
            raise HTTPException(409,"提交期间服务重启，请核对中转站记录，避免重复付费")
        clips=body or [None]
        urls=[]
        for index,clip in enumerate(clips):
            progress=f"正在生成 {len(clips)*10} 秒视频 · {index+1}/{len(clips)}" if len(clips)>1 else ""
            update(i,"processing",progress)
            url=await one_clip(i,origin,key,model,clip,remote if not index else "",int(time.time()) if clip else start,progress)
            urls.append(url)
            if len(clips)>1:
                with SessionLocal() as db:
                    db.get(VideoTask,i).captions_tags=json.dumps(urls)
                    db.commit()
        if len(urls)>1:
            update(i,"processing","正在合成完整视频…")
            result=await asyncio.to_thread(join_video,urls)
        else:
            result=urls[0]
        update(i,"completed",url=result)
    except HTTPException as exc:
        update(i,"failed",exc.detail)
    except Exception:
        update(i,"failed","未确认生成结果，请检查中转站任务记录，避免重复付费")


running=set()
def start(i,body=None):
    job=asyncio.create_task(generate(i,body))
    running.add(job)
    job.add_done_callback(running.discard)


def ready_parts(t,j):
    if not j or t.mode!="relay" or t.scene!="分段视频":return []
    match=re.search(r"· (20|30) 秒$",j.params or "")
    if not match:return []
    try:parts=json.loads(t.captions_tags or "[]")
    except ValueError:return []
    if not isinstance(parts,list) or len(parts)!=int(match[1])//10:return []
    for url in parts:
        if not isinstance(url,str) or not re.fullmatch(rf"/media/outputs/relay-{t.id}-[0-9a-f]{{32}}[.]mp4",url):return []
        path=OUTPUT_DIR/url.split("/")[-1]
        if not path.is_file() or path.is_symlink():return []
    return parts if len(set(parts))==len(parts) else []


async def merge_saved(i,parts):
    try:
        result=await asyncio.to_thread(join_video,parts)
        update(i,"completed",url=result)
    except Exception:
        update(i,"failed","本地合成失败，请检查片段与可用磁盘空间，可再次合成。")


def schedule_merge(i,parts):
    task=asyncio.create_task(merge_saved(i,parts))
    running.add(task)
    task.add_done_callback(running.discard)


@router.post("/relay/{i}/merge")
async def retry_merge(i:int,user=Depends(get_current_user)):
    async with lock:
        with SessionLocal() as db:
            t,j=db.get(VideoTask,i),db.get(Job,i)
            if not j or j.owner!=user.id or not t:raise HTTPException(404,"未找到作品")
            parts=ready_parts(t,j)
            if not parts:raise HTTPException(409,"片段不完整，请先核对云端任务")
            if not db.query(VideoTask).filter_by(id=i,status="failed").update(dict(status="processing",error_msg="正在本地合成…")):
                raise HTTPException(409,"任务状态已变化，请刷新作品库")
            db.commit()
        schedule_merge(i,parts)
        return {"id":i}


def resume():
    with SessionLocal() as db:
        saved=[]
        for t,j in db.query(VideoTask,Job).join(Job,Job.id==VideoTask.id).filter(
                VideoTask.scene=="分段视频",VideoTask.status.in_(["processing","queued"])):
            parts=ready_parts(t,j)
            if parts:saved.append((t.id,parts))
        db.query(VideoTask).filter(VideoTask.mode.in_(["picture","relay"]),VideoTask.status.in_(["processing","queued"]),
            (VideoTask.mode=="picture") | (VideoTask.scene=="分段视频")).update(dict(status="failed",error_msg="服务重启，任务中断。请核对已提交的云端记录，不会自动重复扣费。"))
        db.commit()
        for (i,) in db.query(Job.id).join(VideoTask,Job.id==VideoTask.id).filter(VideoTask.status.in_(["queued","processing"])):
            start(i)
        for i,parts in saved:
            update(i,"processing","正在恢复本地合成…")
            schedule_merge(i,parts)


@router.post("/relay/generate")
async def submit(body:Video,user=Depends(get_current_user)):
    async with lock:
        cfg=config()
        if not cfg["cipher"]:raise HTTPException(422,"请管理员先配置视频中转站")
        clips=await asyncio.to_thread(shots,body)
        for clip in clips:payload(clip,cfg["model"])
        with SessionLocal() as db:
            if db.query(Job).join(VideoTask,Job.id==VideoTask.id).filter(Job.owner==user.id,VideoTask.status.in_(["queued","processing"])).first():
                raise HTTPException(409,"已有视频正在生成，请到作品库查看")
            t=VideoTask(title=body.title.strip()[:120] or body.prompt.strip()[:28],mode="relay",scene="分段视频" if len(clips)>1 else "图生视频" if clips[0].image else "文生视频",
                        ai_prompt=body.prompt.strip(),status="processing",created_by=user.display_name)
            db.add(t)
            db.flush()
            i=t.id
            db.add(Job(id=i,origin=cfg["origin"],model=cfg["model"],owner=user.id,started=int(time.time()),params=f"{body.ratio} · {body.duration} 秒"))
            db.commit()
        start(i,clips)
        return {"id":i}

