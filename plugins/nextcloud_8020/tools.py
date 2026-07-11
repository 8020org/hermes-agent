"""Stateless handlers for the closed 8020 Nextcloud operations."""

from __future__ import annotations

from typing import Any

from .client import call


def nc_file_find(args: dict[str, Any], **_: Any) -> str:
    return call("nc_file_find", args)


def nc_file_read(args: dict[str, Any], **_: Any) -> str:
    return call("nc_file_read", args)


def nc_file_write(args: dict[str, Any], **_: Any) -> str:
    return call("nc_file_write", args)


def nc_file_move(args: dict[str, Any], **_: Any) -> str:
    return call("nc_file_move", args)


def nc_mail_find(args: dict[str, Any], **_: Any) -> str:
    return call("nc_mail_find", args)


def nc_mail_get(args: dict[str, Any], **_: Any) -> str:
    return call("nc_mail_get", args)


def nc_mail_attachment_save(args: dict[str, Any], **_: Any) -> str:
    return call("nc_mail_attachment_save", args)


def nc_mail_draft(args: dict[str, Any], **_: Any) -> str:
    return call("nc_mail_draft", args)


def nc_contact_upsert(args: dict[str, Any], **_: Any) -> str:
    return call("nc_contact_upsert", args)


def nc_calendar_upsert(args: dict[str, Any], **_: Any) -> str:
    return call("nc_calendar_upsert", args)


def nc_deck_card_upsert(args: dict[str, Any], **_: Any) -> str:
    return call("nc_deck_card_upsert", args)


def nc_notify(args: dict[str, Any], **_: Any) -> str:
    return call("nc_notify", args)
