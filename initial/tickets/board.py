"""Minimal TicketBoard web page (server-rendered shell; data via /api/tickets/)."""
from __future__ import annotations

from pathlib import Path

from django.http import HttpResponse

_PAGE = Path(__file__).resolve().parent / "board.html"


def board(request):
    """GET /board/ -- a small page that drives the list API with fetch()."""
    return HttpResponse(_PAGE.read_text(encoding="utf-8"), content_type="text/html; charset=utf-8")
