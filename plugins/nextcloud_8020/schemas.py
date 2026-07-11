"""Closed model-facing schemas for the 8020 Nextcloud adapter."""

from __future__ import annotations


def _schema(name: str, description: str, properties: dict, required: list[str] | None = None) -> dict:
    parameters = {
        "type": "object",
        "properties": properties,
        "additionalProperties": False,
    }
    if required:
        parameters["required"] = required
    return {"name": name, "description": description, "parameters": parameters}


_RESOURCE_SELECTOR = {
    "file_id": {"type": "string", "description": "Stable Nextcloud file identifier."},
    "path": {"type": "string", "description": "Path visible to the current Nextcloud user."},
}


NC_FILE_FIND = _schema(
    "nc_file_find",
    "Find an accessible Nextcloud file or list a directory with current metadata and ETag.",
    {
        **_RESOURCE_SELECTOR,
        "query": {"type": "string", "description": "Name or path fragment to search for."},
        "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 25},
    },
)

NC_FILE_READ = _schema(
    "nc_file_read",
    "Read one accessible Nextcloud file and return its metadata, ETag, and bounded content.",
    {
        **_RESOURCE_SELECTOR,
        "max_bytes": {"type": "integer", "minimum": 1, "maximum": 10485760, "default": 1048576},
    },
)

NC_FILE_WRITE = _schema(
    "nc_file_write",
    "Create or conditionally update an internal 8020 file and return its native handoff.",
    {
        "path": {"type": "string", "description": "Destination path visible to the current Nextcloud user."},
        "content": {"type": "string", "description": "UTF-8 file content."},
        "if_match": {"type": "string", "description": "Required current ETag when updating an existing file."},
        "if_none_match": {"type": "boolean", "description": "Require that the destination does not yet exist."},
        "content_type": {"type": "string", "enum": ["text/markdown", "text/csv", "text/plain", "application/json"]},
    },
    ["path", "content"],
)

NC_FILE_MOVE = _schema(
    "nc_file_move",
    "Move one accessible source file to its canonical internal 8020 path while preserving its Nextcloud file identity.",
    {
        "file_id": {"type": "string", "description": "Stable Nextcloud file identifier of the source."},
        "target_path": {"type": "string", "description": "Canonical destination path visible to the current user."},
        "if_match": {"type": "string", "description": "Required current source ETag."},
    },
    ["file_id", "target_path", "if_match"],
)

NC_MAIL_FIND = _schema(
    "nc_mail_find",
    "Find accessible Nextcloud Mail accounts, mailboxes, or messages by stable mail references.",
    {
        "account_id": {"type": "integer", "minimum": 1},
        "mailbox_id": {"type": "integer", "minimum": 1},
        "message_id": {"type": "string", "description": "RFC Message-ID."},
        "query": {"type": "string", "description": "Mail search text."},
        "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 25},
    },
)

NC_MAIL_GET = _schema(
    "nc_mail_get",
    "Retrieve one accessible message, its body, thread context, source, or attachment metadata.",
    {
        "message_ref": {"type": "string", "description": "Stable Mail message reference returned by nc_mail_find."},
        "include_body": {"type": "boolean", "default": True},
        "include_thread": {"type": "boolean", "default": False},
        "include_source": {"type": "boolean", "default": False},
        "attachment_id": {"type": "string", "description": "Optional attachment identifier from the message."},
    },
    ["message_ref"],
)

NC_MAIL_ATTACHMENT_SAVE = _schema(
    "nc_mail_attachment_save",
    "Save one Mail attachment through Nextcloud Mail into an existing canonical case document folder.",
    {
        "message_ref": {"type": "string", "description": "Stable Mail message reference returned by nc_mail_find."},
        "attachment_id": {"type": "string", "description": "Attachment identifier returned by nc_mail_get."},
        "target_directory": {"type": "string", "description": "Existing /8020/Vorgänge/.../Dokumente directory."},
        "filename": {"type": "string", "description": "Expected attachment filename without path separators."},
    },
    ["message_ref", "attachment_id", "target_directory", "filename"],
)

_RECIPIENT = {
    "type": "object",
    "properties": {
        "name": {"type": "string"},
        "email": {"type": "string"},
    },
    "required": ["email"],
    "additionalProperties": False,
}

NC_MAIL_DRAFT = _schema(
    "nc_mail_draft",
    "Create or update a real Nextcloud Mail draft for native owner review and sending.",
    {
        "account_id": {"type": "integer", "minimum": 1},
        "draft_id": {"type": "integer", "minimum": 1},
        "subject": {"type": "string"},
        "body_plain": {"type": "string"},
        "to": {"type": "array", "items": _RECIPIENT},
        "cc": {"type": "array", "items": _RECIPIENT},
        "bcc": {"type": "array", "items": _RECIPIENT},
        "in_reply_to_message_id": {"type": "string"},
        "attachment_file_ids": {"type": "array", "items": {"type": "string"}, "maxItems": 10},
    },
    ["account_id", "subject", "body_plain", "to"],
)

NC_CONTACT_UPSERT = _schema(
    "nc_contact_upsert",
    "Create or update a contact by stable vCard UID without merging or deleting contacts.",
    {
        "uid": {"type": "string", "description": "Stable vCard UID."},
        "addressbook": {"type": "string", "description": "Existing address-book name."},
        "display_name": {"type": "string"},
        "given_name": {"type": "string"},
        "family_name": {"type": "string"},
        "email": {"type": "string"},
        "phone": {"type": "string"},
        "organization": {"type": "string"},
        "street": {"type": "string"},
        "postal_code": {"type": "string"},
        "city": {"type": "string"},
        "country": {"type": "string"},
        "if_match": {"type": "string", "description": "Current ETag when updating."},
    },
    ["uid", "display_name"],
)

NC_CALENDAR_UPSERT = _schema(
    "nc_calendar_upsert",
    "Create or update an internal owner event by stable iCalendar UID without external invitees.",
    {
        "uid": {"type": "string", "description": "Stable iCalendar UID."},
        "calendar": {"type": "string", "description": "Existing calendar name."},
        "summary": {"type": "string"},
        "description": {"type": "string"},
        "start": {"type": "string", "description": "ISO 8601 start time."},
        "end": {"type": "string", "description": "ISO 8601 end time."},
        "timezone": {"type": "string"},
        "location": {"type": "string"},
        "reminder_minutes": {"type": "integer", "minimum": 0, "maximum": 10080},
        "if_match": {"type": "string", "description": "Current ETag when updating."},
    },
    ["uid", "summary", "start", "end"],
)

NC_DECK_CARD_UPSERT = _schema(
    "nc_deck_card_upsert",
    "Create or update one case card on the preconfigured 8020 board.",
    {
        "case_id": {"type": "string", "description": "Stable 8020 case identifier."},
        "card_id": {"type": "integer", "minimum": 1},
        "title": {"type": "string"},
        "description": {"type": "string"},
        "state": {"type": "string", "enum": ["aktiv", "wartet_extern", "braucht_mensch", "erledigt"]},
        "due_at": {"type": "string", "description": "Optional ISO 8601 due time."},
    },
    ["case_id", "title", "state"],
)

NC_NOTIFY = _schema(
    "nc_notify",
    "Send a transient internal Nextcloud notification for completion, failure, or owner attention.",
    {
        "kind": {"type": "string", "enum": ["completion", "failure", "attention"]},
        "subject": {"type": "string"},
        "message": {"type": "string"},
        "native_target": {"type": "string", "description": "Native Nextcloud handoff returned by another semantic tool."},
    },
    ["kind", "subject", "message"],
)
