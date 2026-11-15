#!/usr/bin/env python3
"""Monitor public Overwatch Twitch Drops announcements and notify Discord.

This intentionally monitors public pages only. It does not log in to Twitch or
read a user's private Drops Inventory/progress.
"""

from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import html
import json
import os
import re
import sys
import time
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Iterable
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from urllib.parse import urlparse, parse_qs


DEFAULT_USER_AGENT = "OW2-Twitch-Drops-Monitor/1.0 (+public announcement monitor)"
DEFAULT_STATE_FILE = "ow2_twitch_drops_state.json"
DEFAULT_POLL_SECONDS = 10800
MAX_DESCRIPTION = 1800
MAX_TITLE = 240
TWITCH_OVERWATCH_CATEGORY_URL = "https://www.twitch.tv/directory/category/overwatch-2"
MONITOR_TIMEZONE = timezone(timedelta(hours=8))
# Timeliness safeguards: a held event is still announced (marked unverified) after
# this many hours, and a source failing this long triggers a one-time warning.
HOLD_GRACE_HOURS = float(os.getenv("HOLD_GRACE_HOURS", "3"))
SOURCE_ALERT_HOURS = float(os.getenv("SOURCE_ALERT_HOURS", "12"))
# Verification results meaning the grouped sources are different events.
SPLIT_ON_CONFLICT = frozenset({"event-conflict", "date-conflict"})


@dataclass(frozen=True)
class Source:
    name: str
    url: str
    kind: str
    official: bool = True


@dataclass(frozen=True)
class Item:
    key: str
    source: str
    title: str
    url: str
    summary: str
    fingerprint: str
    official: bool
    detected_at: str
    start: str = ""
    end: str = ""
    remaining: str = ""
    rewards: tuple[str, ...] = ()
    source_refs: tuple[tuple[str, str], ...] = ()
    campaign_keys: tuple[str, ...] = ()
    campaign_titles: tuple[str, ...] = ()
    reward_details: tuple[tuple[str, int], ...] = ()
    verification: str = "unchecked"


SOURCES = (
    Source(
        "TwitchDrops.app",
        "https://twitchdrops.app/game/overwatch-2",
        "current_future_snapshot",
        official=False,
    ),
    Source(
        "Overwatch Esports Rewards 页面",
        "https://esports.overwatch.com/en-us/rewards",
        "current_future_snapshot",
    ),
    Source(
        "Twitch Drops Campaigns",
        "https://www.twitch.tv/drops/campaigns",
        "twitch_campaigns_html",
    ),
)

SOURCE_LABELS = {
    "TwitchDrops.app": "TwitchDrops.app",
    "Overwatch Esports Rewards 页面": "Overwatch Esports Rewards",
    "Twitch Drops Campaigns": "Twitch Drops Campaigns",
}
SOURCE_URLS = {source.name: source.url for source in SOURCES}

DROP_WORDS = (
    "twitch",
    "drop",
    "drops",
    "掉宝",
    "掉落",
    "lootbox",
    "loot box",
    "奖励",
    "campaign",
    "reward",
)
OW_WORDS = ("overwatch", "overwatch 2", "ow2", "overwatch-2")


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def monitor_today():
    """Return the calendar date used by the GMT+8 campaign schedule."""
    return datetime.now(MONITOR_TIMEZONE).date()


def load_env_file(path: Path) -> None:
    """Load simple KEY=VALUE pairs without overwriting real environment vars."""
    if not path.exists():
        return
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return
    for raw_line in lines:
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip("\"'")
        if key and key not in os.environ:
            os.environ[key] = value


def clean_text(value: str) -> str:
    value = re.sub(r"<script\b[^>]*>.*?</script\s*>", " ", value, flags=re.I | re.S)
    value = re.sub(r"<style\b[^>]*>.*?</style\s*>", " ", value, flags=re.I | re.S)
    value = re.sub(r"<[^>]+>", " ", value)
    value = html.unescape(value)
    return re.sub(r"\s+", " ", value).strip()


def display_text(value: str) -> str:
    value = re.sub(r"\s+", " ", value).strip()
    value = re.sub(r"\s*&\s*", " & ", value)
    value = re.sub(r"\s+([,.;:])", r"\1", value)
    return value


def reward_key(value: str) -> str:
    value = display_text(value).lower().replace("lootbox", "loot box")
    value = value.replace("battle pass tier skip", "bp tier skip")
    value = re.sub(r"\s+oww$", "", value)
    return value


def normalize(value: str) -> str:
    return re.sub(r"\s+", " ", clean_text(value)).strip().lower()


def fingerprint(value: str) -> str:
    return hashlib.sha256(normalize(value).encode("utf-8")).hexdigest()


def contains_drop_signal(value: str) -> bool:
    normalized = normalize(value)
    return any(word in normalized for word in DROP_WORDS) and any(
        word in normalized for word in OW_WORDS
    )


def fetch(url: str, timeout: int = 30) -> str:
    request = Request(url, headers={"User-Agent": os.getenv("USER_AGENT", DEFAULT_USER_AGENT)})
    with urlopen(request, timeout=timeout) as response:
        charset = response.headers.get_content_charset() or "utf-8"
        return response.read().decode(charset, errors="replace")


def extract_links(document: str) -> Iterable[tuple[str, str]]:
    pattern = re.compile(
        r'<a\b[^>]*?href=["\']([^"\']+)["\'][^>]*>(.*?)</a\s*>',
        flags=re.I | re.S,
    )
    for url, label in pattern.findall(document):
        label = clean_text(label)
        url = html.unescape(url).strip()
        if label and url:
            yield label, url


def extract_link_contexts(document: str) -> Iterable[tuple[str, str, str]]:
    pattern = re.compile(
        r'<a\b[^>]*?href=["\']([^"\']+)["\'][^>]*>(.*?)</a\s*>',
        flags=re.I | re.S,
    )
    for match in pattern.finditer(document):
        url = html.unescape(match.group(1)).strip()
        label = clean_text(match.group(2))
        context = clean_text(document[max(0, match.start() - 500) : match.end() + 1400])
        if label and url:
            yield label, url, context


def absolute_url(base: str, url: str) -> str:
    if url.startswith("http://") or url.startswith("https://"):
        return url
    if url.startswith("//"):
        return "https:" + url
    match = re.match(r"(https?://[^/]+)", base)
    origin = match.group(1) if match else base.rstrip("/")
    if url.startswith("/"):
        return origin + url
    return base.rstrip("/") + "/" + url.lstrip("/")


def relevant(label: str, url: str) -> bool:
    return contains_drop_signal(f"{label} {url}")


def item_for(
    source: Source,
    title: str,
    url: str,
    summary: str,
    content_for_hash: str,
    key_suffix: str = "",
) -> Item:
    canonical_url = url.split("#", 1)[0]
    key = f"{source.name}|{canonical_url}"
    if key_suffix:
        key += f"|{fingerprint(key_suffix)[:12]}"
    source_text = content_for_hash if content_for_hash == summary else content_for_hash + " " + summary
    start, end = extract_schedule(source_text)
    active_start, active_end, remaining = extract_active_campaign_schedule(
        source_text
    )
    if active_start:
        start = active_start
    if active_end:
        end = active_end
    rewards = extract_reward_titles(source_text)
    return Item(
        key=key,
        source=source.name,
        title=display_text(title)[:MAX_TITLE],
        url=canonical_url,
        summary=summary[:MAX_DESCRIPTION],
        fingerprint=fingerprint(content_for_hash),
        official=source.official,
        detected_at=utc_now(),
        start=start,
        end=end,
        remaining=remaining,
        rewards=rewards,
        reward_details=extract_reward_details(source_text, rewards),
        source_refs=((source.name, source.url),),
    )


