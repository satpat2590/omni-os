"""Calendar periods use a routine's home time zone even when the owner travels."""
from datetime import datetime, time, timedelta
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

POINTS = 10


class Routine(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["interval", "weekly"]
    count: int = Field(ge=1, le=365)
    timezone: str = "UTC"

    @field_validator("timezone")
    @classmethod
    def valid_zone(cls, value):
        try:
            ZoneInfo(value)
        except (ValueError, ZoneInfoNotFoundError):
            raise ValueError("Choose a valid IANA time zone")
        return value

    @model_validator(mode="after")
    def weekly_limit(self):
        if self.kind == "weekly" and self.count > 7:
            raise ValueError("Choose one to seven practice days per week")
        return self

    def pattern(self):
        if self.kind == "weekly":
            return "weekly"
        return "daily" if self.count == 1 else f"every {self.count} days"


def window(rule, created, now):
    zone = ZoneInfo(rule["timezone"])
    today = now.astimezone(zone).date()
    if rule["kind"] == "weekly":
        start = today - timedelta(days=today.weekday())
        days, target = 7, rule["count"]
    else:
        anchor = created.astimezone(zone).date()
        days, target = rule["count"], 1
        start = today - timedelta(days=(today - anchor).days % days)
    end = start + timedelta(days=days)
    return datetime.combine(start, time.min, zone), datetime.combine(end, time.min, zone), target


def progress(rule, created, now, timestamps):
    start, end, target = window(rule, created, now)
    days = {stamp.astimezone(start.tzinfo).date() for stamp in timestamps if start <= stamp < end}
    return dict(start=start.date().isoformat(), end=end.date().isoformat(), target=target,
                done=len(days), can_check_in=len(days) < target and now.astimezone(start.tzinfo).date() not in days)
