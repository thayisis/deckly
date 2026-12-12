"""Independent masks, portable provenance and separate native Anki notes."""
import hashlib
import pytest
from engine import parse_pdf
from exporter import build_apkg, export_plan
from manual_workflow import card_id
from occlusion import duplicate_occlusion
from project import save_project, load_project
from test_occlusion_state import reviewed
from test_regressions import pdf


def test_duplicate_is_independent_and_survives_project_and_native_export():
    data = pdf([(40, 40, "CARTE OCCLUSION")], image=True)
    original = reviewed(parse_pdf(data)[0])
    empty = duplicate_occlusion(original)
    copied = duplicate_occlusion(original, with_masks=True)
    assert empty["io"]["masks"] == []
    assert copied["io"]["masks"] == original["io"]["masks"]
    assert copied["io"]["verified"] is None
    assert copied["io"]["reviewed"] == []
    assert copied["io"]["canvas"] == original["io"]["canvas"]
    assert copied["media"] == original["media"]
    assert copied["title"] == original["title"]
    assert duplicate_occlusion(copied)["duplicate_of"] == original["id"]
    copied["io"]["masks"][0]["left"] = 0.6
    assert original["io"]["masks"][0]["left"] == 0.1
    digest = hashlib.sha256(data).hexdigest()
    cards = [original, empty, copied]
    assert len({card_id(digest, c) for c in cards}) == 3
    assert export_plan(cards)["included"] == [0, 2]
    restored = load_project(save_project(data, cards))["cards"]
    assert [c["id"] for c in restored] == [c["id"] for c in cards]
    assert [c["io"]["masks"] for c in restored] == [c["io"]["masks"] for c in cards]
    restored[1] = reviewed(restored[1], [
        dict(id="other", number=1, left=0.4, top=0.5, width=0.2, height=0.2)
    ])
    payload, plan = build_apkg(restored, set(), "Duplicate IO", digest)
    assert plan["notes"] == 3 and plan["cards"] == 3 and payload[:2] == b"PK"


def test_duplicate_rejects_unfinished_gesture_and_invalid_project_identity():
    data = pdf([(40, 40, "CARTE OCCLUSION")], image=True)
    original = parse_pdf(data)[0]
    original["io"]["draft"] = True
    with pytest.raises(ValueError):
        duplicate_occlusion(original)
    original["io"]["draft"] = False
    duplicate = duplicate_occlusion(original)
    with pytest.raises(ValueError):
        load_project(save_project(data, [original, duplicate, duplicate]))
