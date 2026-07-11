"""Narrow read-only fixture connector tools for the 8020 showcase."""

from __future__ import annotations

from . import client, schemas, tools


_TOOLS = (
    ("bank_list_accounts", schemas.BANK_LIST_ACCOUNTS, tools.bank_list_accounts, client.available, "🏦"),
    ("bank_list_transactions", schemas.BANK_LIST_TRANSACTIONS, tools.bank_list_transactions, client.available, "📑"),
    ("lookup_price", schemas.LOOKUP_PRICE, tools.lookup_price, client.available, "💶"),
)


def register(ctx) -> None:
    for name, schema, handler, check_fn, emoji in _TOOLS:
        ctx.register_tool(
            name=name,
            toolset="glaswerk_fixture",
            schema=schema,
            handler=handler,
            check_fn=check_fn,
            emoji=emoji,
        )
