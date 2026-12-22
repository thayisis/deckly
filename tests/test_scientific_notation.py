"""Actual PDF baselines -> reversible JSON -> native Anki fields and project reload."""

import copy
import hashlib
import io
import json
import sqlite3
import zipfile

import pymupdf as fitz

from cloze_manager import apply_event, editable_fields, rebuild
from engine import parse_pdf, block_notation, render_blocks, title_notation
from exporter import build_apkg, fields_for, cloze_numbers
from manual_workflow import apply_corrections, make_request
from project import save_project, load_project
from scientific_text import recover_source_scripts, render_notation, html_to_notation


def fixture():
    with fitz.open() as doc:
        p = doc.new_page()
        p.insert_text((40, 35), "CARTE")
        p.insert_text((40, 70), "H", fontsize=12)
        p.insert_text((48.6, 73), "2", fontsize=8)
        p.insert_text((53.3, 70), "O", fontsize=12)
        p.insert_text((60, 110), "- 10", fontsize=12)
        p.insert_text((81, 105), "-9", fontsize=8)
        p.insert_text((90, 110), " mol", fontsize=12)
        p.insert_text((60, 145), "- v", fontsize=12)
        p.insert_text((74, 148), "max", fontsize=8)
        p.insert_text((90, 145), " = 5", fontsize=12)
        p.insert_text((40, 185), "CARTE CLOZE")
        p.insert_text((40, 215), "Indice")
        p.insert_text((60, 250), "- n", fontsize=12)
        p.insert_text((74, 253), "1", fontsize=8)
        p.insert_text((79, 250), " = 3", fontsize=12)
        return doc.tobytes()


def test_source_pdf_and_request_keep_all_scripts():
    data = fixture()
    cards = parse_pdf(data)
    front, back = fields_for(cards[0])
    assert '<sub' in front and '>2</sub>' in front and 'H' in front and 'O' in front
    assert '<sup' in back and '>-9</sup>' in back
    assert 'max</sub>' in back
    req, _ = make_request(cards, hashlib.sha256(data).hexdigest())
    assert req['cards'][0]['front'] == 'H_[2]O'
    assert req['cards'][0]['source_title'] == 'H_[2]O'
    lines = [b.get('text') for b in req['cards'][0]['lines']]
    assert any('10^[-9]' in s for s in lines)
    assert any('v_[max]' in s for s in lines)
    assert 'n_[1]' in req['cards'][1]['cloze_text']


def test_json_flattening_repaired_from_unique_exact_source_and_package(tmp_path):
    data = fixture()
    digest = hashlib.sha256(data).hexdigest()
    cards = parse_pdf(data)
    # Add a new Cloze only through the dedicated tool; simulate the normal user edit.
    fields = editable_fields(cards[1]); field = next(f for f in fields if 'n_[1]' in f['value'])
    start = field['value'].index('n_[1]')
    cards[1] = apply_event(cards[1], dict(token='t', field=field['key'], action='add', start=start, end=start+5, number=1), 't')
    original_cloze = fields_for(cards[1]); assert cloze_numbers(original_cloze[0]) == {1}
    req, states = make_request(cards, digest)
    response = dict(req, cards=[
        dict(id=req['cards'][0]['id'], front='Que signifie H2O et 10-9 ?', move_source_title=False),
        dict(id=req['cards'][1]['id'], front=req['cards'][1]['front'], move_source_title=False),
    ])
    corrected, _ = apply_corrections(cards, digest, req, states, json.dumps(response, ensure_ascii=False))
    assert 'H<sub>2</sub>O' in fields_for(corrected[0])[0]
    assert '10<sup>-9</sup>' in fields_for(corrected[0])[0]
    assert fields_for(corrected[1]) == original_cloze
    restored = load_project(save_project(data, corrected))['cards']
    assert [fields_for(c) for c in restored] == [fields_for(c) for c in corrected]
    result, report = build_apkg(restored, set(), 'Scientific regression', digest)
    assert report['cards'] == 2
    with zipfile.ZipFile(io.BytesIO(result)) as z:
        db = tmp_path / 'collection.anki2'; db.write_bytes(z.read('collection.anki2'))
    with sqlite3.connect(db) as db:
        flds = db.execute('select flds from notes where mid=1987343001').fetchone()[0]
        assert 'H<sub>2</sub>O' in flds and '10<sup>-9</sup>' in flds
        cloze = db.execute('select flds from notes where mid=1987343002').fetchone()[0]
        assert '{{c1::n<sub>1</sub>}}' in cloze


