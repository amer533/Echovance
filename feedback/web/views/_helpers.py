"""Small helpers shared by several web views (pagination, query strings, SVG trend bars)."""
from __future__ import annotations

from django.core.paginator import Paginator


def _page(request, qs, per_page=25):
    return Paginator(qs, per_page).get_page(request.GET.get("page"))


def _query_without_page(request) -> str:
    q = request.GET.copy()
    q.pop("page", None)
    return q.urlencode()


def chart_bars(series: list[dict], highlight: tuple | None = None) -> dict:
    """Pre-compute SVG bar geometry for a weekly series (keeps templates logic-free)."""
    if not series:
        return {"bars": [], "max": 0}
    peak = max(max(p["count"] for p in series), 1)
    width, gap = 100 / len(series), 0.6
    bars = []
    for i, p in enumerate(series):
        h = p["count"] / peak * 100
        is_hl = bool(highlight and p["start"] == highlight[0] and p["end"] == highlight[1])
        bars.append({**p, "x": i * width + gap / 2, "w": width - gap, "h": h, "y": 100 - h, "highlight": is_hl,
                     "share_pct": round(p["count"] / p["volume"] * 100, 1) if p.get("volume") else None})
    return {"bars": bars, "max": peak}
