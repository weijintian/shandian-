"""Shared validation for task creation and the actual Douyin search."""

from unicodedata import normalize

from fastapi import HTTPException

from backend.models import MonitorTask


def cleaned(value: str) -> str:
    return " ".join(normalize("NFKC", value or "").split())


def keyword(text: str) -> str:
    text = cleaned(text)
    if not text or len(text) > 80 or "://" in text:
        raise HTTPException(422, "请输入 1 到 80 字的关键词，例如天津 KTV")
    return text


def task_city(value: str, default: str = "") -> str:
    city = cleaned(value) or cleaned(default)
    if len(city) > 64 or "://" in city:
        raise HTTPException(422, "请填写有效城市，最多 64 字")
    return city


# Only a recognised city prefix overrides the separate city field.
CITY_PREFIXES="天津 北京 上海 重庆 成都 广州 深圳 杭州 南京 武汉 西安 苏州 青岛 济南 长沙 郑州 合肥 厦门 哈尔滨 沈阳 大连 昆明 南宁 宁波 无锡 佛山 福州 石家庄 东莞 珠海 惠州 温州 南昌 贵阳 太原 海口 三亚 兰州 长春 南通 保定 唐山 廊坊".split()

def effective_city(text,city):
    value=cleaned(text)
    for name in CITY_PREFIXES:
        if value.startswith(name) and value[len(name):].removeprefix("市").strip():
            return name if city.removesuffix("市")!=name else city
    return city

def query_key(text,city):
    city=effective_city(text,city).removesuffix("市")
    query="".join(search_query(text,city).casefold().split())
    if city and query.startswith(city+"市"):
        query=city+query[len(city)+1:]
    return query

def search_query(text: str, city: str) -> str:
    """City is a search term, not a guarantee about a commenter's location."""
    text, city = cleaned(text), effective_city(text,cleaned(city))
    if city and city.removesuffix("市").casefold() not in text.casefold():
        return f"{city} {text}"
    return text


def find_task(db, kind: str, text: str, city: str, exclude=None):
    query = db.query(MonitorTask).filter_by(platform="douyin", task_type=kind)
    if exclude is not None:
        query = query.filter(MonitorTask.id != exclude)
    if kind == "keyword":
        for row in query:
            if query_key(text,city)==query_key(row.target_value,row.city_filter):
                return row
        return None
    else:
        query = query.filter_by(target_value=text)
    return query.first()