def test_cloze_edit_and_old_raw_cloze_preserve_pdf_glyphs():
    cards = parse_pdf(fixture())
    c = cards[1]; b = c['blocks'][0]
    # Old saved project wrote the Cloze syntax around a flat source string.
    legacy = copy.deepcopy(c); legacy['blocks'][0]['text'] = b['text'].replace('n1', '{{c2::n1}}')
    actual = fields_for(legacy)[0]
    assert '{{c2::n<sub' in actual and '>1</sub>}}' in actual
    assert cloze_numbers(actual) == {2}
    # New editor exposes and atomically selects a whole notation marker.
    field = next(f for f in editable_fields(c) if 'n_[1]' in f['value'])
    i = field['value'].index('1')
    edited = apply_event(c, dict(token='t',field=field['key'],action='add',start=i,end=i+1,number=3),'t')
    assert '{{c3::_[1]}}' in edited['blocks'][0]['text']
    assert '{{c3::<sub>1</sub>}}' in fields_for(edited)[0]
    assert cloze_numbers(fields_for(edited)[0]) == {3}
    # Other edits need not flatten a script in the same source block.
    b['text'] = b['text'].replace(' = 3', ' = 7')
    assert '>1</sub>' in render_blocks(c['blocks'])


def test_recovery_is_not_a_formula_guesser_and_unicode_is_unchanged():
    data = fixture(); card = parse_pdf(data)[0]
    v = 'H₂O · β⁻ · cm² · ν ≠ v · ᾱ → 10⁻⁹ · 123'
    assert html_to_notation(render_notation(v)) == v
    assert recover_source_scripts('H2O, 123, 10-8, max2', card['source_elements']) == 'H_[2]O, 123, 10-8, max2'
    blocks = card['source_elements'] + [dict(kind='text', text='H2O')]
    assert recover_source_scripts('H2O', blocks) == 'H2O'
    assert '&lt;script&gt;' in render_notation('<script>')


def test_older_corrected_zip_repairs_a_flattened_title_without_changing_source():
    data = fixture()
    cards = parse_pdf(data)
    cards[0].update(title='Que signifie H2O ?', title_html='Que signifie H2O ?', front='Que signifie H2O ?')
    restored = load_project(save_project(data, cards))['cards']
    assert fields_for(restored[0])[0] == 'Que signifie H<sub>2</sub>O ?'
    assert fields_for(restored[0])[1] == fields_for(cards[0])[1]


def test_native_unicode_glyph_is_not_shifted_twice():
    from scientific_text import render_pdf_runs
    assert render_pdf_runs([dict(text='²', ratio=.7, rise=.3)]) == '²'
    assert render_pdf_runs([dict(text='₁', ratio=.7, rise=-.3)]) == '₁'


def test_existing_cloze_cannot_be_renumbered_by_json():
    import pytest
    data = fixture(); digest = hashlib.sha256(data).hexdigest()
    cards = parse_pdf(data)
    c = cards[1]
    cards[1] = rebuild(c, {'title': '{{c1::Indice}}'})
    req, states = make_request(cards, digest)
    answer = dict(req, cards=[dict(id=x['id'],front=x['front'],move_source_title=False) for x in req['cards']])
    answer['cards'][1]['front'] = '{{c2::Indice}}'
    with pytest.raises(ValueError, match='Cloze'):
        apply_corrections(cards, digest, req, states, json.dumps(answer))


