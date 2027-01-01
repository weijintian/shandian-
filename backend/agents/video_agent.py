import asyncio
import json
import shutil
import subprocess
import uuid
from pathlib import Path
from typing import Dict, Any, List, Optional
import httpx

from backend.config import OUTPUT_DIR, UPLOAD_DIR, settings
from backend.models import StoreProfile, MediaAsset
from backend.agents.industry import store_facts
from backend.agents.llm_client import chat_completion, safe_parse_json


async def generate_ktv_video_script(
    scene: str,
    target_platform: str = "douyin",
    extra_notes: str = "",
    store: Optional[StoreProfile] = None,
) -> Dict[str, Any]:
    """根据已保存行业和门店资料生成拍摄脚本。"""
    profile = store_facts(store)
    city, district = profile["city"], profile["district"]
    store_name = profile["store_name"] or "本店"
    highlights = profile["highlights"] or profile["business_description"]
    industry = profile["industry"]

    system_prompt = (
        f"你是{industry}短视频编导，请仅使用真实门店资料，不编造价格或优惠。平台为{target_platform}同城流量。"
        "请根据门店卖点和指定场景，创作一条15~25秒高完播、强转化短视频方案，严格输出JSON：\n"
        '{"title":"吸睛标题(带同城词)","hook":"前3秒黄金开头文案","script_text":"完整口播文案(80~140字)",'
        '"storyboard":[{"sec":"0-3s","visual":"画面内容","voiceover":"对应口播","ai_video_prompt":"可用于可灵/即梦生成该镜头的画面提示词"}],'
        '"captions_tags":"#标签1 #标签2 #标签3 #标签4 #标签5"}'
    )
    user_prompt = (
        f"门店：{store_name}（{city}·{district}）\n"
        f"核心卖点：{highlights}\n"
        f"营销场景：{scene}\n"
        f"补充要求：{extra_notes or '介绍门店特色与服务流程，引导顾客在平台内咨询'}"
    )

    raw = await chat_completion(
        system_prompt, user_prompt, store=store, temperature=0.8, expect_json=True
    )
    parsed = safe_parse_json(raw)
    if parsed and parsed.get("script_text"):
        return {
            "title": str(parsed.get("title", f"{city}{scene} · {store_name}")),
            "script_text": str(parsed.get("script_text", "")),
            "storyboard": parsed.get("storyboard", []),
            "captions_tags": str(parsed.get("captions_tags", f"#{city}{industry} #{scene}")),
        }

    storyboard = [
        {
            "sec": "0-3s",
            "visual": "拍摄门店外景和招牌，交代所在区域",
            "voiceover": f"在{city}找{industry}？带你看看{store_name}。",
            "ai_video_prompt": f"{industry}门店外观，竖屏，实景日光。",
        },
        {
            "sec": "3-10s",
            "visual": f"结合{scene}，展示服务流程与细节",
            "voiceover": f"这里在{district}，{highlights[:60]}。" if district and highlights else
                         highlights[:60] or f"来看看{scene}的具体安排。",
            "ai_video_prompt": f"近景拍摄{industry}服务细节，{scene}，自然运镜。",
        },
        {
            "sec": "10-18s",
            "visual": "展示门店信息，提示咨询方式",
            "voiceover": "想了解时间和费用？欢迎在评论区说说你的需求。",
            "ai_video_prompt": f"{industry}门店实景，画面下方保留文字空间。",
        },
    ]
    full_script = "".join(s["voiceover"] for s in storyboard)
    return {
        "title": f"{city}{scene} · {store_name}",
        "script_text": full_script,
        "storyboard": storyboard,
        "captions_tags": f"#{city}{industry} #{scene} #{city}探店",
    }


def ffmpeg_path():
    import imageio_ffmpeg
    return shutil.which("ffmpeg") or imageio_ffmpeg.get_ffmpeg_exe()


def check_ffmpeg_available() -> bool:
    try:
        return bool(ffmpeg_path())
    except RuntimeError:
        return False


