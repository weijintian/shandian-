from datetime import datetime, timedelta, timezone
import re

def comment_time(value,now=None):
    """UTC naive, compatible with the project's SQLAlchemy columns."""
    now=now or datetime.utcnow()
    text=str(value or "").strip()
    try:
        if text=="刚刚":
            return now.replace(microsecond=0)
        rel=re.fullmatch(r"(\d{1,4})(秒|分钟|小时|天)前",text)
        if rel:
            return now.replace(microsecond=0)-timedelta(seconds=int(rel[1])*{"秒":1,"分钟":60,"小时":3600,"天":86400}[rel[2]])
        if re.fullmatch(r"\d{10}(?:\d{3})?",text):
            dt=datetime.fromtimestamp(int(text)/(1000 if len(text)==13 else 1),timezone.utc).replace(tzinfo=None)
        elif re.fullmatch(r"(今天|昨天)\s*\d{1,2}:\d{2}",text):
            local=now+timedelta(hours=8,days=-int(text.startswith("昨天")))
            hh,mm=map(int,text[2:].strip().split(":"))
            dt=local.replace(hour=hh,minute=mm,second=0,microsecond=0)-timedelta(hours=8)
        else:
            parsed=datetime.fromisoformat(text.replace("Z","+00:00"))
            if not parsed.tzinfo:
                return None
            dt=parsed.astimezone(timezone.utc).replace(tzinfo=None)
        return dt if dt<=now else None
    except (ValueError,OverflowError,OSError):
        return None
