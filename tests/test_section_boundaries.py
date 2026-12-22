"""Regression: source labels immediately before the next CARTE are not answers."""

import copy
import hashlib
import json
import sqlite3
import zipfile
import io

import pymupdf as fitz

from engine import parse_pdf, render_blocks
from exporter import build_apkg, fields_for, cloze_numbers
from manual_workflow import apply_corrections, make_request
from project import load_project, save_project


def physics_pdf(tail="Capillarité", next_title="La capillarité correspond à un phénomène de surface.", *, body=True, first_title="Interface liquide-solide"):
    with fitz.open() as doc:
        p = doc.new_page()
        for x, y, text in [
            (40, 40, "CARTE"),
            (40, 70, first_title),
        ] + ([(60, 100, "- Force tangentielle"), (60, 120, "- Angle de contact")] if body else []) + [
            (40, 270, tail),
            (40, 300, "CARTE CLOZE"),
            (40, 330, next_title),
            (60, 365, "- {{c1::Un liquide}} et {{c2::un tube}}."),
        ]:
            p.insert_text((x, y), text)
        if body:
            pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 90, 50), False)
            pix.clear_with(120)
            p.insert_image(fitz.Rect(65, 150, 155, 200), pixmap=pix)
        return doc.tobytes()


def test_previous_section_label_is_removed_from_preview_prompt_and_actual_anki_fields(tmp_path):
    data = physics_pdf()
    digest = hashlib.sha256(data).hexdigest()
    cards = parse_pdf(data)
    before, after = cards
    assert before["blocks"][-1]["text"] == "Capillarité"
    assert before["blocks"][-1]["next_section_heading"] == "Capillarité"
    assert "Capillarité" not in before["back"]
    assert "Force tangentielle" in before["back"] and "<img" in before["back"]
    assert "capillarité" in after["front"].casefold()
    assert cloze_numbers(fields_for(after)[0]) == {1, 2}
    req, states = make_request(cards, digest)
    assert not any(line.get("text") == "Capillarité" for line in req["cards"][0]["lines"])
    assert len(req["cards"]) == 2
    response = dict(req, cards=[
        dict(id=req["cards"][0]["id"], front="Interface liquide-solide — Quelles grandeurs ?", move_source_title=True),
        dict(id=req["cards"][1]["id"], front=req["cards"][1]["front"], move_source_title=False),
    ])
    corrected, _ = apply_corrections(cards, digest, req, states, json.dumps(response, ensure_ascii=False))
    assert "Capillarité" not in fields_for(corrected[0])[1]
    assert fields_for(corrected[1]) == fields_for(after)
    assert corrected[0]["media"] == before["media"]
    # Save an actual export and inspect its database, not just the preview.
    raw, plan = build_apkg(corrected, set(), "Regression", digest)
    assert plan["notes"] == 2 and plan["cards"] == 3
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        db_path = tmp_path / "collection.anki2"
        db_path.write_bytes(archive.read("collection.anki2"))
    with sqlite3.connect(db_path) as db:
        back = db.execute("select flds from notes where mid=1987343001").fetchone()[0].split("\x1f")[1]
        assert "Capillarité" not in back and "Angle de contact" in back and "<img" in back


def test_old_project_reloads_and_does_not_restore_stranded_heading():
    data = physics_pdf()
    cards = parse_pdf(data)
    legacy = copy.deepcopy(cards)
    legacy[0]["blocks"][-1].pop("next_section_heading")
    legacy[0]["back"] = render_blocks(legacy[0]["blocks"])
    assert "Capillarité" in legacy[0]["back"]
    digest = hashlib.sha256(data).hexdigest()
    req, states = make_request(legacy, digest)
    restored_project = load_project(save_project(data, legacy, exchange=dict(request=req, states=states)))
    restored = restored_project["cards"]
    # A JSON response generated before the upgrade is still applicable.
    response = dict(req, cards=[dict(id=c["id"], front=c["front"], move_source_title=False) for c in req["cards"]])
    corrected, _ = apply_corrections(restored, digest, req, states, json.dumps(response, ensure_ascii=False))
    assert "Capillarité" not in fields_for(corrected[0])[1]
    assert "Capillarité" not in fields_for(restored[0])[1]
    assert restored[0]["source_elements"] == legacy[0]["source_elements"] or json.dumps(restored[0]["source_elements"]) == json.dumps(legacy[0]["source_elements"])
    assert fields_for(restored[1]) == fields_for(cards[1])
    restored[0]["blocks"][-1]["text"] = "Une annotation ajoutée par l’utilisateur"
    assert "Une annotation" in fields_for(restored[0])[1]


def test_nonmatching_and_bulleted_answers_are_not_hidden():
    for tail, title in [
        ("Capillarité", "Pression hydrostatique"),
        ("- Capillarité", "La capillarité correspond à un phénomène."),
        ("{{c3::Capillarité}}", "La capillarité correspond à un phénomène."),
        ("Capillarité.", "La capillarité correspond à un phénomène."),
    ]:
        cards = parse_pdf(physics_pdf(tail, title))
        assert "Capillarité" in fields_for(cards[0])[1]


def test_only_answer_is_not_hidden():
    cards = parse_pdf(physics_pdf(body=False))
    assert "Capillarité" in fields_for(cards[0])[1]


def test_other_section_titles_follow_the_same_rule_instead_of_a_word_list():
    cards = parse_pdf(physics_pdf(
        tail="Interface liquide-solide",
        next_title="A l'interface liquide-solide, les interactions sont importantes.",
        first_title="Interface liquide-gaz",
    ))
    assert "Interface liquide-solide" not in fields_for(cards[0])[1]
    assert "interface liquide-solide" in cards[1]["front"].casefold()


def test_heading_of_current_card_is_not_hidden_just_because_next_card_reuses_it():
    cards = parse_pdf(physics_pdf(
        tail="Interface liquide-solide",
        next_title="A l'interface liquide-solide, les interactions sont importantes.",
    ))
    assert "Interface liquide-solide" in fields_for(cards[0])[1]



def test_plural_section_heading_after_image_not_attached_to_previous_answer():
    data = physics_pdf(
        tail="Dipôles électrostatiques",
        next_title="Dipôle électrique : deux charges opposées",
        first_title="Champ près de la surface extérieure",
    )
    cards = parse_pdf(data)
    assert "Dipôles électrostatiques" not in fields_for(cards[0])[1]
    assert "Force tangentielle" in fields_for(cards[0])[1]
    assert "<img" in fields_for(cards[0])[1]
    assert "Dipôle électrique" in cards[1]["front"]
    restored = load_project(save_project(data, cards))["cards"]
    assert fields_for(restored[0]) == fields_for(cards[0])


def test_similar_word_is_not_enough_if_it_is_part_of_current_answer():
    cards = parse_pdf(physics_pdf(
        tail="Dipôles électrostatiques",
        next_title="Dipôle électrique : deux charges opposées",
        first_title="Moment d'un dipôle",
    ))
    assert "Dipôles électrostatiques" in fields_for(cards[0])[1]
