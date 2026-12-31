"""Provider-agnostic storage backend interface."""

from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any, Dict, List, Optional

from ..core.models import FileRecord


class StorageError(RuntimeError):
    """Structured error raised by storage backends."""

    def __init__(
        self,
        message: str,
        code: str = "error",
        retryable: bool = False,
        exit_code: int = 1,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.retryable = retryable
        self.exit_code = exit_code


class StorageBackend(ABC):
    """Abstract storage backend so non-Telegram providers can be added cleanly later."""

    @abstractmethod
    def health(self) -> Dict[str, Any]:
        """Return backend health, auth status, and version metadata."""

    @abstractmethod
    def list_files(self, folder: Optional[str] = None) -> List[FileRecord]:
        """List catalogued files."""

    @abstractmethod
    def search(self, query: str, folder: Optional[str] = None) -> List[FileRecord]:
        """Search file metadata."""

    @abstractmethod
    def upload(
        self,
        local_path: Path,
        folder: str = "General",
        topic_id: Optional[int] = None,
        caption: Optional[str] = None,
        dry_run: bool = False,
        notes: Optional[str] = None,
        file_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Upload a local file without deleting the local source."""

    @abstractmethod
    def download(
        self,
        file_id: str,
        destination: Optional[Path] = None,
        use_cache: bool = True,
        verify: bool = True,
        overwrite: bool = False,
    ) -> Dict[str, Any]:
        """Download a stored file and verify SHA-256 where known."""

    @abstractmethod
    def metadata(self, file_id: str) -> Optional[FileRecord]:
        """Return catalog metadata for a file ID."""

    @abstractmethod
    def check_availability(self, file_id: str) -> Dict[str, Any]:
        """Check local, cache, and remote availability."""

    @abstractmethod
    def fetch_recent_messages(self, limit: int = 30, topic_id: Optional[int] = None) -> List[Dict[str, Any]]:
        """Fetch recent remote metadata without downloading file bytes."""

    @abstractmethod
    def cache_status(self) -> Dict[str, Any]:
        """Inspect local cache usage."""

    @abstractmethod
    def cache_clean(self, target_bytes: Optional[int] = None, dry_run: bool = True) -> Dict[str, Any]:
        """Safely evict oldest unused cached copies."""
