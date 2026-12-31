from datetime import datetime, timedelta, timezone
import re
from calendar import monthrange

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
        age=re.fullmatch(r"([1-9]\d{0,2})(周|个月|月|年)前",text)
        if age:
            # Only the period is known. Use the start of the estimated local
            # date for ordering, and keep the original label for display.
            n,unit=int(age[1]),age[2]
            local=now+timedelta(hours=8)
            if unit=="周":
                local-=timedelta(weeks=n)
            else:
                months=n*12 if unit=="年" else n
                year,month=divmod(local.year*12+local.month-1-months,12)
                local=local.replace(year=year,month=month+1,day=min(local.day,monthrange(year,month+1)[1]))
            return local.replace(hour=0,minute=0,second=0,microsecond=0)-timedelta(hours=8)
        if re.fullmatch(r"\d{10}(?:\d{3})?",text):
            dt=datetime.fromtimestamp(int(text)/(1000 if len(text)==13 else 1),timezone.utc).replace(tzinfo=None)
        elif date:=re.fullmatch(r"(?:(\d{4})[-年])?(\d{1,2})[-月](\d{1,2})日?(?:\s+(\d{1,2}):(\d{2}))?",text):
            # Douyin dates use Beijing local time. Never treat a date-only
            # comment as just posted because the work was opened today.
            local=now+timedelta(hours=8)
            year,month,day,hour,minute=date.groups()
            dt=datetime(int(year or local.year),int(month),int(day),int(hour or 0),int(minute or 0))
            if not year and dt.date()>local.date():
                dt=dt.replace(year=dt.year-1)
            dt-=timedelta(hours=8)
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
