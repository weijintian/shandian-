from typing import List, Dict, Any
import httpx
from backend.adapters.base import SocialPlatformAdapter


class DouyinAdapter(SocialPlatformAdapter):
    """仅向配置的授权数据源请求评论，不生成演示线索。"""
    platform_name = "douyin"

    async def collect_comments(
        self,
        target_value: str,
        task_type: str = "keyword",
        city: str = "成都",
        limit: int = 8,
        collector_url: str = "",
        collector_token: str = "",
    ) -> List[Dict[str, Any]]:
        if collector_url:
            headers = {}
            if collector_token:
                headers["Authorization"] = f"Bearer {collector_token}"
            try:
                async with httpx.AsyncClient(timeout=25.0) as client:
                    resp = await client.post(
                        collector_url,
                        json={
                            "platform": "douyin",
                            "task_type": task_type,
                            "target_value": target_value,
                            "city": city,
                            "limit": limit,
                        },
                        headers=headers,
                    )
                    resp.raise_for_status()
                    data = resp.json()
                    if isinstance(data, list):
                        return data
                    return data.get("items", [])
            except (httpx.HTTPError, ValueError, AttributeError) as exc:
                raise RuntimeError("授权采集服务调用失败") from exc
        raise RuntimeError("请先配置授权采集服务")


ADAPTER_REGISTRY = {"douyin": DouyinAdapter()}


def get_adapter(platform: str) -> SocialPlatformAdapter:
    return ADAPTER_REGISTRY[platform]
