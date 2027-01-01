"""Image creation and local media library, independent from video credentials."""
import asyncio
import base64
import io
import json
import re
import uuid

import httpx
from fastapi import Depends, HTTPException
from PIL import Image, ImageOps
from pydantic import BaseModel, Field, SecretStr
from backend.config import UPLOAD_DIR
from backend.models import MediaAsset
from backend.video_relay import (DEFAULT, DATA_DIR, SessionLocal, router, protect,
    request, require_admin, get_current_user, destination, running, VideoTask, update)

IMAGE_KEY = DATA_DIR / "image-relay.dpapi"
IMAGE_MODEL = DATA_DIR / "image-model.txt"
image_lock = asyncio.Lock()
SIZES = {"16:9":"2048x1152","9:16":"1152x2048","1:1":"1024x1024"}


def model():
    return IMAGE_MODEL.read_text("utf8").strip() if IMAGE_MODEL.exists() else "gpt-image-2"


async def image_key():
    if not IMAGE_KEY.exists():
        raise HTTPException(422,"管理员尚未配置生图密钥")
    return await asyncio.to_thread(protect,IMAGE_KEY.read_text("ascii").strip())


class ImageSettings(BaseModel):
    key:SecretStr=SecretStr("")
    model:str="gpt-image-2"
    save:bool=False


@router.get("/images/config")
def image_config(user=Depends(get_current_user)):
    return dict(configured=IMAGE_KEY.exists(),model=model(),origin=DEFAULT)


@router.post("/images/config")
async def change_image_settings(body:ImageSettings,user=Depends(require_admin)):
    async with image_lock:
        key=body.key.get_secret_value().strip() or await image_key()
        if not re.fullmatch(r"[!-~]{8,512}",key):
            raise HTTPException(422,"请检查生图密钥格式")
        try:
            info=await request(DEFAULT,key,"/v1/models")
            models=[m["id"] for m in info["data"] if re.fullmatch(r"gpt-image-[\w.-]+",m.get("id",""))]
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(502,"无法读取生图模型列表，请检查连接")
        if not models:
            raise HTTPException(422,"当前密钥没有可用的 GPT 图片模型")
        selected=body.model if body.model in models else models[0]
        if body.save:
            cipher=await asyncio.to_thread(protect,key,True)
            for p,value in [(IMAGE_KEY,cipher),(IMAGE_MODEL,selected)]:
                tmp=p.with_suffix(".new")
                tmp.write_text(value,"utf8")
                tmp.replace(p)
        return dict(models=models,model=selected)


class Picture(BaseModel):
    prompt:str=Field(min_length=1,max_length=30000)
    title:str=Field(default="",max_length=120)
    kind:str="人物"
    ratio:str="16:9"


def checked_picture(raw):
    if len(raw)>25*1024*1024:
        raise HTTPException(422,"返回图片超过 25 MB")
    try:
        with Image.open(io.BytesIO(raw),formats=["PNG","JPEG","WEBP"]) as im:
            if im.width*im.height>24000000:
                raise ValueError
            im.load()
            out=io.BytesIO()
            ImageOps.exif_transpose(im).convert("RGB").save(out,"PNG")
            return out.getvalue()
    except Exception:
        raise HTTPException(502,"图片格式或尺寸不受支持")


async def get_image(item):
    if item.get("b64_json"):
        return base64.b64decode(item["b64_json"],validate=True)
    url=item.get("url","")
    if not url.startswith("https://pub-e12b7771cc13401ca0832583ab4e42ed.r2.dev/generated"):
        await asyncio.to_thread(destination,url)
    async with httpx.AsyncClient(timeout=60,trust_env=False,follow_redirects=False) as client:
        async with client.stream("GET",url) as response:
            response.raise_for_status()
            data=bytearray()
            async for part in response.aiter_bytes(131072):
                data.extend(part)
                if len(data)>25*1024*1024:
                    raise HTTPException(422,"返回图片过大")
            return bytes(data)


async def create_picture(i,body,selected,key):
    try:
        payload=dict(model=selected,prompt=body.prompt.strip(),size=SIZES[body.ratio],n=1)
        result=await request(DEFAULT,key,"/v1/images/generations",payload)
        raw=await get_image(result["data"][0])
        content=await asyncio.to_thread(checked_picture,raw)
        name=uuid.uuid4().hex+".png"
        path=UPLOAD_DIR/name
        with SessionLocal() as db:
            t=db.get(VideoTask,i)
            if not t:return
            t.output_url="/media/uploads/"+name
            a=MediaAsset(filename=t.title+".png",stored_name=name,file_url=t.output_url,media_type="image",
                         tags=body.kind,file_size=len(content),uploaded_by=t.created_by)
            db.add(a)
            db.flush()
            t.status="completed"
            t.source_asset_ids_json=json.dumps([a.id])
            path.write_bytes(content)
            db.commit()
    except HTTPException as exc:
        update(i,"failed",exc.detail)
    except Exception:
        update(i,"failed","图片生成或取回失败，请先核对中转站记录，避免重复付费")


@router.post("/images")
async def submit_image(body:Picture,user=Depends(get_current_user)):
    if not body.prompt.strip() or body.kind not in ("人物","门店","宣传图") or body.ratio not in SIZES:
        raise HTTPException(422,"请填写提示词并选择图片类型和画幅")
    async with image_lock:
        key=await image_key()
        with SessionLocal() as db:
            if db.query(VideoTask).filter_by(mode="picture",status="processing",created_by=user.display_name).first():
                raise HTTPException(409,"已有图片生成中，请在作品库查看")
            t=VideoTask(title=body.title.strip() or body.prompt.strip()[:24],mode="picture",scene=body.kind,
                        status="processing",ai_prompt=body.prompt.strip(),created_by=user.display_name,target_platform=body.ratio)
            db.add(t)
            db.commit()
            i=t.id
        job=asyncio.create_task(create_picture(i,body,model(),key))
        running.add(job)
        job.add_done_callback(running.discard)
        return {"id":i}
