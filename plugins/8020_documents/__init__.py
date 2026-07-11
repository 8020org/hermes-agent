"""Native 8020 business-document renderer plugin."""

from __future__ import annotations

from .renderer import renderer_available
from .schemas import RENDER_OFFER_PDF
from .tools import render_offer_pdf


def register(ctx) -> None:
    """Register the single closed offer-rendering operation."""
    ctx.register_tool(
        name="render_offer_pdf",
        toolset="8020_documents",
        schema=RENDER_OFFER_PDF,
        handler=render_offer_pdf,
        check_fn=renderer_available,
        emoji="📄",
    )