def extract_schedule(value: str) -> tuple[str, str]:
    """Extract explicit Start/Ends timestamps when a source exposes them."""
    month = (
        r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|"
        r"Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|"
        r"Nov(?:ember)?|Dec(?:ember)?)"
    )
    date = (
        month + r"\s+\d{1,2},\s+\d{4}"
        r"(?:\s+at)?(?:\s+\d{1,2}:\d{2}(?:\s*(?:AM|PM))?)?"
        r"(?:\s+(?:GMT[+-]\d{1,2}|[A-Z]{2,5}))?"
    )
    start_match = re.search(r"\bstart(?:s|ing)?\s*:\s*(" + date + r")", value, flags=re.I)
    end_match = re.search(
        r"\b(?:ends?|ending)(?:\s+on)?\s*:?\s*(" + date + r")", value, flags=re.I
    )
    if start_match or end_match:
        return (
            re.sub(r"\s+", " ", start_match.group(1)).strip() if start_match else "",
            re.sub(r"\s+", " ", end_match.group(1)).strip() if end_match else "",
        )

    range_match = re.search(
        month + r"\s+(\d{1,2})\s*(?:-|–|to)\s*(\d{1,2})(?:,\s*(\d{4}))?",
        value,
        flags=re.I,
    )
    if range_match:
        year = range_match.group(3) or str(monitor_today().year)
        month_name = re.search(month, range_match.group(0), flags=re.I).group(0)
        return (
            f"{month_name} {range_match.group(1)}, {year}",
            f"{month_name} {range_match.group(2)}, {year}",
        )

    numeric_range = re.search(
        r"\b(\d{1,2})/(\d{1,2})\s*(?:-|–|to)\s*(\d{1,2})/(\d{1,2})\b",
        value,
        flags=re.I,
    )
    if numeric_range:
        year = str(monitor_today().year)
        start_month = int(numeric_range.group(1))
        end_month = int(numeric_range.group(3))
        start_date = datetime(int(year), start_month, int(numeric_range.group(2)))
        end_year = int(year) + (end_month < start_month)
        end_date = datetime(end_year, end_month, int(numeric_range.group(4)))
        return (
            f"{start_date:%B} {start_date.day}, {start_date.year}",
            f"{end_date:%B} {end_date.day}, {end_date.year}",
        )

    single_date = re.search(r"\(\s*(\d{1,2})/(\d{1,2})\s*\)", value)
    if single_date:
        year = str(monitor_today().year)
        month_name = datetime.strptime(single_date.group(1), "%m").strftime("%B")
        date_value = f"{month_name} {single_date.group(2)}, {year}"
        return date_value, date_value
    return "", ""


def extract_active_campaign_schedule(value: str) -> tuple[str, str, str]:
    """Read TwitchDrops.app's compact Active Campaigns schedule."""
    text = clean_text(value)
    month = (
        r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|"
        r"Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|"
        r"Nov(?:ember)?|Dec(?:ember)?)"
    )
    duration_component = r"\d+\s*(?:d(?:ays?)?|h(?:ours?)?|m(?:in(?:ute)?s?)?)\b"
    duration = duration_component + r"(?:\s+" + duration_component + r")*"
    active_match = re.search(
        month + r"\s+(\d{1,2})(?:,\s*(\d{4}))?\s*[—–-]\s*(in\s+" + duration + r")",
        text,
        flags=re.I,
    )
    if not active_match:
        return "", "", ""
    year = active_match.group(2) or str(monitor_today().year)
    month_name = re.search(month, active_match.group(0), flags=re.I).group(0)
    start = f"{month_name} {active_match.group(1)}, {year}"
    end = re.sub(r"\s+", " ", active_match.group(3)).strip()
    remaining_match = re.search(r"[⏱⌛]?\s*([0-9]+(?:\s*[dhm])(?:\s+[0-9]+\s*[dhm])*)\s+left\b", text, flags=re.I)
    remaining = re.sub(r"\s+", " ", remaining_match.group(1)).strip() if remaining_match else ""
    return start, end, remaining


