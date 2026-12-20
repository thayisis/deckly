"""Lossless plain-text transport for PDF-positioned scientific indices and powers.

The PDF glyphs remain unchanged in source metadata. A lowered run is encoded as
_[...] and a raised run as ^[...] only in editable/plain JSON text. Brackets do
not conflict with Anki's {{c1::...}} delimiters. Ordinary Unicode characters are
never normalized or transliterated.
"""

import html
import re
import unicodedata

SCRIPT = re.compile(r"([_^])\[([^\[\]{}\n]+)\]")
CLOZE = re.compile(r"{{c[1-9]\d*::([^{}]+?)}}", re.S)
TOKEN = re.compile(r"(?:[_^]\[[^\[\]{}\n]+\]|[^\W_]|[+\-−.=/°%])+", re.UNICODE)


def script_kind(run):
    ratio, rise = run.get("ratio", 1), run.get("rise", 0)
    if ratio <= .95 and abs(rise) >= .12:
        return "sup" if rise > 0 else "sub"
    return None


def render_notation(value):
    """Only our explicit bracket notation can generate HTML; escape everything else."""
    result, start = [], 0
    for m in SCRIPT.finditer(value):
        tag = "sub" if m[1] == "_" else "sup"
        result.extend((html.escape(value[start:m.start()]), f"<{tag}>{html.escape(m[2])}</{tag}>"))
        start = m.end()
    result.append(html.escape(value[start:]))
    return "".join(result)


def html_to_notation(value):
    """Convert generated semantic script tags back to a reversible plain string."""
    value = re.sub(r"<(sub|sup)(?:\s[^>]*)?>([^<>]*)</\1>",
                   lambda m: ("_" if m[1] == "sub" else "^") + "[" + m[2] + "]", value, flags=re.I)
    # Separate physical text lines in JSON, including between Cloze front/back.
    value = re.sub(r"</(?:div|p)>|<br\s*/?>|<hr\s*/?>", "\n", value, flags=re.I)
    return html.unescape(re.sub(r"</?[A-Za-z][^>]*>", "", value))


def without_notation(value):
    return SCRIPT.sub(lambda m: m[2], value)


def slice_runs(runs, start, end):
    result, cursor = [], 0
    for run in runs:
        text = run["text"]
        a, b = max(0, start - cursor), min(len(text), end - cursor)
        if a < b:
            result.append(dict(run, text=text[a:b]))
        cursor += len(text)
    return result


def source_runs(block):
    runs = block.get("text_runs", [])
    if not runs or "".join(r["text"] for r in runs) != block.get("layout_text"):
        return []
    return runs


def _already_scripted(text):
    # Unicode scripts already carry their own raised/lowered shape. Never wrap
    # an already superscripted glyph again or normalize it to a baseline digit.
    return bool(text.strip()) and all(
        c.isspace() or "SUPERSCRIPT" in unicodedata.name(c, "")
        or "SUBSCRIPT" in unicodedata.name(c, "") for c in text
    )


def render_pdf_runs(runs):
    result = []
    for run in runs:
        value = html.escape(run["text"])
        ratio, rise = run["ratio"], run["rise"]
        tag = script_kind(run)
        if _already_scripted(run["text"]):
            result.append(value)
            continue
        if tag or abs(ratio - 1) > .01 or abs(rise) > .01:
            tag = tag or "span"
            value = (f'<{tag} style="font-size:{ratio * 100:.6g}%;vertical-align:{rise:.6g}em">'
                     f'{value}</{tag}>')
        result.append(value)
    return "".join(result)


def _cloze_chunks(value):
    """Return visible text and chunks, separating the syntax/hints from real glyphs."""
    chunks, cursor = [], 0
    for m in CLOZE.finditer(value):
        chunks.append((True, value[cursor:m.start()]))
        answer, sep, hint = m[1].partition("::")
        chunks.extend(((False, value[m.start():m.start(1)]), (True, answer),
                       (False, (sep + hint if sep else "") + "}}")))
        cursor = m.end()
    chunks.append((True, value[cursor:]))
    return chunks


def render_legacy_cloze(value, layout, runs):
    """Recover typography when a saved editor operation changed only Cloze markup."""
    if not runs or not any(script_kind(r) for r in runs):
        return None
    old, new = _cloze_chunks(layout), _cloze_chunks(value)
    if "".join(t for visible, t in old if visible) != "".join(t for visible,t in new if visible):
        return None
    visible_runs, offset = [], 0
    for visible, part in old:
        if visible:
            visible_runs.extend(slice_runs(runs, offset, offset + len(part)))
        offset += len(part)
    result, offset = [], 0
    for visible, part in new:
        if visible:
            result.append(render_pdf_runs(slice_runs(visible_runs, offset, offset + len(part))))
            offset += len(part)
        else:
            result.append(html.escape(part))
    return "".join(result)


def source_formula_map(blocks):
    """Only recover exact, uniquely formatted tokens evidenced by the same card."""
    possibilities = {}
    for block in blocks:
        if block.get("kind") != "text":
            continue
        runs = source_runs(block)
        text = html_to_notation(render_pdf_runs(runs)) if runs else block.get("text", "")
        for match in TOKEN.finditer(text):
            token = match[0].rstrip(".")
            raw = without_notation(token)
            if raw:
                possibilities.setdefault(raw, set()).add(token)
    return {raw: next(iter(forms)) for raw, forms in possibilities.items()
            if len(forms) == 1 and raw not in forms and SCRIPT.search(next(iter(forms)))
            and any(c.isalnum() for c in SCRIPT.sub("", next(iter(forms))))}


def recover_source_scripts(value, blocks):
    """Restore only exact flat formula tokens, never infer an exponent from numbers."""
    mapping = source_formula_map(blocks)
    if not mapping:
        return value
    # Do not rewrite mask delimiters or hints; preserve existing Cloze groups.
    chunks = _cloze_chunks(value)
    def replace(match):
        token = match[0]
        key = token.rstrip(".")
        return mapping.get(key, key) + token[len(key):]
    return "".join(TOKEN.sub(replace, part) if visible else part for visible, part in chunks)
