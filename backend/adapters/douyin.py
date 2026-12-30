import random
from typing import List, Dict, Any
import httpx
from backend.adapters.base import SocialPlatformAdapter


class DouyinAdapter(SocialPlatformAdapter):
    """
    抖音获客平台适配器：
    1. 若配置了 DOUYIN_COLLECTOR_URL（第三方数据服务或自建 Playwright 采集节点），直接拉取实时同城评论；
    2. 若未配置外部采集节点，内置同城 KTV 高仿真线索模拟引擎，便于部署联调与演示。
    """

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
            except Exception as e:
                raise RuntimeError(f"外部抖音采集服务调用失败: {e}")

        return self._simulate_douyin_comments(target_value, city or "本地", limit)

    def _simulate_douyin_comments(
        self, keyword: str, city: str, limit: int
    ) -> List[Dict[str, Any]]:
        video_templates = [
            f"{city}这家派对KTV太绝了！全景巨幕+免费生日布置，周末聚会冲！",
            f"在{city}找了好久的宝藏KTV，音响绝绝子，团建/过生日必看！",
            f"{city}夜生活天花板！人均几十块唱通宵，果盘酒水管够！",
            f"求推荐{city}性价比高的KTV？这篇避坑攻略赶紧收藏！",
        ]
        sample_comments = [
            # A级强意向
            ("小陈爱唱歌", f"请问这家在{city}哪里呀？今晚8点左右6个人还有中包吗？价格怎么算"),
            ("阿杰不熬夜", "下周六给女朋友过生日，大概10个人，你们有免费布置吗？怎么订房？"),
            ("林夕_99", "公司周五团建18个人左右，大包多少钱一晚？能开发票不？求团购链接"),
            ("可乐加冰块", "看着环境不错啊，今晚深夜场怎么收费，酒水套餐发我看看"),
            # B级中意向
            ("甜妹小鹿", f"姐妹们，{city}这家音响效果到底怎么样？之前去过一家麦很差"),
            ("夜猫子阿宇", "这个主题包厢好好看！适合五六个朋友聚会吗，有没有最低消费？"),
            ("周周要开心", "刚来这边出差，周末想找个好玩点的KTV放松一下，求推荐"),
            # C级泛意向/无效
            ("爱吃火锅的猫", "@王胖子 下次放假带你去这家哈哈哈哈"),
            ("路人甲888", "这灯光闪得我眼睛花，不过歌挺好听的"),
            ("本地探店小王", "拍得不错，互关互赞一下兄弟"),
        ]
        chosen = random.sample(sample_comments, k=min(limit, len(sample_comments)))
        results = []
        for idx, (author, text) in enumerate(chosen):
            v_title = random.choice(video_templates)
            results.append(
                {
                    "platform": "douyin",
                    "source_type": "comment",
                    "source_video_title": f"[{keyword}] {v_title}",
                    "source_video_url": f"https://www.douyin.com/video/745000000000000{random.randint(1000,9999)}",
                    "author_name": author,
                    "author_id": f"dy_{random.randint(100000, 999999)}_{idx}",
                    "content": text,
                }
            )
        return results


class XiaohongshuAdapter(SocialPlatformAdapter):
    """小红书平台适配器（V3扩展预留）"""
    platform_name = "xiaohongshu"

    async def collect_comments(self, target_value: str, task_type: str = "keyword", city: str = "", limit: int = 8, collector_url: str = "", collector_token: str = "") -> List[Dict[str, Any]]:
        return [
            {
                "platform": "xiaohongshu",
                "source_type": "comment",
                "source_video_title": f"[小红书笔记·{target_value}] {city}过生日/闺蜜聚会宝藏KTV分享",
                "source_video_url": "https://www.xiaohongshu.com/explore/demo",
                "author_name": "薯条爱拍照",
                "author_id": "xhs_demo_001",
                "content": "求店名和地址！下周末过生日想订这种能拍照的包厢！",
            }
        ]


class KuaishouAdapter(SocialPlatformAdapter):
    """快手平台适配器（V3扩展预留）"""
    platform_name = "kuaishou"

    async def collect_comments(self, target_value: str, task_type: str = "keyword", city: str = "", limit: int = 8, collector_url: str = "", collector_token: str = "") -> List[Dict[str, Any]]:
        return [
            {
                "platform": "kuaishou",
                "source_type": "comment",
                "source_video_title": f"[快手同城·{target_value}] {city}超值KTV欢唱团购",
                "source_video_url": "https://www.kuaishou.com/short-video/demo",
                "author_name": "老铁爱K歌",
                "author_id": "ks_demo_001",
                "content": "老铁这个套餐靠谱不？今晚过去直接能用吗？",
            }
        ]


ADAPTER_REGISTRY = {
    "douyin": DouyinAdapter(),
    "xiaohongshu": XiaohongshuAdapter(),
    "kuaishou": KuaishouAdapter(),
}


def get_adapter(platform: str) -> SocialPlatformAdapter:
    return ADAPTER_REGISTRY.get(platform, ADAPTER_REGISTRY["douyin"])
