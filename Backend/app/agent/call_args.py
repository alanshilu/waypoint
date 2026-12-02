"""
A tool call's arguments as the tool sees them: an argument set to the function's own default is the same call as
leaving it out. generate_routes(trip_id=6) and generate_routes(trip_id=6, force=False) are one call, so the per-turn
cache (orchestrator.py) serves the second, and check f (evals/checks.py) counts them as a repeat.
"""

from __future__ import annotations

import inspect
from collections.abc import Callable
from functools import lru_cache
from typing import Any


@lru_cache(maxsize=64)
def _defaults(func: Callable) -> dict[str, Any]:
    try:
        params = inspect.signature(func).parameters.values()
    except (TypeError, ValueError):  # a builtin or an object with no signature: nothing to drop
        return {}
    return {p.name: p.default for p in params if p.default is not inspect.Parameter.empty}


def without_defaults(func: Callable | None, args: dict) -> dict:
    """args without those equal to func's default for them."""
    defaults = _defaults(func) if func is not None else {}
    return {k: v for k, v in args.items() if not (k in defaults and defaults[k] == v and type(defaults[k]) is type(v))}
