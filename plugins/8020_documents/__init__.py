"""Native 8020 business-document renderer plugin."""

from __future__ import annotations

from .invoice_extractor import extractor_available
from .renderer import renderer_available
from .schemas import EXTRACT_INVOICE_DOCUMENT, RENDER_OFFER_PDF
from .tools import extract_invoice_document, render_offer_pdf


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
    ctx.register_tool(
        name="extract_invoice_document",
        toolset="8020_invoice_documents",
        schema=EXTRACT_INVOICE_DOCUMENT,
        handler=extract_invoice_document,
        check_fn=extractor_available,
        emoji="🧾",
    )
