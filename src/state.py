from __future__ import annotations

import difflib
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

from pydantic import BaseModel, Field

IST = timezone(timedelta(hours=5, minutes=30))
_STOP_WORDS = {"the", "and", "for", "with", "off", "upto", "flat", "save", "deal", "offer", "on", "in", "at", "of", "to"}
_TOKEN_RE = re.compile(r"[a-z0-9]+")


def now_ist(now_utc: datetime | None = None) -> datetime:
    base = now_utc or datetime.now(timezone.utc)
    if base.tzinfo is None:
        base = base.replace(tzinfo=timezone.utc)
    return base.astimezone(IST)


def _normalize_title_tokens(title: str) -> tuple[str, set[str]]:
    tokens = [t for t in _TOKEN_RE.findall((title or "").lower()) if len(t) > 1 and t not in _STOP_WORDS]
    return " ".join(tokens), set(tokens)


def _titles_are_similar(title_a: str, title_b: str, threshold: float = 0.80) -> bool:
    norm_a, set_a = _normalize_title_tokens(title_a)
    norm_b, set_b = _normalize_title_tokens(title_b)
    if not norm_a or not norm_b:
        return False
    if norm_a == norm_b:
        return True
    union = set_a | set_b
    jaccard = (len(set_a & set_b) / len(union)) if union else 0.0
    if jaccard >= threshold:
        return True
    ratio = difflib.SequenceMatcher(None, norm_a, norm_b).ratio()
    return ratio >= (threshold + 0.05)


def parse_expiry_utc(raw: str) -> datetime | None:
    """Parse date/datetime expiry string into UTC (`YYYY-MM-DD` becomes end-of-day IST)."""
    val = (raw or "").strip()
    if not val:
        return None
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", val):
        try:
            d = datetime.strptime(val, "%Y-%m-%d")
            return d.replace(hour=23, minute=59, second=59, tzinfo=IST).astimezone(timezone.utc)
        except ValueError:
            return None
    try:
        dt = datetime.fromisoformat(val.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=IST)
        return dt.astimezone(timezone.utc)
    except ValueError:
        for fmt in ("%d %b %Y", "%d %B %Y", "%Y/%m/%d"):
            try:
                d = datetime.strptime(val, fmt)
                return d.replace(hour=23, minute=59, second=59, tzinfo=IST).astimezone(timezone.utc)
            except ValueError:
                continue
        return None


class PostedEntry(BaseModel):
    deal_id: str
    title: str
    url: str
    posted_at_utc: str
    message_id: int | None = None
    chat_id: str = ""
    end_date: str = ""
    expired: bool = False
    is_photo: bool = False
    message_html: str = ""


class PostedState(BaseModel):
    posted: list[PostedEntry] = Field(default_factory=list)
    feed_failures: dict[str, int] = Field(default_factory=dict)
    feed_alerted: dict[str, bool] = Field(default_factory=dict)
    last_weekly_report_ist: str = ""

    @classmethod
    def load(cls, path: Path) -> "PostedState":
        if not path.exists():
            return cls()
        raw = json.loads(path.read_text(encoding="utf-8"))
        return cls.model_validate(raw)

    def save(self, path: Path, max_items: int = 2000) -> None:
        if max_items > 0 and len(self.posted) > max_items:
            self.posted = self.posted[-max_items:]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(self.model_dump_json(indent=2), encoding="utf-8")

    def seen(self, deal_id: str) -> bool:
        return any(entry.deal_id == deal_id for entry in self.posted)

    def _parse_entry_dt(self, entry: PostedEntry) -> datetime | None:
        raw = (entry.posted_at_utc or "").strip()
        if not raw:
            return None
        try:
            return datetime.strptime(raw, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        except ValueError:
            try:
                dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
                return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
            except ValueError:
                return None

    def count_posted_on_ist_date(self, date_str: str) -> int:
        count = 0
        for entry in self.posted:
            dt = self._parse_entry_dt(entry)
            if dt and dt.astimezone(IST).strftime("%Y-%m-%d") == date_str:
                count += 1
        return count

    def is_fuzzy_duplicate(
        self,
        title: str,
        *,
        within_days: int = 7,
        threshold: float = 0.80,
        now_utc: datetime | None = None,
    ) -> bool:
        if within_days <= 0:
            return False
        ref = now_utc or datetime.now(timezone.utc)
        if ref.tzinfo is None:
            ref = ref.replace(tzinfo=timezone.utc)
        cutoff = ref - timedelta(days=within_days)
        for entry in reversed(self.posted):
            dt = self._parse_entry_dt(entry)
            if dt and dt < cutoff:
                continue
            if _titles_are_similar(title, entry.title, threshold=threshold):
                return True
        return False

    def record_feed_result(self, feed_name: str, *, failed: bool, alert_threshold: int = 3) -> bool:
        """Update consecutive failure count; returns True once when crossing alert_threshold."""
        if not failed:
            self.feed_failures.pop(feed_name, None)
            self.feed_alerted.pop(feed_name, None)
            return False
        count = self.feed_failures.get(feed_name, 0) + 1
        self.feed_failures[feed_name] = count
        if alert_threshold > 0 and count >= alert_threshold and not self.feed_alerted.get(feed_name):
            self.feed_alerted[feed_name] = True
            return True
        return False

    def mark_posted(
        self,
        deal_id: str,
        title: str,
        url: str,
        *,
        now_utc: datetime | None = None,
        message_id: int | None = None,
        chat_id: str = "",
        end_date: str = "",
        is_photo: bool = False,
        message_html: str = "",
    ) -> None:
        if self.seen(deal_id):
            return
        ts = now_utc or datetime.now(timezone.utc)
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        self.posted.append(
            PostedEntry(
                deal_id=deal_id,
                title=title[:140],
                url=url,
                posted_at_utc=ts.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                message_id=message_id,
                chat_id=chat_id,
                end_date=(end_date or "").strip(),
                expired=False,
                is_photo=is_photo,
                message_html=message_html,
            )
        )
