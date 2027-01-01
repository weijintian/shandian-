from backend.routers import collector, insights, xiaohongshu, live_preview
from contextlib import asynccontextmanager
from pathlib import Path
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse

from backend.operations import maintain
from backend.config import settings, BASE_DIR, UPLOAD_DIR, OUTPUT_DIR
from backend.database import Base, engine, SessionLocal
from backend.models import User, StoreProfile, MonitorTask, SocialAccount
from backend.auth import hash_password
from backend.routers import auth_router, store_router, radar_leads_router, video_router, accounts_router

FRONTEND_DIR = BASE_DIR / "frontend"


def init_seed_data():
    db = SessionLocal()
    try:
        # 1. 初始化默认管理员账号
        admin = db.query(User).filter(User.username == settings.ADMIN_USERNAME).first()
        if not admin:
            db.add(
                User(
                    username=settings.ADMIN_USERNAME,
                    display_name="门店管理员",
                    password_hash=hash_password(settings.ADMIN_PASSWORD),
                    role="admin",
                    is_active=True,
                )
            )
            db.commit()

        # 2. 初始化默认门店知识库
        store = db.query(StoreProfile).first()
        if not store:
            store = StoreProfile()
            db.add(store)
            db.commit()
            db.refresh(store)

        if settings.APP_ENV=="production": return
        # 3. 初始化默认抖音同城获客监控任务
        if db.query(MonitorTask).count() == 0:
            city = store.city or "成都"
            db.add_all(
                [
                    MonitorTask(
                        platform="douyin",
                        task_type="keyword",
                        target_value=f"{city} KTV推荐",
                        city_filter=city,
                        is_active=True,
                    ),
                    MonitorTask(
                        platform="douyin",
                        task_type="keyword",
                        target_value=f"{city} 过生日聚会包厢",
                        city_filter=city,
                        is_active=True,
                    ),
                    MonitorTask(
                        platform="douyin",
                        task_type="keyword",
                        target_value=f"{city} 公司团建唱歌",
                        city_filter=city,
                        is_active=True,
                    ),
                ]
            )
            db.commit()

        # 4. 初始化默认抖音矩阵账号示例
        if db.query(SocialAccount).count() == 0:
            db.add_all(
                [
                    SocialAccount(
                        platform="douyin",
                        account_name=f"{store.store_name}官方蓝V",
                        account_type="enterprise",
                        city_poi=f"{store.city}·{store.district}",
                        daily_reply_limit=100,
                        today_reply_used=12,
                        status="online",
                        notes="主号承接团购与私信自动客服",
                    ),
                    SocialAccount(
                        platform="douyin",
                        account_name=f"{store.city}夜生活探店小陈",
                        account_type="personal",
                        city_poi=f"{store.city}·{store.district}",
                        daily_reply_limit=35,
                        today_reply_used=8,
                        status="online",
                        notes="员工矩阵号，用于评论区自然种草截流",
                    ),
                ]
            )
            db.commit()
    finally:
        db.close()


@asynccontextmanager
async def lifespan(_: FastAPI):
    Base.metadata.create_all(bind=engine)
    init_seed_data()
    video_relay.resume()
    import asyncio
    worker = asyncio.create_task(radar_leads_router.poll_videos())
    desktop_job = asyncio.create_task(collector.desktop_events())
    _.state.scheduler = worker
    _.state.maintenance=asyncio.create_task(maintain(_))
    try:
        yield
    finally:
        _.state.maintenance.cancel()
        worker.cancel()
        desktop_job.cancel()
        await asyncio.get_running_loop().run_in_executor(collector.worker,collector.shutdown)
        await asyncio.gather(worker,desktop_job,_.state.maintenance,return_exceptions=True)


app = FastAPI(
    title=settings.APP_NAME,
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[f"http://{h}:{settings.APP_PORT}" for h in ("localhost","127.0.0.1")],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(collector.router)
app.include_router(live_preview.router)
app.include_router(insights.router)
app.include_router(xiaohongshu.router)
app.include_router(auth_router.router)
app.include_router(store_router.router)
app.include_router(radar_leads_router.router)
from backend import video_relay, image_studio
app.include_router(video_relay.router)
app.include_router(video_router.router)
app.include_router(accounts_router.router)

app.mount("/media/uploads", StaticFiles(directory=str(UPLOAD_DIR)), name="uploads")
app.mount("/media/outputs", StaticFiles(directory=str(OUTPUT_DIR)), name="outputs")

if FRONTEND_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")


@app.get("/health")
def health_check():
    from fastapi.responses import JSONResponse
    job = getattr(app.state,"scheduler",None)
    ok = job is not None and not job.done() and not app.state.maintenance.done()
    return JSONResponse({"status":"ok" if ok else "degraded","scheduler":"running" if ok else "stopped","app":settings.APP_NAME},status_code=200 if ok else 503)


@app.get("/")
def serve_index():
    index_file = FRONTEND_DIR / "index.html"
    if index_file.exists():
        return FileResponse(str(index_file))
    return {"message": f"{settings.APP_NAME} API is running. Visit /docs for Swagger UI."}
