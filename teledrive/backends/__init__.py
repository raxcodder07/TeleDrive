"""Storage backends package."""

from .base import StorageBackend, StorageError
from .destination import DestinationAssessment, assess_destination
from .telegram_tdln import TelegramTdlnBackend

__all__ = [
    "DestinationAssessment",
    "StorageBackend",
    "StorageError",
    "TelegramTdlnBackend",
    "assess_destination",
]
