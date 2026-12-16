"""Pure text helpers for official game replies (ported from the xiuxian ``reply_parsing``).

Durations are anchored to ``请在…后`` / ``剩余…`` style phrases so unrelated numbers
(rewards, previous activity lengths) never inflate a cooldown.
"""
from __future__ import annotations

import re
from typing import Sequence

_DURATION_UNIT_PATTERNS: tuple[tuple[str, int], ...] = (
    (r"(\d+)\s*(?:天|日|d|D)", 86400),
    (r"(\d+)\s*(?:小时|小時|h|H)", 3600),
    (r"(\d+)\s*(?:分钟|分鐘|分|m|M)", 60),
    (r"(\d+)\s*(?:秒钟|秒鐘|秒|s|S)", 1),
)
_COMPACT_CLOCK_RE = re.compile(r"(\d+)[:：](\d{1,2})(?:[:：](\d{1,2}))?")
_COOLDOWN_ANCHOR_RE = re.compile(r"(?:请在|請在)([^后後]{1,40}?)(?:后|後)")
_REMAINING_TIME_ANCHOR_RE = re.compile(
    r"(?:剩[余餘]|[还還](?:剩|需)|尚需|仍需|(?:需要?(?:再)?|请|請)等待)"
    r"\s*(?:冷[却卻])?\s*(?:时间|時間)?\s*(?:[:：]|为|為)?\s*(?:约|約)?\s*"
    r"((?:\d+\s*(?:天|日|小时|小時|分钟|分鐘|分|秒钟|秒鐘|秒|[dhmsDHMS])\s*)+"
    r"|\d+[:：]\d{1,2}(?:[:：]\d{1,2})?)")
DEFAULT_COOLDOWN_MARKERS = ("冷却", "冷卻", "请在", "請在", "尚未平复", "尚未平復", "调息", "調息", "后再", "後再")


def plain(value: object) -> str:
    return str(value or "").replace("**", "").replace("`", "")


def _parse_duration_text(text: str) -> int | None:
    total = 0
    matched = False
    for pattern, multiplier in _DURATION_UNIT_PATTERNS:
        m = re.search(pattern, text)
        if not m:
            continue
        total += int(m.group(1)) * multiplier
        matched = True
    if matched:
        return total
    compact = _COMPACT_CLOCK_RE.search(text)
    if compact:
        parts = [int(p) for p in compact.groups() if p is not None]
        if len(parts) == 2:
            return parts[0] * 60 + parts[1]
        return parts[0] * 3600 + parts[1] * 60 + parts[2]
    return None


def parse_cooldown_seconds(text: str | None, markers: Sequence[str] = DEFAULT_COOLDOWN_MARKERS) -> int | None:
    """Return the remaining cooldown announced by an official reply, if any."""
    normalized = plain(text).strip().replace("個", "")
    if not normalized:
        return None
    for pattern in (_COOLDOWN_ANCHOR_RE, _REMAINING_TIME_ANCHOR_RE):
        for anchor in pattern.finditer(normalized):
            parsed = _parse_duration_text(anchor.group(1))
            if parsed is not None:
                return parsed
    if markers and not any(marker in normalized for marker in markers):
        return None
    return _parse_duration_text(normalized)
