"""Embedded, incremental full-text search."""

from .index import Hit, Index
from ._snapshot import Snapshot

__all__ = ["Hit", "Index", "Snapshot"]
