"""Regression: large binary packages must not be sent in iframe HTML."""
import io
from types import SimpleNamespace
from unittest.mock import patch

import pymupdf as fitz
import pytest

from engine import _page_blocks
from exporter import _same_bytes
from share_package import share_anki_package


@pytest.mark.parametrize("size,manual", [(1024, False), (20 * 1024 * 1024, True)])
def test_share_uses_binary_media_url_without_embedding_package(size, manual):
    payload = b"x" * size
    manager = SimpleNamespace(add=lambda *args, **kwargs: "/media/verified.apkg")
    with (
        patch("streamlit.runtime.exists", return_value=True),
        patch("streamlit.runtime.get_instance", return_value=SimpleNamespace(media_file_mgr=manager)),
        patch.object(manager, "add", wraps=manager.add) as add,
        patch("share_package.components.html") as html,
    ):
        share_anki_package(payload)
    args, kwargs = add.call_args
    assert args[0] is payload
    assert kwargs["file_name"] == "anki_studio.apkg"
    assert kwargs["is_for_static_download"]
    markup = html.call_args.args[0]
    assert len(markup) < 12000
    assert '"/media/verified.apkg"' in markup
    assert "const manualPrepare = " + str(manual).lower() in markup
    assert "response.blob()" in markup
    assert "await shareNavigator.share(shareData)" in markup
    assert "atob(" not in markup and "base64" not in markup.lower().replace("base64 copy", "")


def test_failed_optional_share_does_not_break_download():
    with (
        patch("streamlit.runtime.exists", return_value=True),
        patch("streamlit.runtime.get_instance", side_effect=RuntimeError("unavailable")),
        patch("share_package.st.caption") as caption,
        patch("share_package.components.html") as html,
    ):
        share_anki_package(b"PK")
    assert caption.called and not html.called


def test_exact_media_comparison_crosses_chunk_boundaries():
    raw = b"a" * (1024 * 1024) + b"b" * (1024 * 1024) + b"c"
    assert _same_bytes(io.BytesIO(raw), raw)
    assert not _same_bytes(io.BytesIO(raw[:-1]), raw)
    assert not _same_bytes(io.BytesIO(raw + b"x"), raw)
    assert not _same_bytes(io.BytesIO(raw[:-1] + b"x"), raw)


def test_lightweight_pdf_blocks_keep_text_geometry_image_dimensions_and_order():
    with fitz.open() as doc:
        page = doc.new_page()
        page.insert_text((40, 40), "CARTE")
        pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 100, 200), False)
        pix.clear_with(180)
        page.insert_image(fitz.Rect(40, 60, 140, 260), pixmap=pix)
        page.insert_text((40, 280), "Answer")
        full = page.get_text("rawdict")["blocks"]
        light = _page_blocks(page)
        assert [b["type"] for b in light] == [b["type"] for b in full]
        for a, b in zip(light, full):
            if a["type"] == 0:
                assert a["bbox"] == b["bbox"]
                assert a["lines"] == b["lines"]
            else:
                assert "image" not in a
                assert (a["number"], a["bbox"], a["width"], a["height"]) == (
                    b["number"], b["bbox"], b["width"], b["height"]
                )
