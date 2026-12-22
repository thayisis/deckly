"""Non-destructive editing of native, non-nested Anki clozes."""
import copy
import html
import re
import uuid
from pathlib import Path

from engine import render_blocks, block_notation, title_notation, render_context
from scientific_text import render_notation, recover_source_scripts, SCRIPT

PATTERN = re.compile(r"{{c([1-9]\d*)::([^{}]+?)}}", re.S)


def unpack(value):
    """Return original visible text and exact deletion spans (Unicode offsets)."""
    chunks, spans, offset, cursor = [], [], 0, 0
    for m in PATTERN.finditer(value):
        prefix = value[cursor:m.start()]
        if "{{" in prefix or "}}" in prefix:
            raise ValueError("Syntaxe Cloze invalide : corriger d’abord le balisage existant.")
        chunks.append(prefix)
        offset += len(prefix)
        answer, sep, hint = m[2].partition("::")
        if not answer.strip():
            raise ValueError("Une cloze ne peut pas être vide.")
        spans.append(dict(start=offset, end=offset+len(answer),
                          number=int(m[1]), hint=hint if sep else None))
        chunks.append(answer)
        offset += len(answer)
        cursor = m.end()
    tail = value[cursor:]
    if "{{" in tail or "}}" in tail:
        raise ValueError("Syntaxe Cloze invalide : corriger d’abord le balisage existant.")
    return "".join(chunks) + tail, spans


def pack(plain, spans):
    """Rebuild only markup; reject overlap, invalid offsets or ambiguous answers."""
    result, cursor = [], 0
    for s in sorted(spans, key=lambda x: x["start"]):
        start, end, number, hint = (s[k] for k in ("start", "end", "number", "hint"))
        if (type(start) is not int or type(end) is not int or type(number) is not int
                or not cursor <= start < end <= len(plain) or number < 1):
            raise ValueError("Sélection ou numéro de cloze invalide.")
        answer = plain[start:end]
        if not answer.strip() or any(x in answer for x in ("{", "}", "::")):
            raise ValueError("Sélection vide ou syntaxe incompatible avec Anki.")
        if hint is not None and (not isinstance(hint, str) or "{" in hint or "}" in hint):
            raise ValueError("Indice invalide.")
        result.extend((plain[cursor:start], "{{c" + str(number) + "::" + answer
                       + ("::" + hint if hint is not None else "") + "}}"))
        cursor = end
    result.append(plain[cursor:])
    return "".join(result)


def editable_fields(card):
    fields = [dict(key="title", label="Titre", value=title_notation(card))]
    fields.extend(dict(key=str(i), label=f"Ligne {i+1}", value=block_notation(b))
                  for i, b in enumerate(card["blocks"]) if b["kind"] == "text")
    return fields


def rebuild(card, changes):
    updated = copy.deepcopy(card)
    for field in editable_fields(card):
        key = field["key"]
        if key not in changes:
            continue
        value = changes[key]
        if value == field["value"]:
            continue
        if key == "title":
            updated["title"] = recover_source_scripts(value, card.get("source_elements", []))
            updated["title_html"] = render_notation(updated["title"])
            if PATTERN.search(value):
                updated["cloze_body_only"] = False
        else:
            updated["blocks"][int(key)]["text"] = value
    updated["front"] = render_context(updated) + updated["title_html"]
    updated["back"] = render_blocks(updated["blocks"])
    if updated != card:
        updated.pop("proposed_deletion", None)
        updated["warnings"] = [w for w in updated["warnings"]
                               if not w.startswith(("Cible Cloze proposée", "Cloze : ajouter"))]
    return updated


def apply_event(card, event, token):
    if not isinstance(event, dict) or event.get("token") != token:
        return card
    field = next((f for f in editable_fields(card) if f["key"] == event.get("field")), None)
    if field is None:
        raise ValueError("Champ inconnu.")
    plain, spans = unpack(field["value"])
    action = event.get("action")
    if action == "add":
        start, end = event.get("start"), event.get("end")
        # Do not let a selection cut a scientific notation marker in half.
        if type(start) is int and type(end) is int and start < end:
            for m in SCRIPT.finditer(plain):
                if start < m.end() and end > m.start():
                    start, end = min(start, m.start()), max(end, m.end())
        spans.append(dict(start=start, end=end, number=event.get("number"), hint=None))
    elif action in ("remove", "renumber"):
        i = event.get("index")
        if type(i) is not int or not 0 <= i < len(spans):
            raise ValueError("Cloze inconnue.")
        if action == "remove":
            spans.pop(i)
        else:
            spans[i]["number"] = event.get("number")
    else:
        raise ValueError("Action inconnue.")
    return rebuild(card, {field["key"]: pack(plain, spans)})


def duplicate_cloze(card, with_masks):
    if card["type"] != "CARTE CLOZE":
        raise ValueError("Seule une carte Cloze peut être dupliquée ici.")
    changes = {} if with_masks else {f["key"]: unpack(f["value"])[0] for f in editable_fields(card)}
    result = rebuild(card, changes)
    result["duplicate_of"] = card.get("duplicate_of", card["id"])
    result["id"] = "copy-" + uuid.uuid4().hex
    return result


def editor(card, token, key, ack=None):
    import streamlit.components.v1 as components
    component = components.declare_component(
        "deckly_cloze_editor", path=str(Path(__file__).with_name("cloze_editor")))
    fields = []
    for field in editable_fields(card):
        try:
            plain, spans = unpack(field["value"])
            fields.append(dict(key=field["key"], label=field["label"], plain=plain, spans=spans))
        except ValueError as exc:
            fields.append(dict(key=field["key"], label=field["label"], error=str(exc)))
    return component(fields=fields, token=token, ack=ack, default=None, key=key)

