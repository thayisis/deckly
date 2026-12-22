"""Streamlit AppTest exercises reruns; uploaded PDF bytes replace unsupported upload widget."""

import io
import pytest
from unittest.mock import patch
from pathlib import Path

from streamlit.testing.v1 import AppTest

from test_regressions import pdf


def button(at, label):
    # The export label includes the number of exclusions, or "toutes" when
    # every note is exportable; match the action without requiring stale copy.
    if label == "Exporter les cartes valides en .apkg":
        return next(b for b in at.button if b.label.startswith((
            "Exporter les cartes valides en .apkg",
            "Exporter toutes les cartes en .apkg",
        )))
    return next(b for b in at.button if b.label == label)


def upload():
    f = io.BytesIO(
        pdf(
            [
                (40, 40, "CARTE"),
                (40, 70, "Title"),
                (70, 110, "Answer."),
                (40, 300, "CARTE CLOZE"),
                (40, 330, "Cloze"),
                (70, 370, "No deletion yet."),
                (40, 450, "CARTE OCCLUSION"),
            ]
        )
    )
    f.name = "synthetic.pdf"
    return f


def test_ui_partial_export_and_edit_invalidates_download():
    with patch("streamlit.file_uploader", return_value=upload()):
        at = AppTest.from_file(Path(__file__).resolve().parents[1] / "app.py").run()
        assert not at.exception
        export = button(at, "Exporter les cartes valides en .apkg")
        assert not export.disabled
        export.click().run()
        assert not at.exception
        assert at.session_state["apkg"][:2] == b"PK"
        next(t for t in at.text_area if t.label == "Titre exact").set_value(
            "Corrected title"
        )
        button(at, "Enregistrer les corrections").click().run()
        assert not at.exception
        assert at.session_state["validated"] == set()
        assert at.session_state["apkg"] is None
        assert at.session_state["edits"][0]["title"] == "Corrected title"
        assert not button(at, "Exporter les cartes valides en .apkg").disabled


def test_ui_switch_cards_retains_empty_occlusion_without_review_checkboxes():
    with patch("streamlit.file_uploader", return_value=upload()):
        at = AppTest.from_file(Path(__file__).resolve().parents[1] / "app.py").run()
        assert not at.exception
        assert at.session_state["validated"] == set()
        at.selectbox[0].select(1).run()
        assert not at.exception
        assert any("sans suppression" in str(df.value) for df in at.dataframe)
        at.selectbox[0].select(2).run()
        assert not at.exception
        assert any("Titre absent" in w.value for w in at.warning)
        at.selectbox[0].select(0).run()
        assert not at.exception
        assert at.session_state["validated"] == set()
        assert not button(at, "Exporter les cartes valides en .apkg").disabled


def test_ui_editor_changes_text_indentation_and_restores_source_title():
    with patch("streamlit.file_uploader", return_value=upload()):
        at = AppTest.from_file(Path(__file__).resolve().parents[1] / "app.py").run()
        row_key = "rows_" + at.session_state["digest"] + "_0_0"
        at.session_state[row_key] = {
            "edited_rows": {0: {"Texte": "Corrected answer.", "Retrait": 42}},
            "added_rows": [],
            "deleted_rows": [],
        }
        at.checkbox[0].check()
        button(at, "Enregistrer les corrections").click().run()
        assert not at.exception
        blocks = at.session_state["edits"][0]["blocks"]
        assert blocks[0]["text"] == "Title"
        assert blocks[1]["text"] == "Corrected answer."
        assert blocks[1]["indent"] == 42


def test_ui_title_recovery_is_once_only_after_repeated_saves():
    with patch("streamlit.file_uploader", return_value=upload()):
        at = AppTest.from_file(Path(__file__).resolve().parents[1] / "app.py").run()
        at.checkbox[0].check()
        button(at, "Enregistrer les corrections").click().run()
        assert not at.exception and at.checkbox[0].disabled
        before = at.session_state["edits"][0]["blocks"]
        at.text_area[0].set_value("New title")
        button(at, "Enregistrer les corrections").click().run()
        assert not at.exception
        assert at.session_state["edits"][0]["blocks"] == before


@pytest.mark.parametrize(
    "index,kind,expected_title",
    [
        (15, "CARTE", "Polymère"),
        (4, "CARTE CLOZE", "Systèmes vivants en état de non-équilibre"),
    ],
)
def test_real_reviewed_basic_and_cloze_can_be_validated_and_exported(
    index, kind, expected_title
):
    import os

    path = (
        Path(os.environ.get("ANKI_REFERENCE_DIR", "tests/private-pdfs"))
        / "Anki 1 BIO.pdf"
    )
    if not path.exists():
        pytest.skip("Private biology PDF unavailable")
    f = io.BytesIO(path.read_bytes())
    f.name = "Biologie.pdf"
    with patch("streamlit.file_uploader", return_value=f):
        at = AppTest.from_file(
            Path(__file__).resolve().parents[1] / "app.py", default_timeout=15
        ).run()
        at.selectbox[0].select(index).run()
        assert not at.exception
        assert at.text_area[0].value == expected_title
        assert at.checkbox[0].disabled  # Source already restored exactly once.
        button(at, "Exporter les cartes valides en .apkg").click().run()
        assert not at.exception and at.session_state["apkg"][:2] == b"PK"
        assert not at.error
