"""Calendar periods use a routine's home time zone even when the owner travels."""
from datetime import date, datetime, time, timedelta
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_serializer, model_validator


class Routine(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["interval", "weekly"]
    count: int = Field(ge=1, le=365)
    timezone: str = "UTC"

    starts_on: str | None = None
    ends_on: str | None = None

    @field_validator("starts_on", "ends_on")
    @classmethod
    def civil_date(cls, value):
        return date.fromisoformat(value).isoformat() if value is not None else None

    @model_serializer(mode="wrap")
    def compact(self, handler):
        # Preserve existing rule snapshots and command receipts for unbounded routines.
        return {key: value for key, value in handler(self).items() if value is not None}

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
        if self.starts_on and self.ends_on and self.ends_on < self.starts_on:
            raise ValueError("End date must be on or after the start date")
        return self

    def pattern(self):
        if self.kind == "weekly":
            return "weekly"
        return "daily" if self.count == 1 else f"every {self.count} days"


def in_range(rule, now):
    day = now.astimezone(ZoneInfo(rule["timezone"])).date().isoformat()
    return ((not rule.get("starts_on") or day >= rule["starts_on"])
            and (not rule.get("ends_on") or day <= rule["ends_on"]))


def anchor_day(rule, created):
    if rule.get("starts_on"):
        return date.fromisoformat(rule["starts_on"])
    return created.astimezone(ZoneInfo(rule["timezone"])).date()


def window(rule, created, now):
    zone = ZoneInfo(rule["timezone"])
    today = now.astimezone(zone).date()
    if rule["kind"] == "weekly":
        start = today - timedelta(days=today.weekday())
        days, target = 7, rule["count"]
    else:
        anchor = anchor_day(rule, created)
        days, target = rule["count"], 1
        start = today - timedelta(days=(today - anchor).days % days)
    end = start + timedelta(days=days)
    return datetime.combine(start, time.min, zone), datetime.combine(end, time.min, zone), target


def progress(rule, created, now, timestamps):
    start, end, target = window(rule, created, now)
    days = {stamp.astimezone(start.tzinfo).date() for stamp in timestamps if start <= stamp < end and in_range(rule, stamp)}
    available = in_range(rule, now) and len(days) < target and now.astimezone(start.tzinfo).date() not in days
    return dict(start=start.date().isoformat(), end=end.date().isoformat(), target=target,
                done=len(days), can_check_in=available)
