import json
import uuid
from pathlib import Path
from typing import List, Optional
from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, Form
from pydantic import BaseModel
from sqlalchemy.orm import Session

from backend.config import UPLOAD_DIR
from backend.database import get_db
from backend.models import MediaAsset, VideoTask, User
from backend.auth import get_current_user
from backend.routers.store_router import get_or_create_store
from backend.agents.video_agent import (
    generate_ktv_video_script,
    run_ffmpeg_remix,
    submit_kling_ai_video,
    check_ffmpeg_available,
)

router = APIRouter(prefix="/api/video", tags=["AI视频工厂"])


class GenerateScriptRequest(BaseModel):
    scene: str = "生日派对"
    target_platform: str = "douyin"
    extra_notes: str = ""


class CreateRemixRequest(BaseModel):
    title: str
    scene: str = "实拍混剪"
    script_text: str = ""
    captions_tags: str = ""
    asset_ids: List[int] = []


class CreateAIGenRequest(BaseModel):
    title: str
    scene: str = "AI氛围片头"
    prompt: str


@router.get("/status")
def video_engine_status(_: User = Depends(get_current_user)):
    return {
        "ffmpeg_available": check_ffmpeg_available(),
    }


@router.get("/assets")
def list_assets(
    _: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    items = db.query(MediaAsset).order_by(MediaAsset.id.desc()).all()
    return [
        {
            "id": a.id,
            "filename": a.filename,
            "file_url": a.file_url,
            "media_type": a.media_type,
            "tags": a.tags,
            "file_size": a.file_size,
            "uploaded_by": a.uploaded_by,
            "created_at": a.created_at.isoformat() if a.created_at else "",
        }
        for a in items
    ]


@router.post("/assets/upload")
async def upload_asset(
    file: UploadFile = File(...),
    tags: str = Form(default="包厢实拍"),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    ext = Path(file.filename or "asset.mp4").suffix.lower()
    if ext in (".jpg", ".jpeg", ".png", ".webp"):
        media_type = "image"
    elif ext in (".mp4", ".mov", ".mkv", ".webm"):
        media_type = "video"
    elif ext in (".mp3", ".wav", ".aac"):
        media_type = "audio"
    else:
        raise HTTPException(status_code=400, detail="仅支持上传 MP4/MOV/JPG/PNG/MP3 格式素材")

    stored_name = f"{uuid.uuid4().hex}{ext}"
    save_path = UPLOAD_DIR / stored_name
    size=0
    try:
        with save_path.open("wb") as dest:
            while chunk:=await file.read(1024*1024):
                size+=len(chunk)
                if size>150*1024*1024:
                    raise HTTPException(413,"单个素材请控制在 150 MB 内")
                dest.write(chunk)
        if not size:raise HTTPException(422,"不能上传空文件")
        if media_type=="image":
            from PIL import Image
            try:
                with Image.open(save_path,formats=["JPEG","PNG","WEBP"]) as pic:
                    if pic.width*pic.height>24000000:raise ValueError
                    pic.verify()
            except Exception:
                raise HTTPException(422,"请选择有效且不超过 2400 万像素的图片")
    except BaseException:
        save_path.unlink(missing_ok=True)
        raise

    asset = MediaAsset(
        filename=file.filename or stored_name,
        stored_name=stored_name,
        file_url=f"/media/uploads/{stored_name}",
        media_type=media_type,
        tags=tags.strip() or "门店实拍",
        file_size=size,
        uploaded_by=current_user.display_name,
    )
    db.add(asset)
    db.commit()
    db.refresh(asset)
    return {"id": asset.id, "file_url": asset.file_url, "media_type": asset.media_type}


@router.delete("/assets/{asset_id}")
def delete_asset(
    asset_id: int,
    _: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    asset = db.query(MediaAsset).filter(MediaAsset.id == asset_id).first()
    if not asset:
        raise HTTPException(status_code=404, detail="素材不存在")
    fp = UPLOAD_DIR / asset.stored_name
    if fp.exists():
        fp.unlink(missing_ok=True)
    db.query(VideoTask).filter_by(mode="picture",output_url=asset.file_url).update(dict(output_url="",error_msg="素材已移除，可重新使用提示词"))
    db.delete(asset)
    db.commit()
    return {"ok": True}


@router.post("/scripts/generate")
async def generate_script(
    req: GenerateScriptRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    store = get_or_create_store(db)
    res = await generate_ktv_video_script(
        scene=req.scene,
        target_platform=req.target_platform,
        extra_notes=req.extra_notes,
        store=store,
    )
    task = VideoTask(
        title=res["title"],
        mode="script",
        scene=req.scene,
        target_platform=req.target_platform,
        script_text=res["script_text"],
        storyboard_json=json.dumps(res["storyboard"], ensure_ascii=False),
        captions_tags=res["captions_tags"],
        status="completed",
        created_by=current_user.display_name,
    )
    db.add(task)
    db.commit()
    db.refresh(task)
    return {
        "id": task.id,
        "title": task.title,
        "script_text": task.script_text,
        "storyboard": res["storyboard"],
        "captions_tags": task.captions_tags,
    }


@router.post("/tasks/remix")
async def create_remix_task(
    req: CreateRemixRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    assets = (
        db.query(MediaAsset).filter(MediaAsset.id.in_(req.asset_ids)).all()
        if req.asset_ids
        else []
    )
    task = VideoTask(
        title=req.title.strip() or "KTV实拍AI混剪视频",
        mode="remix",
        scene=req.scene,
        script_text=req.script_text,
        captions_tags=req.captions_tags,
        source_asset_ids_json=json.dumps(req.asset_ids),
        status="processing",
        created_by=current_user.display_name,
    )
    db.add(task)
    db.commit()
    db.refresh(task)

    result = await run_ffmpeg_remix(assets=assets, script_text=req.script_text, task_id=task.id)
    if result.get("ok"):
        task.status = "completed"
        task.output_url = result["output_url"]
    else:
        task.status = "failed"
        task.error_msg = result.get("error", "混剪失败")
    db.commit()
    return {
        "id": task.id,
        "status": task.status,
        "output_url": task.output_url,
        "error_msg": task.error_msg,
    }


@router.post("/tasks/ai-gen")
async def create_ai_gen_task(
    req: CreateAIGenRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    store = get_or_create_store(db)
    task = VideoTask(
        title=req.title.strip() or "AI氛围视频生成",
        mode="ai_gen",
        scene=req.scene,
        ai_prompt=req.prompt.strip(),
        status="processing",
        created_by=current_user.display_name,
    )
    db.add(task)
    db.commit()
    db.refresh(task)

    result = await submit_kling_ai_video(prompt=req.prompt.strip(), store=store)
    if result.get("ok"):
        task.status = "queued"
        task.error_msg = f"已提交可灵云端生成，任务ID: {result.get('remote_task_id')}"
    else:
        task.status = "failed"
        task.error_msg = result.get("error", "调用失败")
    db.commit()
    return {
        "id": task.id,
        "status": task.status,
        "error_msg": task.error_msg,
    }


@router.get("/tasks")
def list_video_tasks(
    viewer: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    tasks = db.query(VideoTask).order_by(VideoTask.id.desc()).limit(50).all()
    from backend.video_relay import Job,ready_parts
    jobs={j.id:j for j in db.query(Job).filter(Job.id.in_([t.id for t in tasks if t.mode=="relay"]))}
    results = []
    for t in tasks:
        try:
            sb = json.loads(t.storyboard_json or "[]")
        except Exception:
            sb = []
        results.append(
            {
                "id": t.id,
                "title": t.title,
                "mode": t.mode,
                "asset_ids": json.loads(t.source_asset_ids_json or "[]"),
                "can_delete": t.mode!="relay" or viewer.role=="admin" or (t.id in jobs and jobs[t.id].owner==viewer.id),
                "can_merge": bool(t.status=="failed" and t.id in jobs and jobs[t.id].owner==viewer.id and ready_parts(t,jobs[t.id])),
                "mine": t.id in jobs and jobs[t.id].owner==viewer.id,
                "relay_info": (jobs[t.id].model+" · "+jobs[t.id].params) if t.id in jobs else "",
                "scene": t.scene,
                "target_platform": t.target_platform,
                "script_text": t.script_text,
                "storyboard": sb,
                "captions_tags": t.captions_tags,
                "ai_prompt": t.ai_prompt,
                "status": t.status,
                "output_url": t.output_url,
                "error_msg": t.error_msg,
                "created_by": t.created_by,
                "created_at": t.created_at.isoformat() if t.created_at else "",
            }
        )
    return results


@router.delete("/tasks/{task_id}")
def delete_video_task(
    task_id: int,
    _: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    task = db.query(VideoTask).filter(VideoTask.id == task_id).first()
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    if task.mode=="picture" and task.status=="processing":
        raise HTTPException(409,"生成中暂不能删除")
    if task.mode=="relay":
        from backend.video_relay import Job
        if task.status in ("processing","queued"):
            raise HTTPException(409,"生成中的任务不能删除")
        job=db.get(Job,task_id)
        if _.role!="admin" and (not job or job.owner!=_.id):
            raise HTTPException(403,"只能删除自己生成的视频")
        db.query(Job).filter_by(id=task_id).delete()
    db.delete(task)
    db.commit()
    return {"ok": True}
