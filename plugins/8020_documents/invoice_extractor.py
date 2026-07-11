"""Read-only, actor-scoped invoice text extraction for 8020."""

from __future__ import annotations

import hashlib
import os
import subprocess
import tempfile
from pathlib import Path
from typing import Any


WORKSPACE_ROOTS = {"nc:georg": Path("/workspaces/georg/nextcloud")}
MAX_FILE_BYTES = 25 * 1024 * 1024
MAX_TEXT_CHARS = 200_000
MAX_OCR_PAGES = 6


class InvoiceExtractionError(ValueError):
    """A safe extraction failure suitable for a tool result."""


def extractor_available() -> bool:
    return all(Path(path).is_file() for path in ("/usr/bin/pdftotext", "/usr/bin/pdfinfo", "/usr/bin/pdftoppm", "/usr/bin/tesseract"))


def _actor() -> str:
    try:
        from gateway.session_context import get_session_env

        return str(get_session_env("HERMES_SESSION_USER_ID") or "").strip()
    except Exception:
        return ""


def _safe_source(actor: str, relative_path: Any) -> tuple[Path, str]:
    root = WORKSPACE_ROOTS.get(actor)
    if root is None:
        raise PermissionError("Dokumentextraktion ist für diese Nextcloud-Sitzung nicht verfügbar")
    if not isinstance(relative_path, str) or not relative_path.startswith("/"):
        raise InvoiceExtractionError("path muss ein actor-relativer Nextcloud-Pfad sein")
    parts = relative_path.removeprefix("/").split("/")
    if not parts or any(part in {"", ".", ".."} for part in parts):
        raise InvoiceExtractionError("path ist ungültig")
    source = root.joinpath(*parts)
    if source.is_symlink() or not source.is_file():
        raise InvoiceExtractionError("Dokument wurde nicht gefunden")
    resolved_root = root.resolve(strict=True)
    resolved = source.resolve(strict=True)
    if not resolved.is_relative_to(resolved_root):
        raise InvoiceExtractionError("Dokument liegt außerhalb des Nextcloud-Arbeitsbereichs")
    if resolved.stat().st_size > MAX_FILE_BYTES:
        raise InvoiceExtractionError("Dokument überschreitet das Extraktionslimit")
    suffix = resolved.suffix.lower()
    if suffix not in {".pdf", ".xml"}:
        raise InvoiceExtractionError("Nur PDF- und XML-Rechnungen werden unterstützt")
    return resolved, suffix


def _run(arguments: list[str], timeout: int = 45) -> subprocess.CompletedProcess[bytes]:
    try:
        result = subprocess.run(
            arguments,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
            timeout=timeout,
            env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"},
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise InvoiceExtractionError("Dokumentextraktion ist vorübergehend fehlgeschlagen") from exc
    if result.returncode != 0:
        raise InvoiceExtractionError("Dokument konnte nicht zuverlässig gelesen werden")
    return result


def _decode(data: bytes) -> str:
    return data.decode("utf-8", errors="replace").replace("\x00", "").strip()


def _pdf_pages(source: Path) -> int:
    info = _decode(_run(["/usr/bin/pdfinfo", str(source)]).stdout)
    for line in info.splitlines():
        if line.lower().startswith("pages:"):
            try:
                return int(line.split(":", 1)[1].strip())
            except ValueError:
                break
    raise InvoiceExtractionError("PDF-Seitenzahl konnte nicht bestimmt werden")


def _ocr_pdf(source: Path, pages: int) -> str:
    if pages > MAX_OCR_PAGES:
        raise InvoiceExtractionError("Scan hat zu viele Seiten für die sichere Extraktion")
    with tempfile.TemporaryDirectory(prefix="8020-invoice-ocr-") as directory:
        prefix = Path(directory) / "page"
        _run([
            "/usr/bin/pdftoppm", "-f", "1", "-l", str(pages), "-r", "400",
            "-gray", "-singlefile" if pages == 1 else "-forcenum", str(source), str(prefix),
        ], timeout=90)
        images = sorted(Path(directory).glob("page*.pgm"))
        if len(images) != pages:
            raise InvoiceExtractionError("Scan-Seiten konnten nicht vollständig gerendert werden")
        texts = []
        for image in images:
            texts.append(_decode(_run([
                "/usr/bin/tesseract", str(image), "stdout", "-l", "deu+eng", "--psm", "6",
            ], timeout=90).stdout))
        return "\n\n".join(texts).strip()


def extract_invoice(relative_path: Any, *, actor: str | None = None) -> dict[str, Any]:
    actor = actor if actor is not None else _actor()
    source, suffix = _safe_source(actor, relative_path)
    raw = source.read_bytes()
    method = "xml"
    pages = 1
    if suffix == ".xml":
        text = _decode(raw)
    else:
        pages = _pdf_pages(source)
        text = _decode(_run(["/usr/bin/pdftotext", "-layout", str(source), "-"]).stdout)
        method = "pdf_text"
        if len("".join(text.split())) < 80:
            text = _ocr_pdf(source, pages)
            method = "pdf_ocr"
    if not text:
        raise InvoiceExtractionError("Dokument enthält keinen zuverlässig extrahierbaren Text")
    truncated = len(text) > MAX_TEXT_CHARS
    return {
        "path": str(relative_path),
        "sha256": hashlib.sha256(raw).hexdigest(),
        "mime_type": "application/xml" if suffix == ".xml" else "application/pdf",
        "method": method,
        "pages": pages,
        "text": text[:MAX_TEXT_CHARS],
        "truncated": truncated,
    }
