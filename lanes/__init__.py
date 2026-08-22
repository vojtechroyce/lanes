"""lanes: coordination layer for parallel AI coding agents."""
from __future__ import annotations

from .models import DEFAULT_TTL_SECONDS, Event, LaneError, LaneHeld, Lease
from .store import LaneStore, discover_dir

__version__ = "0.1.0"
__all__ = [
    "DEFAULT_TTL_SECONDS",
    "Event",
    "LaneError",
    "LaneHeld",
    "Lease",
    "LaneStore",
    "discover_dir",
    "__version__",
]
