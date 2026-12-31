"""Persistent queue package."""

from .store import STATE_SCHEMA_VERSION, StateStore

__all__ = ["STATE_SCHEMA_VERSION", "StateStore"]
