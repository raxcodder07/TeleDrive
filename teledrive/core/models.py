"""Shared data models for TeleDrive."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Any, Dict, Optional


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class FileRecord:
    """Catalog entry representing a remotely stored (and optionally cached) file."""

    id: str
    filename: str
    extension: str
    folder: str
    size_bytes: int
    sha256: str
    uploaded_at: str
    backend: str
    remote_chat: str
    remote_topic_id: Optional[int]
    remote_message_id: Optional[int]
    remote_available: bool
    local_source_path: Optional[str]
    cache_path: Optional[str]
    downloaded_path: Optional[str]
    caption: Optional[str]
    last_accessed_at: Optional[str]
    verified_at: Optional[str]
    notes: Optional[str]

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class QueueJob:
    """Persistent upload/transfer queue job with crash-safe duplicate marker."""

    id: str
    kind: str
    filename: str
    virtual_dir: str
    topic_id: int
    staging_path: Optional[str]
    size_bytes: int
    sha256: Optional[str]
    upload_marker: Optional[str]
    state: str  # queued | uploading | needs_verification | completed | failed | cancelled
    attempts: int
    next_retry_at: float
    last_error: Optional[str]
    remote_file_id: Optional[str]
    remote_message_id: Optional[int]
    created_at: str
    updated_at: str

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class VirtualEntry:
    """Directory entry exposed by TeleDriveService and TeleDriveFS."""

    name: str
    virtual_dir: str
    is_dir: bool
    size_bytes: int
    mtime: float
    source: str  # topic | logical_folder | remote | cached | queued | uploading | needs_verification | failed
    file_id: Optional[str] = None
    job_id: Optional[str] = None
    topic_id: Optional[int] = None
    local_path: Optional[str] = None
    remote_message_id: Optional[int] = None
