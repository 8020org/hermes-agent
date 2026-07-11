"""Native 8020 Nextcloud semantic-tool plugin."""

from __future__ import annotations

from . import client, schemas, tools


_TOOLS = (
    ("nc_file_find", "nextcloud_8020_files", schemas.NC_FILE_FIND, tools.nc_file_find, client.files_available, "🔎"),
    ("nc_file_read", "nextcloud_8020_files", schemas.NC_FILE_READ, tools.nc_file_read, client.files_available, "📄"),
    ("nc_file_write", "nextcloud_8020_files", schemas.NC_FILE_WRITE, tools.nc_file_write, client.files_available, "📝"),
    ("nc_file_move", "nextcloud_8020_files", schemas.NC_FILE_MOVE, tools.nc_file_move, client.files_available, "📁"),
    ("nc_mail_find", "nextcloud_8020_mail", schemas.NC_MAIL_FIND, tools.nc_mail_find, client.mail_read_available, "✉️"),
    ("nc_mail_get", "nextcloud_8020_mail", schemas.NC_MAIL_GET, tools.nc_mail_get, client.mail_read_available, "📨"),
    ("nc_mail_attachment_save", "nextcloud_8020_mail", schemas.NC_MAIL_ATTACHMENT_SAVE, tools.nc_mail_attachment_save, client.mail_read_available, "📎"),
    ("nc_mail_draft", "nextcloud_8020_mail", schemas.NC_MAIL_DRAFT, tools.nc_mail_draft, client.mail_draft_available, "📝"),
    ("nc_contact_upsert", "nextcloud_8020_contacts", schemas.NC_CONTACT_UPSERT, tools.nc_contact_upsert, client.contacts_available, "👤"),
    ("nc_calendar_upsert", "nextcloud_8020_calendar", schemas.NC_CALENDAR_UPSERT, tools.nc_calendar_upsert, client.calendar_available, "📅"),
    ("nc_deck_card_upsert", "nextcloud_8020_deck", schemas.NC_DECK_CARD_UPSERT, tools.nc_deck_card_upsert, client.deck_available, "🗂️"),
    ("nc_notify", "nextcloud_8020_notifications", schemas.NC_NOTIFY, tools.nc_notify, client.notifications_available, "🔔"),
)


def register(ctx) -> None:
    """Register the closed operations in least-privilege domain toolsets."""
    for name, toolset, schema, handler, check_fn, emoji in _TOOLS:
        ctx.register_tool(
            name=name,
            toolset=toolset,
            schema=schema,
            handler=handler,
            check_fn=check_fn,
            emoji=emoji,
        )