def test_split_definition_retains_scientific_suffix():
    with fitz.open() as doc:
        p = doc.new_page()
        p.insert_text((40, 35), 'CARTE')
        start = 'Concept : est une valeur de 10'
        p.insert_text((40, 70), start, fontsize=12)
        width = fitz.get_text_length(start, fontsize=12)
        p.insert_text((40 + width, 65), '-9', fontsize=8)
        p.insert_text((60, 110), '- Autre texte')
        data = doc.tobytes()
    cards = parse_pdf(data)
    assert cards[0]['definition_moved']
    assert '>-9</sup>' in fields_for(cards[0])[1]
    restored = load_project(save_project(data, cards))['cards']
    assert fields_for(restored[0]) == fields_for(cards[0])



def test_formula_atoms_survive_equations_unicode_and_vector_arrows():
    # A rewritten front often mentions only the named variable from an equation.
    # The combining vector arrow is part of the variable, not a token boundary.
    blocks = [
        dict(kind="text", text="E⃗tg=0", layout_text="E⃗tg=0", text_runs=[
            dict(text="E⃗", ratio=1, rise=0),
            dict(text="tg", ratio=.7, rise=-.3),
            dict(text="=0", ratio=1, rise=0),
        ]),
        dict(kind="text", text="H₂O + CO₂"),
        dict(kind="text", text="q1/r2", layout_text="q1/r2", text_runs=[
            dict(text="q", ratio=1, rise=0),
            dict(text="1", ratio=.7, rise=-.3),
            dict(text="/r", ratio=1, rise=0),
            dict(text="2", ratio=.7, rise=.3),
        ]),
    ]
    text = "Que signifie E⃗tg, H2O, CO2, q1 et r2 ?"
    assert recover_source_scripts(text, blocks) == "Que signifie E⃗_[tg], H₂O, CO₂, q_[1] et r^[2] ?"
    assert render_notation("E⃗_ [tg] · 10^ [−9]") == "E⃗<sub>tg</sub> · 10<sup>−9</sup>"
    # A conflicting plain occurrence prevents guessing.
    assert recover_source_scripts("H2O", blocks + [dict(kind="text", text="H2O")]) == "H2O"
    # Cloze group and hint must not be altered.
    assert recover_source_scripts("{{c2::q1::q1}}", blocks) == "{{c2::q_[1]::q1}}"


def test_rewritten_recto_uses_scripts_from_formula_in_verso(tmp_path):
    with fitz.open() as doc:
        p = doc.new_page()
        p.insert_text((40, 35), "CARTE")
        p.insert_text((40, 70), "Champ")
        p.insert_text((60, 110), "E", fontsize=12)
        p.insert_text((68, 113), "tg", fontsize=8)
        p.insert_text((75, 110), "=0", fontsize=12)
        data = doc.tobytes()
    digest = hashlib.sha256(data).hexdigest()
    cards = parse_pdf(data)
    req, states = make_request(cards, digest)
    response = dict(req, cards=[dict(id=req["cards"][0]["id"],
                                   front="Que signifie Etg ?", move_source_title=False)])
    corrected, _ = apply_corrections(cards, digest, req, states, json.dumps(response))
    assert "E<sub>tg</sub>" in fields_for(corrected[0])[0]
    restored = load_project(save_project(data, corrected))["cards"]
    raw, plan = build_apkg(restored, set(), "Regression recto", digest)
    assert plan["cards"] == 1
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        db = tmp_path / "collection.anki2"
        db.write_bytes(archive.read("collection.anki2"))
    with sqlite3.connect(db) as db:
        front = db.execute("select flds from notes").fetchone()[0].split("\x1f")[0]
        assert "E<sub>tg</sub>" in front


def test_unicode_negative_exponent_and_editor_keep_source_form():
    blocks = [dict(kind="text", text="10⁻⁹ et 10^[−8]")]
    assert recover_source_scripts("10-9, 10−8", blocks) == "10⁻⁹, 10^[−8]"
    cards = parse_pdf(fixture())
    edited = rebuild(cards[0], {"title": "H2O et 10-9"})
    assert fields_for(edited)[0] == "H<sub>2</sub>O et 10<sup>-9</sup>"
