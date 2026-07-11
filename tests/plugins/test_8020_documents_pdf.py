from __future__ import annotations

import importlib
import json
import subprocess
import sys
from io import BytesIO

import pytest

from tests.plugins.test_8020_documents_contract import valid_offer


renderer = importlib.import_module("plugins.8020_documents.renderer")


@pytest.mark.skipif(not renderer.renderer_available(), reason="WeasyPrint is not installed")
def test_real_render_is_deterministic_valid_and_contains_semantic_text():
    pypdf = pytest.importorskip("pypdf")
    offer = renderer.validate_offer(valid_offer())
    first = renderer._render_bytes(offer)
    second = renderer._render_bytes(offer)
    assert first == second
    reader = pypdf.PdfReader(BytesIO(first))
    assert len(reader.pages) >= 1
    text = "\n".join(page.extract_text() or "" for page in reader.pages)
    for expected in (
        "A-20260710-A7K3",
        "Anna Becker",
        "WVWZZZCDZPW123456",
        "Frontscheibe mit Sensorhalter",
        "ADAS-Kalibrierung",
        "1.000,00 EUR",
        "190,00 EUR",
        "1.190,00 EUR",
        "31.07.2026",
    ):
        assert expected in text


@pytest.mark.skipif(not renderer.renderer_available(), reason="WeasyPrint is not installed")
def test_real_render_is_byte_identical_across_fresh_processes():
    program = """
import hashlib, importlib, json, sys
r = importlib.import_module('plugins.8020_documents.renderer')
offer = r.validate_offer(json.load(sys.stdin))
sys.stdout.write(hashlib.sha256(r._render_bytes(offer)).hexdigest())
"""
    encoded = json.dumps(valid_offer(), ensure_ascii=False)
    hashes = []
    for _ in range(2):
        completed = subprocess.run(
            [sys.executable, "-c", program],
            input=encoded,
            text=True,
            capture_output=True,
            check=True,
        )
        hashes.append(completed.stdout)
    assert len(hashes[0]) == 64
    assert hashes[0] == hashes[1]


@pytest.mark.skipif(not renderer.renderer_available(), reason="WeasyPrint is not installed")
def test_fixed_template_escapes_untrusted_text_without_external_fetch(monkeypatch):
    offer = valid_offer()
    offer["customer"]["name"] = '<img src="https://example.invalid/leak">Anna & Co.'
    calls = []
    original = renderer._deny_external_fetch

    def observe(url, *args, **kwargs):
        calls.append(url)
        return original(url, *args, **kwargs)

    monkeypatch.setattr(renderer, "_deny_external_fetch", observe)
    pdf = renderer._render_bytes(renderer.validate_offer(offer))
    assert pdf.startswith(b"%PDF-")
    assert calls and all(url.startswith("data:") for url in calls)
