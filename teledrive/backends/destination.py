"""Multi-factor Telegram destination validation (never relies on ID prefix alone)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional


@dataclass
class DestinationAssessment:
    target: str
    title: str
    chat_type: str
    is_public: bool
    is_supergroup: bool
    has_valid_topics: bool
    topic_count: int
    topics: List[Dict[str, Any]]
    supported: bool
    requires_public_confirm: bool
    reason: str
    export_probe_ok: Optional[bool] = None


def _normalize_username(raw: Any) -> Optional[str]:
    """tdln v0.2.6 emits literal '-' on legacy basic groups — treat it as no username."""
    if raw is None:
        return None
    val = str(raw).strip()
    if not val or val == "-":
        return None
    return val


def _extract_valid_topics(chat: Dict[str, Any]) -> List[Dict[str, Any]]:
    raw_topics = chat.get("topics")
    if not isinstance(raw_topics, list):
        return []
    valid: List[Dict[str, Any]] = []
    for t in raw_topics:
        if not isinstance(t, dict):
            continue
        tid = t.get("id")
        title = t.get("title")
        if isinstance(tid, int) and tid > 0 and title is not None:
            valid.append({"id": tid, "title": str(title)})
    return valid


def assess_destination(
    chat: Dict[str, Any],
    export_probe: Optional[Callable[[str], bool]] = None,
) -> DestinationAssessment:
    """Validate a chat record from `tdln chat ls --json`.

    Requires:
    1. chat type == 'group' (rejects private chats and broadcast channels)
    2. non-empty valid forum `topics` list (never trusts -100 prefix alone)
    3. normalizes literal username '-' as private (tdln v0.2.6 quirk)
    4. optional live read/export probe before accepting
    """
    target = str(chat.get("target") or "").strip()
    title = str(chat.get("visible_name") or chat.get("title") or target)
    chat_type = str(chat.get("type") or "").strip().lower()
    username = _normalize_username(chat.get("username"))
    is_public = username is not None
    is_supergroup = target.startswith("-100")
    topics = _extract_valid_topics(chat)
    has_topics = len(topics) > 0

    if chat_type == "private" or target.startswith("user:") or target in ("me", "self"):
        return DestinationAssessment(
            target=target, title=title, chat_type=chat_type or "private",
            is_public=is_public, is_supergroup=False, has_valid_topics=False,
            topic_count=0, topics=[], supported=False, requires_public_confirm=False,
            reason="Private chats / Saved Messages are not supported in v1 (forum topics required for folder mapping).",
        )

    if chat_type == "channel":
        return DestinationAssessment(
            target=target, title=title, chat_type=chat_type,
            is_public=is_public, is_supergroup=is_supergroup, has_valid_topics=has_topics,
            topic_count=len(topics), topics=topics, supported=False, requires_public_confirm=False,
            reason="Broadcast channels are not supported (create a private forum-enabled supergroup with Topics ON).",
        )

    if chat_type != "group":
        return DestinationAssessment(
            target=target, title=title, chat_type=chat_type or "unknown",
            is_public=is_public, is_supergroup=is_supergroup, has_valid_topics=has_topics,
            topic_count=len(topics), topics=topics, supported=False, requires_public_confirm=False,
            reason=f"Unsupported chat type '{chat_type or 'unknown'}'.",
        )

    if not is_supergroup and not has_topics:
        return DestinationAssessment(
            target=target, title=title, chat_type=chat_type,
            is_public=is_public, is_supergroup=False, has_valid_topics=False,
            topic_count=0, topics=[], supported=False, requires_public_confirm=False,
            reason="Legacy basic group detected. Enable 'Topics' in Telegram Group Settings to upgrade it to a forum-enabled supergroup.",
        )

    if not has_topics:
        return DestinationAssessment(
            target=target, title=title, chat_type=chat_type,
            is_public=is_public, is_supergroup=is_supergroup, has_valid_topics=False,
            topic_count=0, topics=[], supported=False, requires_public_confirm=False,
            reason="No forum topics detected. Enable 'Topics' in Telegram Group Settings and create at least one topic (or ensure topic access is allowed).",
        )

    probe_ok: Optional[bool] = None
    if export_probe is not None:
        probe_ok = bool(export_probe(target))
        if not probe_ok:
            return DestinationAssessment(
                target=target, title=title, chat_type=chat_type,
                is_public=is_public, is_supergroup=is_supergroup, has_valid_topics=True,
                topic_count=len(topics), topics=topics, supported=False, requires_public_confirm=False,
                reason="Read/export permission probe failed on this destination.",
                export_probe_ok=False,
            )

    if is_public:
        return DestinationAssessment(
            target=target, title=title, chat_type=chat_type,
            is_public=True, is_supergroup=is_supergroup, has_valid_topics=True,
            topic_count=len(topics), topics=topics, supported=True, requires_public_confirm=True,
            reason=f"WARNING: Supergroup has public username '@{username}'. Anyone can view uploaded files unless made private!",
            export_probe_ok=probe_ok,
        )

    return DestinationAssessment(
        target=target, title=title, chat_type=chat_type,
        is_public=False, is_supergroup=is_supergroup, has_valid_topics=True,
        topic_count=len(topics), topics=topics, supported=True, requires_public_confirm=False,
        reason="Supported private forum-enabled supergroup.",
        export_probe_ok=probe_ok,
    )
