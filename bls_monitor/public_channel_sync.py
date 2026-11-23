"""Public Telegram channel (t.me/s/<username>) parser and automatic redesigned forwarder."""

from __future__ import annotations

import hashlib
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from html.parser import HTMLParser
from urllib.parse import urlparse

import httpx

from bls_monitor.config import Settings
from bls_monitor.reformatter import clean_forwarded_text, format_redesigned_channel_post
from bls_monitor.state import StateStore
from bls_monitor.telegram_client import TelegramAPIError, TelegramNotifier, format_morocco_time

logger = logging.getLogger(__name__)

_USERNAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{3,31}$")


@dataclass(frozen=True)
class PublicChannelPost:
    """Single message extracted from a public Telegram channel preview page."""

    channel: str
    post_id: int
    text: str
    posted_at: datetime | None = None


@dataclass
class PublicSyncSummary:
    """Outcome of running one public channel sync cycle."""

    channel: str
    posts_found: int = 0
    posts_forwarded: int = 0
    posts_skipped_duplicate: int = 0
    last_post_id: int | None = None
    first_run: bool = False
    errors: list[str] = field(default_factory=list)


def _normalize_for_dedup(text: str) -> str:
    """Normalize text for duplicate comparison (whitespace/case/handle-insensitive)."""
    cleaned = clean_forwarded_text(text)
    return re.sub(r"\s+", " ", cleaned).strip().lower()


def _content_hash(normalized_text: str) -> str:
    return hashlib.sha256(normalized_text.encode("utf-8")).hexdigest()


async def _fetch_recent_target_texts(
    client: httpx.AsyncClient,
    channel_handle: str,
    *,
    limit: int = 8,
) -> list[str]:
    """Best-effort fetch of recent normalized posts already live on the public target channel."""
    raw = channel_handle.strip()
    if not raw:
        return []
    try:
        target_username = normalize_public_channel(raw)
    except ValueError:
        return []

    try:
        resp = await client.get(f"https://t.me/s/{target_username}")
    except httpx.HTTPError:
        return []
    if resp.status_code != 200:
        return []

    target_posts = parse_public_channel_html(resp.text)
    return [
        re.sub(r"\s+", " ", p.text).strip().lower()
        for p in target_posts[-limit:]
        if p.text.strip()
    ]


def normalize_public_channel(raw: str) -> str:
    """Normalize @username, username, or https://t.me/[s/]username into a bare username."""
    value = raw.strip()
    if not value:
        raise ValueError("SOURCE_PUBLIC_CHANNEL is empty")

    if value.startswith(("http://", "https://")):
        parsed = urlparse(value)
        host = (parsed.netloc or "").lower()
        if host not in {"t.me", "www.t.me", "telegram.me", "www.telegram.me"}:
            raise ValueError(
                f"Expected a public t.me/<username> URL, got host {host!r}. "
                "Open the channel info in Telegram and copy its public @username or t.me link."
            )
        segments = [seg for seg in parsed.path.split("/") if seg]
        if not segments:
            raise ValueError(f"Could not find a channel username in {raw!r}")
        if segments[0].lower() == "s" and len(segments) >= 2:
            candidate = segments[1]
        elif segments[0].lower() == "joinchat" or segments[0].startswith("+"):
            raise ValueError(
                "Private invite links (t.me/+... / joinchat) do not have a public web feed. "
                "Use the channel's public @username."
            )
        else:
            candidate = segments[0]
    else:
        candidate = value.lstrip("@")
        if "/" in candidate:
            candidate = candidate.split("/")[0]

    if candidate.startswith("-") or candidate.isdigit():
        raise ValueError(
            "SOURCE_PUBLIC_CHANNEL must be the channel's public @username (e.g. my_public_channel), "
            "not a numeric -100... chat ID."
        )

    if not _USERNAME_RE.match(candidate):
        raise ValueError(
            f"Invalid public Telegram channel username {candidate!r}. "
            "Expected 4-32 letters, digits, or underscores starting with a letter."
        )
    return candidate


