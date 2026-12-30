from abc import ABC, abstractmethod
from typing import List, Dict, Any


class SocialPlatformAdapter(ABC):
    """社媒平台统一适配接口（抖音 / 小红书 / 快手）"""

    platform_name: str = "base"

    @abstractmethod
    async def collect_comments(
        self,
        target_value: str,
        task_type: str = "keyword",
        city: str = "",
        limit: int = 10,
        collector_url: str = "",
        collector_token: str = "",
    ) -> List[Dict[str, Any]]:
        """根据关键词、对标账号或视频链接采集评论线索"""
        raise NotImplementedError
