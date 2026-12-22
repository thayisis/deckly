"""OneNote numbered lists: layout repair is lossless in project and exported Anki."""
import copy
import hashlib
import io
import json
import re
import sqlite3
import zipfile

import pymupdf as fitz

from engine import parse_pdf, render_blocks
from exporter import build_apkg, fields_for
from manual_workflow import apply_corrections, make_request
from project import save_project, load_project


def clinical_fixture():
    doc = fitz.open()
    p = doc.new_page(width=800, height=700)
    # Replicates the layout faults in the supplied iPad screenshot using
    # independently placed numeral glyphs, merged duplicate text and orphan ')'.
    for x, y, t in [
        (40, 30, "CARTE"), (40, 60, "Développement clinique"),
        (60, 90, "1 Recherche de base (in-vitro en labo)"),
        (60, 110, "2 Expérimentation pré-clinique"),
        (60, 130, "3 Expérimentation clinique"),
        (80, 150, "i."), (105, 164, "Phase I : administration à des êtres humains"),
        (125, 184, "1 Doses recommandées"),
        (110, 204, "2"), (125, 204, "2 action de la molécule"),
        (110, 224, "3"), (125, 224, "3 profil de toxicité"),
        (80, 244, "ii."), (100, 244, ")"), (105, 258, "Phase II : évaluation de l'activité"),
        (125, 278, "1 Réponse, mécanisme d'action"),
        (110, 298, "2"), (125, 298, "2 Profil de toxicité"),
        (110, 318, "3"), (125, 318, "3 Dose"),
        (80, 338, "iii."), (100, 338, ")"), (105, 352, "Phase III : évaluation comparative"),
        (125, 372, "1 Efficacité"), (110, 392, "2"), (125, 392, "2 Toxicité"),
        (125, 412, ")"),
    ]:
        p.insert_text((x, y), t, fontsize=12)
    result = doc.tobytes()
    doc.close()
    return result


def test_repaired_clinical_list_through_project_json_and_apkg(tmp_path):
    data = clinical_fixture()
    digest = hashlib.sha256(data).hexdigest()
    cards = parse_pdf(data)
    original = copy.deepcopy(cards[0]["blocks"])
    legacy = render_blocks(original, legacy_layout=True)
    assert "2 2 action" in legacy and ">ii.</div>" in legacy
    back = fields_for(cards[0])[1]
    assert original == cards[0]["blocks"]
    for marker, phase in (("i.", "I"), ("ii.", "II"), ("iii.", "III")):
        assert f">{marker}</span>Phase {phase} :" in back
    assert "2 2 action" not in back and "3 3 profil" not in back
    assert ">2.</span>action de la molécule" in back
    assert ">3.</span>profil de toxicité" in back
    assert ">2.</span>Toxicité" in back
    assert ">)</div>" not in back
    assert "Recherche de base (in-vitro en labo)" in back
    assert len(re.findall(r"data-level=", back)) == 14
    # Sibling rows share the text column and the original hierarchy is visible.
    margin = lambda label: float(re.search(
        rf'margin-left:([0-9.]+)px[^\n]*{re.escape(label)}', back)[1])
    assert margin("Doses recommandées") == margin("action de la molécule") == margin("profil de toxicité")
    assert margin("Recherche de base") < margin("Phase I :") < margin("Doses recommandées")
    request, states = make_request(cards, digest)
    response = dict(request, cards=[
        dict(id=request["cards"][0]["id"], front="Quelles sont les étapes du développement clinique ?", move_source_title=False)
    ])
    corrected, _ = apply_corrections(cards, digest, request, states, json.dumps(response, ensure_ascii=False))
    loaded = load_project(save_project(data, corrected))["cards"]
    assert fields_for(corrected[0]) == fields_for(loaded[0])
    raw, plan = build_apkg(loaded, set(), "Regression lists", digest)
    assert plan["cards"] == 1
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        db = tmp_path / "collection.anki2"
        db.write_bytes(archive.read("collection.anki2"))
    with sqlite3.connect(db) as db:
        fields = db.execute("select flds from notes").fetchone()[0].split("\x1f")
        assert fields == fields_for(loaded[0])
        assert ">iii.</span>Phase III" in fields[1]
        assert ">)</div>" not in fields[1]


def line(text, x, y, **kwargs):
    block = dict(kind="text", text=text, layout_text=text, page=0, bbox=(x, y, x + max(3, len(text)*5), y+12),
                 text_x=x, font_size=12, indent=x-40, level=0, bullet=False,
                 text_runs=[dict(text=text, ratio=1, rise=0)])
    block.update(kwargs)
    return block


def test_quantities_clozes_and_meaningful_parentheses_are_preserved():
    blocks = [
        line("1 mol", 60, 10), line("2 mol", 60, 30),
        line("i = 1", 60, 50), line("ii = 2", 60, 70),
        line("1. {{c1::H₂O}}", 60, 90),
        line("2. Calcul (", 60, 110), line(")", 60, 130),
    ]
    back = render_blocks(blocks)
    assert "1 mol" in back and "2 mol" in back
    assert "i = 1" in back and "ii = 2" in back
    assert "{{c1::H₂O}}" in back and ">)</div>" in back
    # A legitimate item whose content begins with a quantity retains it.
    number = line("1 mol", 60, 10, bullet=True, bullet_text="1.")
    assert ">1.</span>1 mol" in render_blocks([number])


def test_edited_line_and_ambiguous_standalone_label_are_not_lost():
    blocks = [line("1 Premier", 60, 10), line("2 2 Deuxième", 60, 30),
              line("Commentaire modifié", 60, 50, layout_text="3 Troisième"),
              line("7", 60, 80), line("Un paragraphe indépendant", 80, 96)]
    back = render_blocks(blocks)
    assert "Commentaire modifié" in back
    assert ">7</div>" in back and "Un paragraphe indépendant" in back


def test_source_topology_aligns_recovered_siblings_but_respects_manual_indents():
    blocks = [
        line("1 Premier", 80, 10),
        line("2 2 Deuxième", 65, 30, indent=100),
        line("3 3 Troisième", 65, 50),
    ]
    back = render_blocks(blocks)
    assert "margin-left:124px" in back
    assert "Deuxième" in back


def test_detached_marker_does_not_remove_real_quantity_with_same_digit():
    blocks = [
        line("1.", 50, 10), line("1 mol", 75, 10),
        line("2.", 50, 30), line("2 mol", 75, 30),
    ]
    back = render_blocks(blocks)
    assert ">1.</span>1 mol" in back
    assert ">2.</span>2 mol" in back
