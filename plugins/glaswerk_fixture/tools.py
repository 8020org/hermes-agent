"""Hermes handlers for the three read-only fixture operations."""

from __future__ import annotations

from typing import Any

from . import client


def bank_list_accounts(args: dict[str, Any], **_: Any) -> str:
    return client.list_accounts()


def bank_list_transactions(args: dict[str, Any], **_: Any) -> str:
    return client.list_transactions(args["account_ref"], args.get("cursor"))


def lookup_price(args: dict[str, Any], **_: Any) -> str:
    return client.lookup_price(args)
