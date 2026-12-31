"""Shared validation for task creation and the actual Douyin search."""

from unicodedata import normalize

from fastapi import HTTPException
from sqlalchemy import func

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


def search_query(text: str, city: str) -> str:
    """City is a search term, not a guarantee about a commenter's location."""
    text, city = cleaned(text), cleaned(city)
    if city and city.removesuffix("市").casefold() not in text.casefold():
        return f"{city} {text}"
    return text


def find_task(db, kind: str, text: str, city: str, exclude=None):
    query = db.query(MonitorTask).filter_by(platform="douyin", task_type=kind)
    if exclude is not None:
        query = query.filter(MonitorTask.id != exclude)
    if kind == "keyword":
        query = query.filter(
            func.lower(MonitorTask.target_value) == func.lower(text),
            MonitorTask.city_filter == city,
        )
    else:
        query = query.filter_by(target_value=text)
    return query.first()
