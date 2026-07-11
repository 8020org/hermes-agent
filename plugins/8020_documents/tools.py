"""Hermes handler for the closed 8020 document operation."""

from __future__ import annotations

import json
from typing import Any

from .renderer import render_offer


def render_offer_pdf(args: dict[str, Any], **_: Any) -> str:
    return json.dumps(render_offer(args), ensure_ascii=False, sort_keys=True)