async def run_ffmpeg_remix(
    assets: List[MediaAsset],
    script_text: str,
    task_id: int,
) -> Dict[str, Any]:
    """
    实拍素材 AI 自动混剪引擎（FFmpeg + Edge-TTS 配音）：
    1. 使用 edge-tts 将 AI 脚本转为自然中文口播音频；
    2. 将上传的实拍视频/图片统一裁剪为 1080x1920 抖音竖屏 9:16 并拼接；
    3. 合成配音轨道输出成品 MP4。
    """
    if not check_ffmpeg_available():
        return {
            "ok": False,
            "error": "当前运行环境未安装 FFmpeg（部署到 Docker 服务器镜像后已预装 FFmpeg，可直接一键出片）。",
        }

    if not assets:
        return {"ok": False, "error": "请至少选择 1 个实拍视频或图片素材"}

    work_dir = OUTPUT_DIR / f"remix_{task_id}_{uuid.uuid4().hex[:6]}"
    work_dir.mkdir(parents=True, exist_ok=True)
    audio_path = work_dir / "voiceover.mp3"
    output_filename = f"ktv_remix_{task_id}_{uuid.uuid4().hex[:6]}.mp4"
    output_path = OUTPUT_DIR / output_filename

    try:
        # Step 1: 生成 AI 中文口播配音 (Edge-TTS 免费高拟真语音)
        has_audio = False
        if script_text.strip():
            try:
                import edge_tts
                communicate = edge_tts.Communicate(script_text.strip(), "zh-CN-YunxiNeural")
                await communicate.save(str(audio_path))
                has_audio = audio_path.exists() and audio_path.stat().st_size > 100
            except Exception:
                has_audio = False

        # Step 2: 统一转码每个素材为 720x1280 竖屏片段
        segment_files: List[Path] = []
        for idx, asset in enumerate(assets):
            src = UPLOAD_DIR / asset.stored_name
            if not src.exists():
                continue
            seg_out = work_dir / f"seg_{idx}.mp4"
            if asset.media_type == "image":
                cmd = [
                    ffmpeg_path(), "-y", "-loop", "1", "-t", "4", "-i", str(src),
                    "-vf", "scale=720:1280:force_original_aspect_ratio=increase,crop=720:1280,setsar=1,fps=30",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-an", str(seg_out),
                ]
            else:
                cmd = [
                    ffmpeg_path(), "-y", "-t", "6", "-i", str(src),
                    "-vf", "scale=720:1280:force_original_aspect_ratio=increase,crop=720:1280,setsar=1,fps=30",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-an", str(seg_out),
                ]
            proc = await asyncio.to_thread(
                subprocess.run, cmd, capture_output=True, text=True, errors="replace", timeout=120
            )
            if proc.returncode == 0 and seg_out.exists():
                segment_files.append(seg_out)

        if not segment_files:
            return {"ok": False, "error": "素材转码失败，请确认上传的是有效 MP4/JPG/PNG 文件"}

        # Step 3: 拼接片段并合成口播音频
        concat_txt = work_dir / "concat.txt"
        concat_txt.write_text(
            "\n".join(f"file '{p.as_posix()}'" for p in segment_files),
            encoding="utf-8",
        )
        merged_video = work_dir / "merged.mp4"
        cmd_concat = [
            ffmpeg_path(), "-y", "-f", "concat", "-safe", "0", "-i", str(concat_txt),
            "-c", "copy", str(merged_video),
        ]
        await asyncio.to_thread(subprocess.run, cmd_concat, capture_output=True, text=True, errors="replace", timeout=120)

        if has_audio:
            cmd_final = [
                ffmpeg_path(), "-y", "-i", str(merged_video), "-i", str(audio_path),
                "-c:v", "copy", "-c:a", "aac", "-shortest", str(output_path),
            ]
            proc_final = await asyncio.to_thread(
                subprocess.run, cmd_final, capture_output=True, text=True, errors="replace", timeout=120
            )
            if proc_final.returncode != 0:
                shutil.copy(merged_video, output_path)
        else:
            shutil.copy(merged_video, output_path)

        return {"ok": True, "output_url": f"/media/outputs/{output_filename}"}
    except Exception as e:
        return {"ok": False, "error": f"混剪执行异常: {e}"}
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


async def submit_kling_ai_video(
    prompt: str,
    store: Optional[StoreProfile] = None,
) -> Dict[str, Any]:
    """
    对接可灵（Kling AI）文生视频接口，生成 KTV 氛围感黄金开头/空镜。
    """
    api_key = (store.kling_api_key if store and store.kling_api_key else settings.KLING_API_KEY) or ""
    if not api_key:
        return {
            "ok": False,
            "error": "尚未配置可灵 (Kling AI) API Key，请在【系统设置】中填入 KLING_API_KEY 后即可一键云端生视频。",
        }

    url = f"{settings.KLING_API_BASE.rstrip('/')}/v1/videos/text2video"
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    payload = {
        "model_name": "kling-v1-6",
        "prompt": prompt,
        "aspect_ratio": "9:16",
        "duration": "5",
    }
    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(url, headers=headers, json=payload)
            resp.raise_for_status()
            data = resp.json()
            task_id = data.get("data", {}).get("task_id", "")
            return {"ok": True, "remote_task_id": task_id, "raw": data}
    except Exception as e:
        return {"ok": False, "error": f"可灵 API 调用失败: {e}"}
