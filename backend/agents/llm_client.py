import json
import re
from typing import Optional, Dict, Any
import httpx
from backend.config import settings
from backend.models import StoreProfile


def resolve_llm_config(store: Optional[StoreProfile] = None) -> Dict[str, str]:
    api_key = (store.llm_api_key if store and store.llm_api_key else settings.LLM_API_KEY) or ""
    base_url = (store.llm_base_url if store and store.llm_base_url else settings.LLM_BASE_URL) or "https://api.deepseek.com/v1"
    model = (store.llm_model if store and store.llm_model else settings.LLM_MODEL) or "deepseek-chat"
    return {
        "api_key": api_key.strip(),
        "base_url": base_url.strip().rstrip("/"),
        "model": model.strip(),
    }


async def chat_completion(
    system_prompt: str,
    user_prompt: str,
    store: Optional[StoreProfile] = None,
    temperature: float = 0.4,
    expect_json: bool = False,
) -> Optional[str]:
    cfg = resolve_llm_config(store)
    if not cfg["api_key"]:
        return None

    payload: Dict[str, Any] = {
        "model": cfg["model"],
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": temperature,
    }
    if expect_json:
        payload["response_format"] = {"type": "json_object"}

    headers = {
        "Authorization": f"Bearer {cfg['api_key']}",
        "Content-Type": "application/json",
    }

    try:
        async with httpx.AsyncClient(timeout=35.0) as client:
            resp = await client.post(
                f"{cfg['base_url']}/chat/completions",
                headers=headers,
                json=payload,
            )
            resp.raise_for_status()
            data = resp.json()
            return data["choices"][0]["message"]["content"]
    except Exception:
        return None


def safe_parse_json(text: Optional[str]) -> Optional[Dict[str, Any]]:
    if not text:
        return None
    cleaned = text.strip()
    match = re.search(r"```(?:json)?\s*([\s\S]*?)```", cleaned)
    if match:
        cleaned = match.group(1).strip()
    try:
        return json.loads(cleaned)
    except Exception:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start != -1 and end != -1 and end > start:
            try:
                return json.loads(cleaned[start : end + 1])
            except Exception:
                return None
        return None
