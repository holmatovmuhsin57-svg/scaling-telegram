"""Загрузка расписания и форматирование пар (без зависимости от Telegram)."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

DAY_KEYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
DAY_NAMES_RU = ["Понедельник", "Вторник", "Среда", "Четверг", "Пятница", "Суббота", "Воскресенье"]


@dataclass
class Lesson:
    pair: int
    subject: str
    start: time
    end: time
    room: str = ""
    teacher: str = ""
    type: str = ""

    def format(self) -> str:
        line = f"<b>{self.pair}.</b> {self.start:%H:%M}–{self.end:%H:%M}  <b>{self.subject}</b>"
        if self.type:
            line += f" ({self.type})"
        details = []
        if self.room:
            details.append(f"📍 {self.room}")
        if self.teacher:
            details.append(f"👤 {self.teacher}")
        if details:
            line += "\n    " + "  ".join(details)
        return line


def _parse_time(value: str) -> time:
    return datetime.strptime(value, "%H:%M").time()


class Timetable:
    def __init__(self, data: dict):
        self.tz = ZoneInfo(data.get("timezone", "UTC"))
        self.semester_start = date.fromisoformat(data["semester_start"])
        self.remind_before = int(data.get("remind_before_minutes", 10))
        self.bells = {
            int(k): (_parse_time(v[0]), _parse_time(v[1])) for k, v in data["bells"].items()
        }
        self.days: dict[str, list[dict]] = data["days"]

    @classmethod
    def load(cls, path: str | Path) -> "Timetable":
        with open(path, encoding="utf-8") as f:
            return cls(json.load(f))

    def now(self) -> datetime:
        return datetime.now(self.tz)

    def week_number(self, day: date) -> int:
        """Номер учебной недели (1 — неделя, в которую начался семестр)."""
        start_monday = self.semester_start - timedelta(days=self.semester_start.weekday())
        day_monday = day - timedelta(days=day.weekday())
        return (day_monday - start_monday).days // 7 + 1

    def week_parity(self, day: date) -> str:
        return "odd" if self.week_number(day) % 2 == 1 else "even"

    def lessons_for(self, day: date) -> list[Lesson]:
        parity = self.week_parity(day)
        result = []
        for item in self.days.get(DAY_KEYS[day.weekday()], []):
            week = item.get("week", "all")
            if week not in ("all", parity):
                continue
            start, end = self.bells[int(item["pair"])]
            if "start" in item:
                start = _parse_time(item["start"])
            if "end" in item:
                end = _parse_time(item["end"])
            result.append(
                Lesson(
                    pair=int(item["pair"]),
                    subject=item["subject"],
                    start=start,
                    end=end,
                    room=item.get("room", ""),
                    teacher=item.get("teacher", ""),
                    type=item.get("type", ""),
                )
            )
        return sorted(result, key=lambda l: l.start)

    def format_day(self, day: date) -> str:
        parity = "нечётная" if self.week_parity(day) == "odd" else "чётная"
        header = (
            f"📅 <b>{DAY_NAMES_RU[day.weekday()]}, {day:%d.%m}</b> "
            f"(неделя {self.week_number(day)}, {parity})"
        )
        lessons = self.lessons_for(day)
        if not lessons:
            return f"{header}\n\nПар нет — отдыхай 🎉"
        return header + "\n\n" + "\n\n".join(l.format() for l in lessons)

    def format_week(self, any_day: date) -> str:
        monday = any_day - timedelta(days=any_day.weekday())
        parts = []
        for i in range(7):
            day = monday + timedelta(days=i)
            lessons = self.lessons_for(day)
            if not lessons and i >= 5:
                continue
            parts.append(self.format_day(day))
        return "\n\n➖➖➖➖➖\n\n".join(parts)

    def next_lesson(self, moment: datetime | None = None) -> tuple[date, Lesson] | None:
        moment = moment or self.now()
        for offset in range(0, 15):
            day = moment.date() + timedelta(days=offset)
            for lesson in self.lessons_for(day):
                if offset > 0 or lesson.start > moment.time():
                    return day, lesson
        return None

    def current_lesson(self, moment: datetime | None = None) -> Lesson | None:
        moment = moment or self.now()
        for lesson in self.lessons_for(moment.date()):
            if lesson.start <= moment.time() < lesson.end:
                return lesson
        return None