class _TelegramPreviewHTMLParser(HTMLParser):
    """Stdlib HTML parser extracting posts from https://t.me/s/<channel> pages."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.posts: list[PublicChannelPost] = []
        self._div_depth = 0

        self._msg_depth: int | None = None
        self._cur_channel: str | None = None
        self._cur_post_id: int | None = None
        self._cur_datetime: datetime | None = None

        self._reply_depth: int | None = None
        self._text_depth: int | None = None
        self._text_chunks: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = dict(attrs)
        classes = set((attr_map.get("class") or "").split())

        if tag == "div":
            self._div_depth += 1

            data_post = attr_map.get("data-post")
            if (
                self._msg_depth is None
                and data_post
                and "/" in data_post
                and "tgme_widget_message" in classes
            ):
                chan, _, pid_str = data_post.partition("/")
                if pid_str.isdigit():
                    self._msg_depth = self._div_depth
                    self._cur_channel = chan
                    self._cur_post_id = int(pid_str)
                    self._cur_datetime = None
                    self._text_chunks = []
                    self._text_depth = None
                    self._reply_depth = None
                return

            if self._msg_depth is not None:
                if self._reply_depth is None and "tgme_widget_message_reply" in classes:
                    self._reply_depth = self._div_depth
                elif (
                    self._text_depth is None
                    and self._reply_depth is None
                    and "tgme_widget_message_text" in classes
                ):
                    self._text_depth = self._div_depth
            return

        if self._msg_depth is not None:
            if tag == "br" and self._text_depth is not None:
                self._text_chunks.append("\n")
            elif tag == "time" and self._cur_datetime is None:
                dt_raw = attr_map.get("datetime")
                if dt_raw:
                    try:
                        parsed_dt = datetime.fromisoformat(dt_raw.replace("Z", "+00:00"))
                        if parsed_dt.tzinfo is None:
                            parsed_dt = parsed_dt.replace(tzinfo=timezone.utc)
                        self._cur_datetime = parsed_dt.astimezone(timezone.utc)
                    except ValueError:
                        pass

    def handle_endtag(self, tag: str) -> None:
        if tag != "div":
            return

        if self._text_depth is not None and self._div_depth == self._text_depth:
            self._text_depth = None
        if self._reply_depth is not None and self._div_depth == self._reply_depth:
            self._reply_depth = None
        if self._msg_depth is not None and self._div_depth == self._msg_depth:
            text = "".join(self._text_chunks).strip()
            if self._cur_channel and self._cur_post_id is not None:
                self.posts.append(
                    PublicChannelPost(
                        channel=self._cur_channel,
                        post_id=self._cur_post_id,
                        text=text,
                        posted_at=self._cur_datetime,
                    )
                )
            self._msg_depth = None
            self._cur_channel = None
            self._cur_post_id = None
            self._cur_datetime = None
            self._text_chunks = []

        self._div_depth = max(0, self._div_depth - 1)

    def handle_data(self, data: str) -> None:
        if self._text_depth is not None:
            self._text_chunks.append(data)


def parse_public_channel_html(html_body: str) -> list[PublicChannelPost]:
    """Parse all posts from a Telegram public web preview HTML document."""
    parser = _TelegramPreviewHTMLParser()
    parser.feed(html_body)
    parser.close()
    # Deduplicate by post_id and sort chronologically ascending
    by_id: dict[int, PublicChannelPost] = {p.post_id: p for p in parser.posts}
    return [by_id[pid] for pid in sorted(by_id)]


async def sync_public_channel(
    settings: Settings,
    state: StateStore,
    notifier: TelegramNotifier,
    *,
    channel_override: str | None = None,
    max_per_run: int = 15,
    http_client: httpx.AsyncClient | None = None,
) -> PublicSyncSummary:
    """Fetch new posts from a public Telegram channel and repost them with custom branding."""
    raw_source = (channel_override or settings.source_public_channel or "").strip()
    username = normalize_public_channel(raw_source)

    target_handle = settings.channel_handle.lstrip("@").lower()
    target_chat = settings.telegram_chat_id.strip().lstrip("@").lower()
    if username.lower() in {target_handle, target_chat}:
        raise ValueError(
            f"Refusing to sync public channel '@{username}' into itself (infinite loop protection)."
        )

    summary = PublicSyncSummary(channel=username)
    preview_url = f"https://t.me/s/{username}"

    owns_client = http_client is None
    client = http_client or httpx.AsyncClient(
        timeout=15.0,
        follow_redirects=True,
        headers={
            "User-Agent": "bls-morocco-telegram-monitor/0.1",
            "Accept-Language": "fr,en;q=0.9",
        },
    )
    try:
        response = await client.get(preview_url)
    except httpx.HTTPError as exc:
        summary.errors.append(f"Network error fetching {preview_url}: {exc}")
        if owns_client:
            await client.aclose()
        return summary

    if response.status_code in {403, 429, 503}:
        summary.errors.append(
            f"Telegram public preview returned HTTP {response.status_code}; backing off cleanly."
        )
        if owns_client:
            await client.aclose()
        return summary
    if response.status_code >= 400:
        summary.errors.append(
            f"Could not read public channel '@{username}' (HTTP {response.status_code})."
        )
        if owns_client:
            await client.aclose()
        return summary

    posts = parse_public_channel_html(response.text)
    summary.posts_found = len(posts)
    if not posts:
        summary.errors.append(
            f"No public posts found at {preview_url}. Confirm '@{username}' is a public channel with web preview enabled."
        )
        if owns_client:
            await client.aclose()
        return summary

    highest_id = posts[-1].post_id
    last_seen = state.get_public_channel_cursor(username)

    if last_seen is None:
        summary.first_run = True
        text_posts = [p for p in posts if p.text.strip()]
        if settings.first_run_forward_latest <= 0:
            state.set_public_channel_cursor(username, highest_id)
            summary.last_post_id = highest_id
            if owns_client:
                await client.aclose()
            return summary
        to_forward = text_posts[-settings.first_run_forward_latest :]
    else:
        to_forward = [p for p in posts if p.post_id > last_seen and p.text.strip()][:max_per_run]
        summary.last_post_id = last_seen

    if not to_forward:
        if highest_id > (last_seen or 0):
            state.set_public_channel_cursor(username, highest_id)
            summary.last_post_id = highest_id
        if owns_client:
            await client.aclose()
        return summary

    # Layer 3 duplicate shield: inspect recent posts already live on target public channel
    recent_target_texts = await _fetch_recent_target_texts(client, settings.channel_handle)
    if owns_client:
        await client.aclose()

    seen_in_this_batch: dict[str, datetime | None] = {}
    for post in to_forward:
        norm_text = _normalize_for_dedup(post.text)
        post_hash = _content_hash(norm_text)
        post_time = post.posted_at or datetime.now(timezone.utc)
        formatted_time = format_morocco_time(post_time).lower()

        # Block duplicate in same batch only if same text appeared within dedup window
        is_dup_in_batch = False
        if post_hash in seen_in_this_batch:
            prev_dt = seen_in_this_batch[post_hash]
            if prev_dt is None or post.posted_at is None:
                is_dup_in_batch = True
            elif abs((post.posted_at - prev_dt).total_seconds()) < settings.public_sync_dedup_seconds:
                is_dup_in_batch = True

        is_dup_in_sqlite = state.was_hash_forwarded_recently(
            post_hash, window_seconds=settings.public_sync_dedup_seconds, now=post_time
        )

        # Match target channel only if BOTH text AND source post timestamp match (or text-only if timestamp absent)
        if post.posted_at is not None:
            is_dup_on_target = bool(norm_text) and any(
                norm_text in target_body and formatted_time in target_body
                for target_body in recent_target_texts
            )
        else:
            is_dup_on_target = bool(norm_text) and any(
                norm_text in target_body for target_body in recent_target_texts
            )

        if is_dup_in_batch or is_dup_in_sqlite or is_dup_on_target:
            logger.info("Skipping duplicate post %s/%s", username, post.post_id)
            state.set_public_channel_cursor(username, post.post_id)
            summary.last_post_id = post.post_id
            summary.posts_skipped_duplicate += 1
            continue

        rendered, markup = format_redesigned_channel_post(
            post.text,
            channel_title=settings.channel_title,
            channel_handle=settings.channel_handle,
            booking_url=settings.booking_portal_url,
            now=post_time,
        )
        try:
            await notifier.send_html_message(rendered, reply_markup=markup)
        except TelegramAPIError as exc:
            logger.error("Failed forwarding post %s/%s: %s", username, post.post_id, exc)
            summary.errors.append(str(exc))
            break

        seen_in_this_batch[post_hash] = post.posted_at
        state.record_forwarded_hash(post_hash, username, now=post_time)
        state.set_public_channel_cursor(username, post.post_id)
        summary.last_post_id = post.post_id
        summary.posts_forwarded += 1

    # On first run, ensure cursor advances at least to highest_id if latest post was media-only
    if summary.first_run and not summary.errors and (summary.last_post_id or 0) < highest_id:
        state.set_public_channel_cursor(username, highest_id)
        summary.last_post_id = highest_id

    return summary
