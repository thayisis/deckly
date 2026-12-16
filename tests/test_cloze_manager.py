import copy
import hashlib

import pytest

from cloze_manager import apply_event, duplicate_cloze, pack, unpack
from engine import render_blocks
from exporter import cloze_numbers, fields_for
from manual_workflow import card_id, make_request
from project import load_project, save_project


def example():
    blocks = [dict(kind="text", text="La {{c1::vitesse::indice}} dépend de ν et λ.",
                   indent=0, bullet=False, level=0, source_id="line")]
    return dict(id=0, type="CARTE CLOZE", title="Ondes", title_html="Ondes",
                context=["Physique"], front="Physique — Ondes",
                blocks=blocks, back=render_blocks(blocks), media=[], warnings=[],
                levels=[0], source_elements=copy.deepcopy(blocks),
                regions=[], page=0, bbox=[0, 0, 1, 1])


def test_round_trip_unicode_hints_and_groups():
    raw = "🧪 ν = {{c1::λ::indice}} + {{c1::α²}} puis {{c3::β}}"
    plain, spans = unpack(raw)
    assert plain == "🧪 ν = λ + α² puis β"
    assert pack(plain, spans) == raw
    assert [s["number"] for s in spans] == [1, 1, 3]


def test_visual_edit_is_non_destructive_and_rejects_overlap():
    card = example()
    plain, spans = unpack(card["blocks"][0]["text"])
    start = plain.index("ν")
    event = dict(token="current", field="0", action="add", start=start,
                 end=start+1, number=2)
    assert apply_event(card, event, "old") is card
    updated = apply_event(card, event, "current")
    assert unpack(updated["blocks"][0]["text"])[0] == plain
    assert cloze_numbers(fields_for(updated)[0]) == {1, 2}
    assert "{{c1::vitesse::indice}}" in updated["blocks"][0]["text"]
    with pytest.raises(ValueError):
        apply_event(card, dict(event, start=spans[0]["start"], end=spans[0]["end"]), "current")
    removed = apply_event(updated, dict(token="current", field="0", action="remove", index=1), "current")
    assert removed["blocks"][0]["text"] == card["blocks"][0]["text"]
    renumbered = apply_event(card, dict(token="current", field="0", action="renumber", index=0, number=3), "current")
    assert "{{c3::vitesse::indice}}" in renumbered["blocks"][0]["text"]


def test_duplicate_and_project_roundtrip(monkeypatch):
    card = example()
    empty = duplicate_cloze(card, False)
    filled = duplicate_cloze(card, True)
    assert empty["type"] == filled["type"] == "CARTE CLOZE"
    assert empty["duplicate_of"] == filled["duplicate_of"] == 0
    assert len({card["id"], empty["id"], filled["id"]}) == 3
    assert not cloze_numbers(fields_for(empty)[0])
    assert cloze_numbers(fields_for(filled)[0]) == {1}
    monkeypatch.setattr("project.parse_pdf", lambda data: [copy.deepcopy(card)])
    data = b"fixture PDF"
    digest = hashlib.sha256(data).hexdigest()
    cards = [card, empty, filled]
    request, states = make_request(cards, digest)
    payload = save_project(data, cards, exchange=dict(request=request, states=states))
    restored = load_project(payload)["cards"]
    assert [card_id(digest, c) for c in restored] == [card_id(digest, c) for c in cards]
    assert [c["blocks"][0]["text"] for c in restored] == [c["blocks"][0]["text"] for c in cards]