def _reduce_adjacent_duplicate_phrase(words: list[str]) -> list[str]:
    for size in range(min(len(words) // 2, 8), 0, -1):
        if words[-size * 2 : -size] == words[-size:]:
            return words[-size:]
    return words


def _collapse_repeated_reward_sequence(rewards: tuple[str, ...]) -> tuple[str, ...]:
    """Remove duplicated desktop/mobile DOM sequences while keeping real x2 cards."""
    for repeat_count in range(2, len(rewards) + 1):
        if len(rewards) % repeat_count:
            continue
        sequence_length = len(rewards) // repeat_count
        sequence = rewards[:sequence_length]
        if sequence * repeat_count == rewards:
            return sequence
    return rewards


def extract_reward_titles(value: str) -> tuple[str, ...]:
    """Extract reward names appearing immediately before Watch durations."""
    text = clean_text(value)
    duration_component = r"\d+(?:\.\d+)?\s*(?:m|min|mins|h|hr|hrs|hour|hours)\b"
    watch_pattern = re.compile(
        r"\bWatch\s+" + duration_component + r"(?:\s+" + duration_component + r")*",
        flags=re.I,
    )
    matches = list(watch_pattern.finditer(text))
    if not matches:
        return ()

    first_match = matches[0]
    header_positions = [
        (text.lower().rfind(marker, 0, first_match.start()), marker)
        for marker in ("viewership incentives", "active campaigns", "rewards", "overwatch")
    ]
    previous_end = max(
        [position + len(marker) for position, marker in header_positions if position >= 0] or [0]
    )
    titles: list[str] = []
    for match in matches:
        chunk = text[previous_end : match.start()]
        chunk = re.sub(r"\bImage:\s*", "", chunk, flags=re.I)
        chunk = re.sub(
            r"(?:Watch\s+on\s+Twitch|on\s+Twitch)\s*(?:↗\s*)?(?:Viewer\s+Streamer\s*)?",
            "",
            chunk,
            flags=re.I,
        )
        chunk = re.sub(
            r"^.*?\bViewer\s+Streamer\b\s*",
            "",
            chunk,
            flags=re.I,
        )
        chunk = re.sub(
            r"^.*?\bby\s+Blizzard\b(?:\s+Updated\s+just\s+now\b)?\s*",
            "",
            chunk,
            flags=re.I,
        )
        chunk = re.sub(r"^.*?\bUpdated\s+just\s+now\b\s*", "", chunk, flags=re.I)
        chunk = re.sub(r"\b(?:viewership incentives|active campaigns)\b", "", chunk, flags=re.I)
        chunk = re.sub(r"^\s*\([^)]*\)\s*", "", chunk)
        chunk = chunk.rsplit(":", 1)[-1].strip(" -–—")
        words = _reduce_adjacent_duplicate_phrase(chunk.split()[-10:])
        title = display_text(" ".join(words).strip(" .,:;|-–—"))
        if title and not re.search(r"\b(?:watch|tune|earn|reward|incentive)\b", title, flags=re.I):
            titles.append(title)
        previous_end = match.end()
    return _collapse_repeated_reward_sequence(tuple(titles))


def watch_minutes(value: str) -> int:
    value = re.sub(r"^\s*Watch\s*", "", value, flags=re.I).strip()
    pattern = r"(\d+(?:\.\d+)?)\s*(hours?|hrs?|h|minutes?|mins?|m)(?=\s|\d|$)"
    parts = re.findall(pattern, value, flags=re.I)
    if not parts or re.sub(pattern, "", value, flags=re.I).strip():
        return 0
    return int(sum(float(number) * (60 if unit.lower().startswith('h') else 1) for number, unit in parts))


def extract_reward_details(value: str, rewards: tuple[str, ...]) -> tuple[tuple[str, int], ...]:
    durations = re.findall(r"\bWatch\s+\d+(?:\.\d+)?\s*(?:hours?|hrs?|h|minutes?|mins?|m)\b"
                           r"(?:\s+\d+\s*(?:hours?|hrs?|h|minutes?|mins?|m)\b)*", clean_text(value), flags=re.I)
    if len(durations) != len(rewards):
        return ()
    return tuple((name, watch_minutes(duration)) for name, duration in zip(rewards, durations))


def parse_forum_json(source: Source, document: str) -> list[Item]:
    payload = json.loads(document)
    topics = payload.get("topic_list", {}).get("topics", [])
    items: list[Item] = []
    for topic in topics:
        title = str(topic.get("title", "")).strip()
        if not title or not relevant(title, source.url):
            continue
        topic_id = topic.get("id")
        slug = topic.get("slug", "")
        if not topic_id:
            continue
        topic_url = f"https://us.forums.blizzard.com/en/overwatch/t/{slug}/{topic_id}"
        summary = str(topic.get("excerpt", "")).strip()
        changed = "|".join(
            str(topic.get(field, ""))
            for field in ("title", "created_at", "last_posted_at", "posts_count")
        )
        items.append(item_for(source, title, topic_url, summary, changed))
    return items


def parse_index_html(source: Source, document: str) -> list[Item]:
    items: list[Item] = []
    seen: set[str] = set()
    for label, url in extract_links(document):
        if not relevant(label, url):
            continue
        canonical_url = absolute_url(source.url, url)
        if canonical_url in seen:
            continue
        seen.add(canonical_url)
        items.append(item_for(source, label, canonical_url, f"发现相关公开公告：{label}", label + canonical_url))
        if len(items) >= 20:
            break
    return items


def parse_deep_index_html(source: Source, document: str) -> list[Item]:
    """Inspect recent same-site articles because titles may omit "Drops"."""
    candidates: list[tuple[str, str]] = []
    seen: set[str] = set()
    base_host = urlparse(source.url).netloc
    for label, url in extract_links(document):
        article_url = absolute_url(source.url, url).split("#", 1)[0]
        parsed = urlparse(article_url)
        if parsed.netloc != base_host or article_url in seen:
            continue
        if source.name in {"Overwatch 官方新闻", "Overwatch Esports 官网"} and "/en-us/news/" not in parsed.path:
            continue
        if source.name == "Twitch 官方博客" and not re.search(r"/\d{4}/\d{2}/", parsed.path):
            continue
        seen.add(article_url)
        candidates.append((label, article_url))
        if len(candidates) >= 20:
            break

    items: list[Item] = []
    for label, article_url in candidates:
        try:
            article = fetch(article_url)
        except (HTTPError, URLError, TimeoutError, OSError):
            continue
        article_text = clean_text(article)
        if not contains_drop_signal(article_text):
            continue
        summary = article_text
        normalized = normalize(article_text)
        positions = [normalized.find(word) for word in DROP_WORDS if normalized.find(word) >= 0]
        if positions:
            start = max(0, min(positions) - 240)
            summary = article_text[start : start + MAX_DESCRIPTION]
        title = label or "发现新的公开掉宝公告"
        items.append(item_for(source, title, article_url, summary, article_text))
    return items


def current_future_text(document: str, source: Source) -> str:
    if source.name == "Overwatch Esports Rewards 页面":
        # Hydration/streaming payloads are not visible reward sections.
        parser = _PageParser()
        parser.feed(document)
        text = parser.root.text()
    else:
        text = clean_text(document)
    lower = text.lower()
    cut_markers = ("past drops", "past campaigns", "ended campaigns", "historical drops")
    cut_positions = [lower.find(marker) for marker in cut_markers if lower.find(marker) >= 0]
    if cut_positions:
        text = text[: min(cut_positions)]
    if source.name == "TwitchDrops.app":
        first_overwatch = text.lower().find("overwatch")
        if first_overwatch >= 0:
            text = text[first_overwatch:]
    return text


def current_future_document(document: str) -> str:
    match = re.search(
        r"past\s+drops|past\s+campaigns|ended\s+campaigns|historical\s+drops",
        document,
        flags=re.I,
    )
    return document[: match.start()] if match else document


def parse_reward_sections(source: Source, text: str) -> list[Item]:
    """Split official Rewards pages into separate dated campaign sections."""
    heading_pattern = re.compile(
        r"\b(?:OWWC\s+GROUP\s+STAGE\s+VIEWERSHIP\s+INCENTIVES\s*\([^)]*\)"
        # OWCS and other Overwatch esports sections (e.g. Collegiate), dated with a
        # range "(11/14 - 11/15)" or a single day "(12/4)". A heading never spans a
        # reward's "Watch ..." requirement or the start of another "2026 OWCS ..."
        # heading, so it cannot swallow previous cards or a preceding page title.
        r"|(?:20\d{2}\s+)?(?:OWCS|Overwatch)\b"
        r"(?:(?!\bWatch\b|\bRewards\b|\b20\d{2}\s+(?:OWCS|Overwatch)\b).){0,100}?"
        r"\bRewards\s*\(\s*\d{1,2}/\d{1,2}(?:\s*[-–—]\s*\d{1,2}/\d{1,2})?\s*\))",
        flags=re.I,
    )
    headings = list(heading_pattern.finditer(text))
    if not headings:
        return []

    items: list[Item] = []
    for index, heading in enumerate(headings):
        section_end = headings[index + 1].start() if index + 1 < len(headings) else len(text)
        faq = re.search(r"\bFAQ\b", text[heading.end() : section_end], flags=re.I)
        if faq:
            section_end = heading.end() + faq.start()
        section = text[heading.start() : section_end].strip()
        title = extract_campaign_title(section) or re.sub(r"\s+", " ", heading.group(0)).strip()
        items.append(
            item_for(
                source,
                title,
                source.url,
                section,
                section,
                key_suffix=f"reward-section:{index}:{title}",
            )
        )
    return items


@dataclass
class _PageNode:
    tag: str
    attrs: dict[str, str]
    children: list[Any] = field(default_factory=list)

    def walk(self):
        yield self
        for child in self.children:
            if isinstance(child, _PageNode):
                yield from child.walk()

    def text(self) -> str:
        if self.tag in {"script", "style"}:
            return ""
        return display_text(" ".join(
            child.text() if isinstance(child, _PageNode) else child for child in self.children
        ))

    def has_class(self, name: str) -> bool:
        return name in self.attrs.get("class", "").split()

    def by_class(self, name: str):
        return [node for node in self.walk() if node.has_class(name)]

    def class_text(self, name: str) -> str:
        return next((node.text() for node in self.by_class(name)), "")


class _PageParser(HTMLParser):
    """Small HTML tree retaining card ownership and Viewer/Streamer boundaries."""
    VOID_TAGS = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = _PageNode("root", {})
        self.stack = [self.root]

    def handle_starttag(self, tag, attrs):
        node = _PageNode(tag, {key: value or "" for key, value in attrs})
        self.stack[-1].children.append(node)
        if tag not in self.VOID_TAGS:
            self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in self.VOID_TAGS:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        for index in range(len(self.stack) - 1, 0, -1):
            if self.stack[index].tag == tag:
                del self.stack[index:]
                break

    def handle_data(self, data):
        self.stack[-1].children.append(data)


def _banner_schedule(banner: _PageNode) -> tuple[str, str, str]:
    dates = banner.class_text("cb-dates")
    # Current pages spell out both month names, including same-month ranges.
    match = re.fullmatch(
        r"([A-Za-z]+)\s+(\d{1,2})(?:,\s*(\d{4}))?\s*[–—-]\s*"
        r"([A-Za-z]+)\s+(\d{1,2})(?:,\s*(\d{4}))?", dates
    )
    if match:
        start_month = datetime.strptime(match[1][:3], "%b").month
        end_month = datetime.strptime(match[4][:3], "%b").month
        year = int(match[3] or monitor_today().year)
        end_year = int(match[6] or year + (end_month < start_month))
        start = datetime(year, start_month, int(match[2]))
        end = datetime(end_year, end_month, int(match[5]))
        return f"{start:%B} {start.day}, {start.year}", f"{end:%B} {end.day}, {end.year}", ""
    start, end, remaining = extract_active_campaign_schedule(dates)
    if not start:
        start, end = extract_schedule(dates)
    return start, end, remaining


def _complete_official_reward_cards(document: str, sections: list[Item]) -> list[Item]:
    """Read full card text, including titles clipped visually by CSS."""
    parser = _PageParser()
    parser.feed(document)
    by_heading = {normalize(item.title): item.key for item in sections}
    details: dict[str, list[tuple[str, int]]] = {}
    current = ""
    for node in parser.root.walk():
        children = [child for child in node.children if isinstance(child, _PageNode)]
        if not children:
            heading = normalize(node.text())
            if heading in by_heading:
                current = by_heading[heading]
            elif heading == "faq":
                current = ""
        if current and len(children) == 2 and children[0].has_class("font-bignoodletoooblique"):
            name, duration = children[0].text(), children[1].text()
            minutes = watch_minutes(duration) if re.match(r"^Watch\s+", duration, flags=re.I) else 0
            if name and minutes:
                details.setdefault(current, []).append((display_text(name), minutes))
    result = []
    for item in sections:
        cards = tuple(details.get(item.key, ()))
        if cards:
            for copies in range(2, len(cards) + 1):
                if len(cards) % copies == 0 and cards[:len(cards) // copies] * copies == cards:
                    cards = cards[:len(cards) // copies]
                    break
            item = replace(item, rewards=tuple(name for name, _ in cards), reward_details=cards)
        result.append(item)
    return result


def _parse_campaign_cards(source: Source, document: str) -> list[Item] | None:
    parser = _PageParser()
    parser.feed(document)
    viewer = next((node for node in parser.root.walk() if node.attrs.get("id") == "tab-viewer"), parser.root)
    nodes = list(viewer.walk())
    active = next((node for node in nodes if node.has_class("section") and any(
        child.tag == "h2" and normalize(child.text()) == "active campaigns" for child in node.walk()
    )), None)
    if active is None:
        return None  # Legacy pages without structured campaign cards.
    banners = active.by_class("campaign-banner")
    if not banners:
        raise ValueError("Active Campaigns section has no campaign cards")
    # Historical grids and Streamer rewards never contribute to Viewer campaigns.
    cards = [node for node in nodes[:next(i for i, node in enumerate(nodes) if node is active)]
             if node.has_class("drop-card")]
    by_campaign: dict[str, list[tuple[str, int]]] = {}
    for card in cards:
        owner = card.class_text("drop-campaign")
        if not owner and len(banners) == 1:
            owner = banners[0].class_text("cb-name")
        reward = card.class_text("drop-name")
        if owner and reward:
            by_campaign.setdefault(normalize(owner), []).append((display_text(reward), watch_minutes(card.class_text("drop-time"))))

    items: list[Item] = []
    for banner in banners:
        title = display_text(banner.class_text("cb-name"))
        if re.search(r"\b(?:expired|upcoming)\b", banner.class_text("cb-badge"), flags=re.I):
            continue
        details = by_campaign.get(normalize(title), [])
        rewards = [name for name, _ in details]
        if not title or not rewards:
            raise ValueError("Campaign card is missing its title or matching Viewer rewards")
        start, end, remaining = _banner_schedule(banner)
        timer = next(iter(banner.by_class("cb-timer")), None)
        if timer and timer.attrs.get("data-end-ts"):
            end_at = datetime.fromtimestamp(int(timer.attrs["data-end-ts"]) / 1000, timezone.utc)
            if not stable_schedule_value(end):
                date = end_at.astimezone(MONITOR_TIMEZONE)
                end = f"{date:%B} {date.day}, {date.year}"
            minutes_left = int((end_at - datetime.now(timezone.utc)).total_seconds() / 60)
            if minutes_left < 0:
                continue
            days, rest = divmod(minutes_left, 1440)
            hours, minutes = divmod(rest, 60)
            remaining = " ".join(value for value in (
                f"{days}d" if days else "", f"{hours}h" if hours else "", f"{minutes}m"
            ) if value)
        url = next((absolute_url(source.url, node.attrs["href"]) for node in banner.walk()
                    if node.tag == "a" and "/drops/campaigns" in node.attrs.get("href", "")
                    and "dropid=" in node.attrs["href"].lower()), TWITCH_OVERWATCH_CATEGORY_URL)
        item = item_for(source, title, url, banner.text(), banner.text(), key_suffix=f"active-campaign:{title}")
        items.append(replace(item, start=start, end=end, remaining=remaining,
                             rewards=tuple(rewards), reward_details=tuple(details)))
    return items


def parse_twitchdrops_active_campaign(source: Source, text: str, document: str) -> list[Item]:
    """Compatibility parser for older, single-campaign text-only pages."""
    active_match = re.search(r"\bActive\s+Campaigns\b", text, flags=re.I)
    if not active_match:
        return []
    active_text = text[active_match.start() :]
    metadata = re.split(r"\bChannels\b", active_text, maxsplit=1, flags=re.I)[0].strip()
    title = extract_active_campaign_title(metadata)
    if not title:
        return []

    viewer_text = text[: active_match.start()]
    rewards = extract_reward_titles(viewer_text)
    if not rewards:
        return []

    campaign_url = TWITCH_OVERWATCH_CATEGORY_URL
    for label, url, context in extract_link_contexts(current_future_document(document)):
        if "/drops/campaigns" not in url or "dropid=" not in url.lower():
            continue
        if normalize(title) in normalize(f"{label} {context}"):
            campaign_url = absolute_url(source.url, url).split("#", 1)[0]
            break
    return [
        item_for(
            source,
            title,
            campaign_url,
            metadata,
            viewer_text + " " + metadata,
            key_suffix=f"active-campaign:{title}",
        )
    ]


def extract_active_campaign_title(text: str) -> str:
    """Extract any campaign title from TwitchDrops.app's Active Campaigns card."""
    active_match = re.search(r"\bActive\s+Campaigns\b", text, flags=re.I)
    if not active_match:
        return ""
    candidate = text[active_match.end() :].strip(" :-–—")
    known_title = extract_campaign_title(candidate)
    if known_title:
        return known_title
    month = (
        r"Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|"
        r"Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|"
        r"Nov(?:ember)?|Dec(?:ember)?"
    )
    candidate = re.split(
        r"\s+(?:(?:ENDING\s+TODAY|UPCOMING|EXPIRED)\b|Blizzard\b|Link\s+Account\b|(?:"
        + month
        + r")\s+\d{1,2}\b)",
        candidate,
        maxsplit=1,
        flags=re.I,
    )[0]
    return display_text(candidate.strip(" :-–—"))


def parse_snapshot_html(source: Source, document: str) -> list[Item]:
    text = current_future_text(document, source)
    if not contains_drop_signal(text):
        return []
    if source.name == "TwitchDrops.app":
        structured = _parse_campaign_cards(source, document)
        if structured is not None:
            return structured
        if re.search(r"\bNo\s+Active\s+(?:Twitch\s+)?Drops\b", text, flags=re.I):
            return []
        active_items = parse_twitchdrops_active_campaign(source, text, document)
        if active_items:
            return active_items
        current_document = current_future_document(document)
        campaign_items: list[Item] = []
        seen_campaigns: set[str] = set()
        for label, url, context in extract_link_contexts(current_document):
            if "/drops/campaigns" not in url or "dropid=" not in url.lower():
                continue
            if not contains_drop_signal(f"{label} {context}"):
                continue
            campaign_url = absolute_url(source.url, url).split("#", 1)[0]
            if campaign_url in seen_campaigns:
                continue
            seen_campaigns.add(campaign_url)
            campaign_items.append(
                item_for(source, label or "Overwatch Twitch Drop Campaign", campaign_url, context, label + "|" + context)
            )
        if campaign_items:
            return campaign_items
    if source.name == "Overwatch Esports Rewards 页面":
        section_items = parse_reward_sections(source, text)
        return _complete_official_reward_cards(document, section_items)
    # Keep the message useful without sending the whole page to Discord.
    normalized = normalize(text)
    positions = [normalized.find(word) for word in DROP_WORDS if normalized.find(word) >= 0]
    start = max(0, min(positions or [0]) - 240)
    summary = text[start : start + MAX_DESCRIPTION]
    title = extract_campaign_title(text) or (
        "Overwatch Esports Rewards page updated"
        if source.name == "Overwatch Esports Rewards 页面"
        else "Overwatch 2 public Drops page updated"
    )
    return [item_for(source, title, source.url, summary, text)]


def parse_twitch_campaigns_html(source: Source, document: str) -> list[Item]:
    text = current_future_text(document, source)
    if not contains_drop_signal(text):
        return []
    items: list[Item] = []
    seen_campaigns: set[str] = set()
    for label, url, context in extract_link_contexts(document):
        if "/drops/campaigns" not in url or "dropid=" not in url.lower():
            continue
        combined = f"{label} {context}"
        if not contains_drop_signal(combined):
            continue
        campaign_url = absolute_url(source.url, url).split("#", 1)[0]
        if campaign_url in seen_campaigns:
            continue
        seen_campaigns.add(campaign_url)
        items.append(
            item_for(
                source,
                label or "Overwatch Twitch Drop Campaign",
                campaign_url,
                context,
                label + "|" + context,
            )
        )
    if items:
        return items
    # Twitch may render this page client-side. If no campaign links are
    # present in the server response, retain a fingerprint of the public
    # current/future Overwatch section and retry on the next poll.
    return [item_for(source, extract_campaign_title(text) or "Overwatch Twitch Drops campaigns updated", source.url, text, text)]


def extract_campaign_title(text: str) -> str:
    patterns = (
        r"\b(CAH\s+Championship\s+Week\s*\d+)\b",
        r"\b(OWWC\s+2026\s+Groups\s+Day\s*\d+(?:\s*&\s*\d+)?)\b",
        r"\b(OWWC\s+Groups\s+2026\s+Day\s*\d+(?:\s*&\s*\d+)?)\b",
        r"\b(OWWC\s+Group\s+Stage\s+Viewership\s+Incentives\s*\([^)]*\))",
    )
    for pattern in patterns:
        match = re.search(pattern, text, flags=re.I)
        if match:
            return display_text(match.group(1))
    return ""


def _merge_rewards(items: list[Item]) -> tuple[str, ...]:
    def reward_normalized(value: str) -> str:
        return reward_key(value)

    def source_priority(item: Item) -> tuple[int, str]:
        if item.source == "Overwatch Esports Rewards 页面":
            return (0, item.source)
        if "/drops/campaigns" in item.url and "dropid=" in item.url.lower():
            return (1, item.source)
        if item.source == "TwitchDrops.app":
            return (2, item.source)
        return (3, item.source)

    primary = next((item for item in items if item.source == "Overwatch Esports Rewards 页面"), None)
    if primary and primary.rewards:
        # A dated official section is authoritative. Preserve its exact card
        # names and repeated generic rewards; auxiliary sources must not
        # replace or append cards from the next section.
        return tuple(display_text(reward) for reward in primary.rewards)

    merged: list[str] = []
    merged_normalized: list[str] = []
    merged_priorities: list[int] = []
    seen: dict[str, int] = {}
    for item in sorted(items, key=source_priority):
        local_seen: set[str] = set()
        for reward in item.rewards:
            normalized = reward_normalized(reward)
            if normalized in local_seen:
                merged.append(reward)
                merged_normalized.append(normalized)
                continue
            if normalized in seen:
                continue

            near_duplicate = next(
                (
                    existing
                    for existing in seen
                    if existing.startswith(normalized) or normalized.startswith(existing)
                ),
                None,
            )
            if near_duplicate is not None:
                current_priority = source_priority(item)[0]
                existing_priority = merged_priorities[seen[near_duplicate]]
                if len(normalized) > len(near_duplicate) and current_priority < existing_priority:
                    matching_indices = [
                        index
                        for index, existing in enumerate(merged_normalized)
                        if existing == near_duplicate
                    ]
                    first_index = matching_indices[0]
                    merged = [
                        value
                        for index, value in enumerate(merged)
                        if index not in matching_indices
                    ]
                    merged_normalized = [
                        value
                        for index, value in enumerate(merged_normalized)
                        if index not in matching_indices
                    ]
                    merged_priorities = [
                        value
                        for index, value in enumerate(merged_priorities)
                        if index not in matching_indices
                    ]
                    merged.insert(first_index, reward)
                    merged_normalized.insert(first_index, normalized)
                    merged_priorities.insert(first_index, current_priority)
                    seen = {}
                    for index, value in enumerate(merged_normalized):
                        if value not in seen:
                            seen[value] = index
                continue

            seen[normalized] = len(merged)
            local_seen.add(normalized)
            merged.append(reward)
            merged_normalized.append(normalized)
            merged_priorities.append(source_priority(item)[0])
    return tuple(merged)


def _is_direct_campaign(item: Item) -> bool:
    return "/drops/campaigns" in item.url and "dropid=" in item.url.lower()


def _campaign_title_key(item: Item) -> str:
    title = extract_campaign_title(item.title)
    return normalize(title) if title else ""


def _date_key(value: str) -> str:
    match = re.match(
        r"((?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|"
        r"Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|"
        r"Nov(?:ember)?|Dec(?:ember)?)\s+\d{1,2},\s+\d{4})",
        value,
        flags=re.I,
    )
    return normalize(match.group(1)) if match else ""


def _calendar_date(value: str):
    match = re.match(
        r"((?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|"
        r"Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|"
        r"Nov(?:ember)?|Dec(?:ember)?)\s+\d{1,2},\s+\d{4})",
        value,
        flags=re.I,
    )
    if not match:
        return None
    for format_string in ("%B %d, %Y", "%b %d, %Y"):
        try:
            return datetime.strptime(match.group(1), format_string).date()
        except ValueError:
            continue
    return None


def _is_current_campaign(item: Item) -> bool:
    """Keep active campaigns and discard dated future/past sections."""
    today = monitor_today()
    start = _calendar_date(item.start)
    end = _calendar_date(item.end)
    if start and today < start:
        return False
    if end and today > end:
        return False
    return True


def _is_actionable_campaign(item: Item) -> bool:
    """Reject generic page snapshots that do not describe a real campaign."""
    if re.search(r"\b(?:page|public\s+Drops\s+page)\s+updated\b", item.title, flags=re.I):
        return False
    title = display_text(item.title)
    return bool(title and item.rewards and all(any(ch.isalnum() for ch in reward) for reward in item.rewards)
                and (item.start or item.end or _is_direct_campaign(item)))


def _reward_keys(item: Item) -> set[str]:
    return {reward_key(reward) for reward in item.rewards}


def _group_match_score(group: list[Item], item: Item) -> int:
    # A source may contribute only once to a campaign. This prevents two
    # dated sections on the official Rewards page from being glued together.
    if any(existing.source == item.source for existing in group):
        return -1
    combined = [*group, item]
    official = next((entry for entry in combined if entry.source == SOURCES[1].name), None)
    app = next((entry for entry in combined if entry.source == SOURCES[0].name), None)
    if official and app and _verify_reward_sources(official, app) in {"matched", "reconciled"}:
        return 110

    item_rewards = _reward_keys(item)
    group_rewards = set().union(*(_reward_keys(existing) for existing in group))
    overlap = item_rewards & group_rewards
    if item_rewards and group_rewards and not overlap:
        return -1
    start, end = _calendar_date(item.start), _calendar_date(item.end)
    for existing in group:
        other_start, other_end = _calendar_date(existing.start), _calendar_date(existing.end)
        if (end and other_start and end < other_start) or (start and other_end and start > other_end):
            return -1

    title_key = _campaign_title_key(item)
    group_titles = {_campaign_title_key(existing) for existing in group} - {""}
    if title_key and title_key in group_titles:
        return 100

    start_key = _date_key(item.start)
    end_key = _date_key(item.end)
    group_start_keys = {_date_key(existing.start) for existing in group} - {""}
    group_end_keys = {_date_key(existing.end) for existing in group} - {""}
    if start_key and start_key in group_start_keys:
        return 80
    if end_key and end_key in group_end_keys and (start_key or not group_start_keys):
        return 70

    # Dynamic Twitch pages may omit the campaign URL and schedule. Use reward
    # overlap as a weak fallback in that case. The one-source-per-group rule
    # above keeps other dated sections separate even when they share a Battle
    # Pass or Loot Box.
    # One common Loot Box/BP card is not enough to identify an event.
    if len(overlap) >= 2 and len(overlap) / min(len(item_rewards), len(group_rewards)) >= 0.5:
        return 40
    return 0


def _rewards_subset_of_official(official: list[tuple[str, int]], app: list[tuple[str, int]]) -> bool:
    """True when each auxiliary reward matches a distinct official reward and watch time."""
    def name_key(value: str) -> str:
        return re.sub(r"[\W_]+", "", re.sub(r"^\d+\s+", "", reward_key(value)))
    if not official or not app or len(app) > len(official):
        return False
    used: set[int] = set()
    for name, minutes in app:
        index = next((i for i, (official_name, required) in enumerate(official)
                      if i not in used and minutes > 0 and required == minutes
                      and name_key(official_name) == name_key(name)), None)
        if index is None:
            return False
        used.add(index)
    return True


def _verify_reward_sources(official: Item | None, app: Item | None) -> str:
    primary = official or app
    if primary is None:
        return "missing-source"
    complete = (len(primary.reward_details) == len(primary.rewards) and bool(primary.rewards)
                and all(minutes > 0 and any(ch.isalnum() for ch in name)
                        and not re.search(r"\bdrop\s*\d+\s*$|\\\\|[{}<>]", name, flags=re.I)
                        for name, minutes in primary.reward_details))
    if not complete:
        return "incomplete-rewards"
    if not _calendar_date(primary.start) or not _calendar_date(primary.end):
        return "incomplete-dates"
    if not official or not app:
        return "official-only" if official else "twitch-only"
    starts = [_calendar_date(item.start) for item in (official, app)]
    ends = [_calendar_date(item.end) for item in (official, app)]
    if not all(starts + ends):
        return "incomplete-dates"
    if max(starts) > min(ends):
        return "date-conflict"
    titles = [_event_title(item.title) for item in (official, app)]
    day_numbers = [re.search(r"\bday\s*(\d+)", title) for title in titles]
    if all(day_numbers) and day_numbers[0][1] != day_numbers[1][1]:
        return "event-conflict"
    tokens = [set(re.sub(r"\bgroups\b", "group", title).split()) for title in titles]
    if titles[0] != titles[1] and len(tokens[0] & tokens[1]) < 2:
        return "event-conflict"
    same_title = titles[0] == titles[1]
    reconciled = abs((starts[0] - starts[1]).days) > 1 or abs((ends[0] - ends[1]).days) > 1
    if reconciled and not same_title:
        return "date-conflict"
    left, right = list(official.reward_details), list(app.reward_details)
    if not left or len(left) != len(right) or len(left) != len(official.rewards) or len(right) != len(app.rewards):
        # The auxiliary list often omits Loot Boxes. When each of its rewards is an
        # official reward with the same watch time, the official list completes it.
        if same_title or _rewards_subset_of_official(left, right):
            return "reconciled"
        return "incomplete-rewards"
    used: set[int] = set()
    def name_key(value: str) -> str:
        value = re.sub(r"^\d+\s+", "", reward_key(value))
        return re.sub(r"[\W_]+", "", value)
    for name, minutes in right:
        candidates = [(i, official_name) for i, (official_name, required) in enumerate(left)
                      if i not in used and required == minutes and minutes > 0]
        exact = [(i, full_name) for i, full_name in candidates if name_key(name) == name_key(full_name)]
        if exact:
            candidates = exact[:1]
        if len(candidates) != 1:
            if same_title:
                return "reconciled"
            return "watch-time-conflict"
        index, full_name = candidates[0]
        a, b = name_key(name), name_key(full_name)
        placeholder = bool(re.search(r"\bdrop\s*\d+\s*$", name, flags=re.I))
        if a != b and not (min(len(a), len(b)) >= 12 and (a.startswith(b) or b.startswith(a))) and not placeholder:
            if not same_title:
                return "reward-conflict"
            reconciled = True
        used.add(index)
    return "reconciled" if reconciled else "matched"


def _notification_ready(item: Item) -> bool:
    return item.verification in {"matched", "reconciled", "twitch-only", "official-only"}


def _synthesize_group(items: list[Item]) -> Item:
    direct = [item for item in items if _is_direct_campaign(item)]
    twitchdrops = next((item for item in items if item.source == "TwitchDrops.app"), None)
    official = next((item for item in items if item.source == "Overwatch Esports Rewards 页面"), None)
    canonical = twitchdrops or direct[0] if twitchdrops or direct else next(
        (item for item in items if extract_campaign_title(item.title)), items[0]
    )
    title = (twitchdrops.title if twitchdrops else "") or extract_campaign_title(
        " ".join(item.title for item in items)
    ) or canonical.title
    title = display_text(title)
    priority_items = sorted(
        items,
        key=lambda item: (
            0 if item.source == "Overwatch Esports Rewards 页面" else 1,
            0 if _is_direct_campaign(item) else 1,
            0 if item.source == "TwitchDrops.app" else 1,
        ),
    )
    start = next((item.start for item in priority_items if item.start), "")
    end = next((item.end for item in priority_items if item.end), "")
    remaining = next(
        (item.remaining for item in items if item.source == "TwitchDrops.app" and item.remaining),
        "",
    )
    if not remaining and twitchdrops and re.match(r"^in\s+", twitchdrops.end, flags=re.I):
        remaining = re.sub(r"^in\s+", "", twitchdrops.end, flags=re.I).strip()
    source_refs: list[tuple[str, str]] = []
    source_order = {source.name: index for index, source in enumerate(SOURCES)}
    for item in sorted(items, key=lambda value: source_order.get(value.source, len(SOURCES))):
        for ref in item.source_refs or ((item.source, SOURCE_URLS.get(item.source, "")),):
            if ref not in source_refs:
                source_refs.append(ref)
    rewards = _merge_rewards(items)
    merged_fingerprint = fingerprint(
        "|".join([title, canonical.url, start, end, remaining, *rewards, *(url for _, url in source_refs)])
    )
    return Item(
        key=official.key if official else canonical.key,
        source=canonical.source,
        title=title,
        url=canonical.url,
        summary=canonical.summary,
        fingerprint=merged_fingerprint,
        official=any(item.official for item in items),
        detected_at=canonical.detected_at,
        start=start,
        end=end,
        remaining=remaining,
        rewards=rewards,
        source_refs=tuple(source_refs),
        campaign_keys=tuple(dict.fromkeys(key for item in items for key in (item.key, *item.campaign_keys))),
        campaign_titles=tuple(dict.fromkeys(title for item in items for title in (item.title, *item.campaign_titles))),
        reward_details=official.reward_details if official else canonical.reward_details,
        verification=_verify_reward_sources(official, twitchdrops),
    )


def synthesize_items(items: list[Item]) -> list[Item]:
    """Cross-check sources while keeping separate campaigns and date sections."""
    if not items:
        return []

    source_priority = {
        "Overwatch Esports Rewards 页面": 0,
        "Twitch Drops Campaigns": 1,
        "TwitchDrops.app": 2,
    }
    ordered = sorted((item for item in items if not item.rewards or all(
        any(ch.isalnum() for ch in reward) for reward in item.rewards
    )), key=lambda item: source_priority.get(item.source, 3))
    groups: list[list[Item]] = []
    for item in ordered:
        matches = [
            (index, _group_match_score(group, item))
            for index, group in enumerate(groups)
        ]
        best = max(matches, key=lambda value: value[1], default=(-1, 0))
        if best[1] > 0:
            groups[best[0]].append(item)
        else:
            groups.append([item])
    merged_items: list[Item] = []
    for group in groups:
        merged = _synthesize_group(group)
        if len(group) > 1 and merged.verification in SPLIT_ON_CONFLICT:
            # The sources describe different events. Announce each on its own instead
            # of holding a mixed item (wrong dates/rewards) that can never be verified.
            merged_items.extend(_synthesize_group([member]) for member in group)
        else:
            merged_items.append(merged)
    return [
        merged
        for merged in merged_items
        if _is_current_campaign(merged) and _is_actionable_campaign(merged)
    ]


def parse_source(source: Source, document: str) -> list[Item]:
    if source.kind == "forum_json":
        return parse_forum_json(source, document)
    if source.kind == "index_html":
        return parse_index_html(source, document)
    if source.kind == "deep_index_html":
        return parse_deep_index_html(source, document)
    if source.kind == "current_future_snapshot":
        return parse_snapshot_html(source, document)
    if source.kind == "twitch_campaigns_html":
        return parse_twitch_campaigns_html(source, document)
    raise ValueError(f"Unsupported source kind: {source.kind}")


def load_state(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {"items": {}}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        return payload if isinstance(payload, dict) else {"items": {}}
    except (OSError, json.JSONDecodeError) as exc:
        print(f"[warn] 无法读取状态文件，将重新初始化：{exc}", file=sys.stderr)
        return {"items": {}}


def stable_schedule_value(value: Any) -> str:
    """Exclude live countdown text while preserving fixed schedule values."""
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    duration_component = r"\d+\s*(?:d(?:ays?)?|h(?:ours?)?|m(?:in(?:ute)?s?)?)\b"
    duration = duration_component + r"(?:\s+" + duration_component + r")*"
    if re.fullmatch(r"in\s+" + duration, text, flags=re.I):
        return ""
    if re.fullmatch(duration + r"\s+left", text, flags=re.I):
        return ""
    return text


def notification_signature(item: Item | dict[str, Any]) -> str:
    """Return a snapshot signature for diagnostics, not resend eligibility.

    Countdown text, fetch timestamps, summaries, and source-page rendering are
    intentionally excluded because they change naturally while the campaign
    itself remains the same.
    """
    if isinstance(item, Item):
        values: dict[str, Any] = asdict(item)
    else:
        values = item
    rewards = values.get("rewards", ())
    if not isinstance(rewards, (list, tuple)):
        rewards = ()
    return fingerprint(
        "|".join(
            [
                str(values.get("title", "")),
                str(values.get("url", "")),
                str(values.get("start", "")),
                stable_schedule_value(values.get("end", "")),
                *(str(reward) for reward in rewards),
            ]
        )
    )


def _event_title(value: str) -> str:
    """Normalize display-source aliases while retaining event/day identifiers."""
    value = re.sub(r"\([^)]*\d{1,2}/\d{1,2}[^)]*\)", " ", value.casefold())
    value = re.sub(r"\b20\d{2}\b|\bregular\b|\brewards?\b|\btwitch\s+drops?\b", " ", value)
    value = re.sub(r"\bseason\s*(\d+)\b", r"s\1", value)
    return re.sub(r"[\W_]+", " ", value).strip()


def _twitch_campaign_id(url: str) -> str:
    parsed = urlparse(url)
    if parsed.hostname not in {"twitch.tv", "www.twitch.tv"} or parsed.path != "/drops/campaigns":
        return ""
    return next((values[0].casefold() for name, values in parse_qs(parsed.query).items()
                 if name.casefold() == "dropid" and values), "")


def _event_record(item: Item, status: str = "sent") -> dict[str, Any]:
    campaign_id = _twitch_campaign_id(item.url)
    return {"title": item.title, "keys": list(dict.fromkeys((item.key, *item.campaign_keys))),
            "titles": list(dict.fromkeys(_event_title(title) for title in (item.title, *item.campaign_titles))),
            "campaign_ids": [campaign_id] if campaign_id else [], "start": item.start,
            "end": stable_schedule_value(item.end), "recorded_at": utc_now(), "status": status}


def _event_matches(record: dict[str, Any], item: Item) -> bool:
    campaign_id = _twitch_campaign_id(item.url)
    ids = record.get("campaign_ids", [])
    if ids and campaign_id:
        return campaign_id in ids
    # A recurring title in a later, non-overlapping window is a new event.
    old_start, old_end = _calendar_date(record.get("start", "")), _calendar_date(record.get("end", ""))
    start, end = _calendar_date(item.start), _calendar_date(item.end)
    if (old_end and start and start > old_end) or (end and old_start and end < old_start):
        return False
    if set((item.key, *item.campaign_keys)).intersection(record.get("keys", [])):
        return True
    titles = {_event_title(title) for title in (item.title, *item.campaign_titles)}
    return bool(titles.intersection(record.get("titles", [])) and old_start and start
                and (old_start == start or (old_end and end and max(old_start, start) < min(old_end, end))))


def _remember_event(events: dict[str, Any], item: Item, status: str = "sent") -> str:
    for event_id, record in events.items():
        if _event_matches(record, item):
            aliases = _event_record(item)
            for field_name in ("keys", "titles", "campaign_ids"):
                for value in aliases[field_name]:
                    if value and value not in record.setdefault(field_name, []):
                        record[field_name].append(value)
            return event_id
    record = _event_record(item, status)
    event_id = fingerprint("event|" + (_twitch_campaign_id(item.url) or item.key + "|" + item.start))
    events[event_id] = record
    return event_id


def save_state(path: Path, items: dict[str, Item], notified_events: dict[str, Any] | None = None,
               **extra: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"updated_at": utc_now(), "items": {key: asdict(item) for key, item in items.items()}}
    if notified_events is not None:
        payload["notified_events"] = notified_events
        payload["notification_policy"] = "once-per-event-v1"
    payload.update(extra)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


def webhook_url() -> str:
    value = os.getenv("DISCORD_WEBHOOK_URL", "").strip()
    if not value:
        raise RuntimeError("未设置 DISCORD_WEBHOOK_URL")
    if not re.match(r"^https://(discord(?:app)?\.com)/api/webhooks/[^/]+/[^\s]+$", value):
        raise RuntimeError("DISCORD_WEBHOOK_URL 不是有效的 Discord Webhook 地址")
    return value


def _hours_since(timestamp: object) -> float:
    try:
        then = datetime.fromisoformat(str(timestamp).replace("Z", "+00:00"))
    except ValueError:
        return 0.0
    if then.tzinfo is None:
        then = then.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - then).total_seconds() / 3600


def build_discord_payload(item: Item, unverified: bool = False) -> dict[str, Any]:
    start = item.start or "Not specified"
    end = item.end or "Not specified"
    refs = item.source_refs or ((item.source, SOURCE_URLS.get(item.source, "")),)
    source_links = []
    for source_name, source_url in refs:
        label = SOURCE_LABELS.get(source_name, source_name)
        source_links.append(f"[{label}]({source_url})" if source_url else label)
    source_reference = " · ".join(source_links)
    source_urls = {source_url for _, source_url in refs}
    campaign_reference = f"[{item.title}]({item.url})" if item.url not in source_urls else f"**{item.title}**"
    reward_counts = Counter(item.rewards)
    def duration_label(minutes: int) -> str:
        hours, rest = divmod(minutes, 60)
        return " ".join(part for part in (f"{hours}h" if hours else "", f"{rest}m" if rest else "") if part)
    reward_lines = []
    for reward, count in reward_counts.items():
        times = [duration_label(minutes) for name, minutes in item.reward_details if name == reward and minutes > 0]
        suffix = " — Watch " + " / ".join(times) if times else ""
        reward_lines.append(f"• {display_text(reward)}{f' x{count}' if count > 1 else ''}{suffix}")
    reward_lines = "\n".join(reward_lines) or "• See campaign details"
    remaining_line = f"\n⏱ **Time left:** {display_text(item.remaining)}" if item.remaining else ""
    warning = (
        "⚠️ **Unverified:** the sources do not fully agree yet "
        f"({item.verification}). Check the campaign page for exact rewards.\n\n"
        if unverified else ""
    )
    return {
        "username": "OW2 Twitch Drops Monitor",
        "allowed_mentions": {"parse": []},
        "embeds": [
            {
                "title": "Overwatch New Drops Alert",
                "description": (
                    f"{warning}{campaign_reference}\n"
                    f"\n🟢 **Start:** {start}\n"
                    f"🔴 **Ends:** {end}{remaining_line}\n\n"
                    f"🎁 **Drops:**\n{reward_lines}\n\n"
                    f"Source: {source_reference}"
                ),
                "color": 0xF99E1A if item.official else 0x7289DA,
            }
        ],
    }


def post_discord(item: Item, dry_run: bool = False, unverified: bool = False) -> None:
    if not unverified and not _notification_ready(item):
        raise RuntimeError("活动奖励信息尚不完整，或无法确认各来源对应同一活动")
    _send_payload(build_discord_payload(item, unverified=unverified), dry_run)


def post_alert(title: str, message: str, dry_run: bool = False) -> None:
    """Operational notice (e.g. a source that keeps failing) to the same Webhook."""
    _send_payload({
        "username": "OW2 Twitch Drops Monitor",
        "allowed_mentions": {"parse": []},
        "embeds": [{"title": title, "description": message[:MAX_DESCRIPTION], "color": 0xE74C3C}],
    }, dry_run)


def _send_payload(payload: dict[str, Any], dry_run: bool) -> None:
    if dry_run:
        preview = json.dumps(payload, ensure_ascii=False, indent=2)
        try:
            print(preview)
        except UnicodeEncodeError:
            # Windows consoles using a legacy code page may not support emoji.
            print(json.dumps(payload, ensure_ascii=True, indent=2))
        return
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = Request(
        webhook_url(),
        data=body,
        headers={"Content-Type": "application/json", "User-Agent": DEFAULT_USER_AGENT},
        method="POST",
    )
    with urlopen(request, timeout=30) as response:
        if response.status < 200 or response.status >= 300:
            raise RuntimeError(f"Discord Webhook 返回 HTTP {response.status}")


def collect_items() -> tuple[list[Item], list[str]]:
    items: list[Item] = []
    errors: list[str] = []
    for source in SOURCES:
        try:
            document = fetch(source.url)
            parsed = parse_source(source, document)
            items.extend(parsed)
            print(f"[ok] {source.name}: 已检查，解析 {len(parsed)} 条活动")
        except (HTTPError, URLError, TimeoutError, ValueError, OSError) as exc:
            errors.append(f"{source.name}: {exc}")
            print(f"[warn] {source.name}: {exc}", file=sys.stderr)
    return synthesize_items(items), errors


def run_once(state_path: Path, notify_existing: bool, dry_run: bool, max_notifications: int) -> int:
    collected, errors = collect_items()
    old_payload = load_state(state_path)
    state_initialized = bool(old_payload.get("updated_at"))
    old_items = old_payload.get("items", {})
    if not isinstance(old_items, dict):
        old_items = {}
    raw_events = old_payload.get("notified_events")
    events = {key: value for key, value in raw_events.items() if isinstance(value, dict)} if isinstance(raw_events, dict) else {}
    if not isinstance(raw_events, dict):
        # Existing saved items were already delivered or deliberately baselined.
        # Import them once so deploying the new policy never resends them.
        for raw_item in old_items.values():
            try:
                _remember_event(events, Item(**raw_item), status="migrated")
            except (TypeError, ValueError):
                continue

    current: dict[str, Item] = {item.key: item for item in collected}
    failed_source_names = {
        source.name
        for source in SOURCES
        if any(error.startswith(source.name + ":") for error in errors)
    }
    # Keep the last known records for a temporarily unavailable source. This
    # prevents an outage followed by recovery from generating duplicate alerts.
    for key, raw_item in old_items.items():
        if key in current or raw_item.get("source") not in failed_source_names:
            continue
        try:
            current[key] = Item(**raw_item)
        except (TypeError, ValueError):
            continue

    delivery_failed = False
    raw_held = old_payload.get("held_events")
    held: dict[str, Any] = raw_held if isinstance(raw_held, dict) else {}
    seen_held: set[str] = set()
    unverified_keys: set[str] = set()
    changed: list[Item] = []
    for item in collected:
        if not _notification_ready(item):
            record = held.get(item.key)
            if not isinstance(record, dict):
                record = held[item.key] = {"title": item.title, "first_seen": utc_now()}
            record["verification"] = item.verification
            seen_held.add(item.key)
            waited = _hours_since(record.get("first_seen"))
            print(f"[hold] {item.title}: 活动信息待确认 ({item.verification})，已等待 {waited:.1f} 小时")
            # Timeliness: never hold a live event forever. After the grace period it
            # is announced once, marked unverified, and then counts as notified.
            if (waited < HOLD_GRACE_HOURS or not state_initialized
                    or any(_event_matches(event, item) for event in events.values())
                    or any(_event_matches(_event_record(pending), item) for pending in changed)):
                continue
            unverified_keys.add(item.key)
            changed.append(item)
            continue
        if item.verification == "reconciled":
            print(f"[reconciled] {item.title}: 已按同一活动的官方完整奖励修正来源差异")
        if any(_event_matches(record, item) for record in events.values()):
            _remember_event(events, item)
            continue
        if not state_initialized and not notify_existing:
            _remember_event(events, item, status="baseline")
            continue
        if any(_event_matches(_event_record(pending), item) for pending in changed):
            continue
        changed.append(item)

    if not changed:
        print("[info] 没有尚未提醒的新活动；已提醒的活动不重复发送")
    else:
        print(f"[info] 检测到 {len(changed)} 个尚未提醒的新活动")
        for item in changed[:max_notifications]:
            unverified = item.key in unverified_keys
            try:
                if unverified:
                    post_discord(item, dry_run=dry_run, unverified=True)
                else:
                    post_discord(item, dry_run=dry_run)
                _remember_event(events, item, status="sent-unverified" if unverified else "sent")
                print(f"[{'preview' if dry_run else 'sent'}] {item.title} -> Discord"
                      + ("（未完全核实）" if unverified else ""))
            except (HTTPError, URLError, TimeoutError, RuntimeError, OSError) as exc:
                delivery_failed = True
                print(f"[warn] Discord 推送失败：{exc}", file=sys.stderr)
        if len(changed) > max_notifications:
            print(f"[warn] 本轮仅推送前 {max_notifications} 条，其余将在下一轮继续处理", file=sys.stderr)

    # Source watchdog: a source that keeps failing silently stops all alerts, so
    # warn once after SOURCE_ALERT_HOURS and once more when it recovers.
    raw_failures = old_payload.get("source_failures")
    failures: dict[str, Any] = raw_failures if isinstance(raw_failures, dict) else {}
    for source in SOURCES:
        record = failures.get(source.name)
        if source.name not in failed_source_names:
            if isinstance(record, dict) and record.get("alerted"):
                try:
                    post_alert("Overwatch Drops Monitor: source recovered",
                               f"✅ **{source.name}** is reachable again.", dry_run=dry_run)
                except (HTTPError, URLError, TimeoutError, RuntimeError, OSError) as exc:
                    delivery_failed = True
                    print(f"[warn] Discord 推送失败：{exc}", file=sys.stderr)
                    continue
            failures.pop(source.name, None)
            continue
        if not isinstance(record, dict):
            record = failures[source.name] = {"since": utc_now(), "alerted": False}
        error = next((e for e in errors if e.startswith(source.name + ":")), "")
        record["last_error"] = error[len(source.name) + 1:].strip()[:300]
        if not record.get("alerted") and _hours_since(record.get("since")) >= SOURCE_ALERT_HOURS:
            try:
                post_alert(
                    "Overwatch Drops Monitor: source unreachable",
                    f"⚠️ **{source.name}** has failed for {_hours_since(record['since']):.0f}h, so new "
                    f"Drops may be missed.\nLast error: `{record['last_error'] or 'unknown'}`\n{source.url}",
                    dry_run=dry_run,
                )
                record["alerted"] = True
            except (HTTPError, URLError, TimeoutError, RuntimeError, OSError) as exc:
                delivery_failed = True
                print(f"[warn] Discord 推送失败：{exc}", file=sys.stderr)

    if not dry_run:
        persisted: dict[str, Item] = {}
        for key, item in current.items():
            if any(_event_matches(record, item) for record in events.values()):
                persisted[key] = item
                continue
            previous = old_items.get(key)
            if not isinstance(previous, dict):
                continue
            try:
                persisted[key] = Item(**previous)
            except (TypeError, ValueError):
                continue
        held = {key: value for key, value in held.items() if key in seen_held}
        save_state(state_path, persisted, events, held_events=held, source_failures=failures)

    if errors:
        print(f"[warn] 有 {len(errors)} 个来源检查失败；下轮会重试", file=sys.stderr)
    # A non-zero exit marks the workflow run as failed, so GitHub emails the owner
    # instead of a broken Webhook looking like a successful run.
    return 1 if delivery_failed else 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="监控 Overwatch 2 Twitch Drops 公开公告并推送到 Discord")
    parser.add_argument("--once", action="store_true", help="只检查一次；默认持续轮询")
    parser.add_argument("--notify-existing", action="store_true", help="首次初始化也推送当前活动；已提醒活动不重发")
    parser.add_argument("--dry-run", action="store_true", help="只打印将发送的内容，不访问 Discord，也不写状态文件")
    parser.add_argument("--state", default=os.getenv("STATE_FILE", DEFAULT_STATE_FILE), help="状态文件路径")
    parser.add_argument(
        "--poll-seconds",
        type=int,
        default=int(os.getenv("POLL_INTERVAL_SECONDS", str(DEFAULT_POLL_SECONDS))),
        help="轮询间隔，默认 900 秒",
    )
    parser.add_argument(
        "--max-notifications",
        type=int,
        default=int(os.getenv("MAX_NOTIFICATIONS_PER_RUN", "5")),
        help="每轮最多发送多少条消息",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    load_env_file(Path(".env"))
    if not os.getenv("DISCORD_WEBHOOK_URL"):
        load_env_file(Path(__file__).resolve().parent / ".env")
    args = build_parser().parse_args(argv)
    if args.poll_seconds < 30:
        raise SystemExit("--poll-seconds 不能小于 30 秒")
    if args.max_notifications < 1:
        raise SystemExit("--max-notifications 必须大于 0")
    state_path = Path(args.state).expanduser()

    while True:
        status = run_once(state_path, args.notify_existing, args.dry_run, args.max_notifications)
        if args.once:
            return status
        print(f"[info] {args.poll_seconds} 秒后再次检查")
        try:
            time.sleep(args.poll_seconds)
        except KeyboardInterrupt:
            print("\n[info] 已停止")
            return 0


if __name__ == "__main__":
    raise SystemExit(main())
