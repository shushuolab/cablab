"""Depth tier context helpers (leaf module: no app imports, never raises).

Depth tiers are AI-generated per topic; a draft/outline stores the chosen tier
slug in `depth_type` and mirrors the full option cache in `depth_options_json`.
Downstream prompt injection points use `format_depth_context` to render the
chosen tier as rich text ("label" + description) instead of a bare slug token;
legacy rows without the option cache fall back to the bare slug (= old
behavior). All functions are defensive: dirty/missing caches degrade silently
because they run inside generation workers that must not crash on bad data.
"""

import json
import logging

logger = logging.getLogger(__name__)


def _coerce_options(depth_options: list | str | None) -> list:
    """Normalize the option cache to a list of dicts; anything else -> []."""
    if depth_options is None:
        return []
    if isinstance(depth_options, str):
        try:
            depth_options = json.loads(depth_options)
        except (ValueError, TypeError):
            return []
    if not isinstance(depth_options, list):
        return []
    return [opt for opt in depth_options if isinstance(opt, dict)]


def find_depth_option(depth_type: str | None, depth_options: list | str | None) -> dict | None:
    """Return the cached option dict whose slug equals depth_type, else None."""
    if not depth_type:
        return None
    for opt in _coerce_options(depth_options):
        if opt.get("depth_type") == depth_type:
            return opt
    return None


def format_depth_context(depth_type: str | None, depth_options: list | str | None) -> str:
    """Render the chosen depth tier for prompt injection.

    Hit with full data -> "label"(slug): description, estimated duration X;
    hit without description -> "label"(slug) (+ duration);
    miss / no cache / dirty data -> bare slug (today's behavior, zero regression);
    falsy depth_type -> "" (matches the existing `draft.depth_type or ""` idiom).
    """
    if not depth_type:
        return ""
    opt = find_depth_option(depth_type, depth_options)
    if opt is None:
        return depth_type
    label = str(opt.get("label") or "").strip()
    description = str(opt.get("description") or "").strip()
    duration = str(opt.get("estimated_duration") or "").strip()
    head = f"「{label}」({depth_type})" if label else depth_type
    parts = [head]
    if description:
        parts.append(f": {description}")
    if duration:
        parts.append(f", 预计学习时长 {duration}")
    return "".join(parts)


def compute_depth_label(depth_type: str | None, depth_options: list | str | None) -> str | None:
    """Human-readable label of the chosen tier for API responses; None on miss."""
    opt = find_depth_option(depth_type, depth_options)
    if opt is None:
        return None
    label = str(opt.get("label") or "").strip()
    return label or None
