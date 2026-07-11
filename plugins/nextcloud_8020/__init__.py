"""Native 8020 Nextcloud semantic-tool plugin."""

from __future__ import annotations

from . import client, schemas, tools


_TOOLS = (
    ("nc_file_find", schemas.NC_FILE_FIND, tools.nc_file_find, client.files_available, "🔎"),
    ("nc_file_read", schemas.NC_FILE_READ, tools.nc_file_read, client.files_available, "📄"),
    ("nc_file_write", schemas.NC_FILE_WRITE, tools.nc_file_write, client.files_available, "📝"),
    ("nc_mail_find", schemas.NC_MAIL_FIND, tools.nc_mail_find, client.mail_read_available, "✉️"),
    ("nc_mail_get", schemas.NC_MAIL_GET, tools.nc_mail_get, client.mail_read_available, "📨"),
    ("nc_mail_draft", schemas.NC_MAIL_DRAFT, tools.nc_mail_draft, client.mail_draft_available, "📝"),
    ("nc_contact_upsert", schemas.NC_CONTACT_UPSERT, tools.nc_contact_upsert, client.contacts_available, "👤"),
    ("nc_calendar_upsert", schemas.NC_CALENDAR_UPSERT, tools.nc_calendar_upsert, client.calendar_available, "📅"),
    ("nc_deck_card_upsert", schemas.NC_DECK_CARD_UPSERT, tools.nc_deck_card_upsert, client.deck_available, "🗂️"),
    ("nc_notify", schemas.NC_NOTIFY, tools.nc_notify, client.notifications_available, "🔔"),
)


def register(ctx) -> None:
    """Register the closed 8020 Nextcloud surface as one opt-in toolset."""
    for name, schema, handler, check_fn, emoji in _TOOLS:
        ctx.register_tool(
            name=name,
            toolset="nextcloud_8020",
            schema=schema,
            handler=handler,
            check_fn=check_fn,
            emoji=emoji,
        )
