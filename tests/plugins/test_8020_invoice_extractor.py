from __future__ import annotations

import hashlib
import importlib
from pathlib import Path

import pytest

invoice_extractor = importlib.import_module("plugins.8020_documents.invoice_extractor")


def test_extracts_actor_scoped_xml_without_writes(tmp_path: Path, monkeypatch) -> None:
    root = tmp_path / "workspace"
    source = root / "8020" / "Eingang" / "rechnung.xml"
    source.parent.mkdir(parents=True)
    content = b'<?xml version="1.0" encoding="UTF-8"?><Invoice><ID>R-1</ID></Invoice>'
    source.write_bytes(content)
    monkeypatch.setitem(invoice_extractor.WORKSPACE_ROOTS, "nc:test", root)

    result = invoice_extractor.extract_invoice(
        "/8020/Eingang/rechnung.xml", actor="nc:test"
    )

    assert result["method"] == "xml"
    assert result["sha256"] == hashlib.sha256(content).hexdigest()
    assert "<ID>R-1</ID>" in result["text"]
    assert result["truncated"] is False


@pytest.mark.parametrize(
    "path",
    ["relative.pdf", "/../secret.pdf", "/8020/Eingang/note.txt"],
)
def test_rejects_unsafe_or_unsupported_sources(tmp_path: Path, monkeypatch, path: str) -> None:
    root = tmp_path / "workspace"
    root.mkdir()
    (root / "secret.pdf").write_bytes(b"%PDF")
    (root / "8020" / "Eingang").mkdir(parents=True)
    (root / "8020" / "Eingang" / "note.txt").write_text("x")
    monkeypatch.setitem(invoice_extractor.WORKSPACE_ROOTS, "nc:test", root)

    with pytest.raises(invoice_extractor.InvoiceExtractionError):
        invoice_extractor.extract_invoice(path, actor="nc:test")


def test_requires_configured_actor(tmp_path: Path) -> None:
    with pytest.raises(PermissionError):
        invoice_extractor.extract_invoice("/invoice.xml", actor="nc:unknown")
