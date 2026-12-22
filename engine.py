"""Coordinate-first PDF conversion. Ambiguity is retained and reported, never dropped.

Stages: extract_elements -> detect_boundaries -> reconstruct_lines -> heading_context
-> assign_indentation -> associate_images -> render_blocks. Physical lines remain
separate unless a continuation has geometric evidence; no course text is invented.
"""

import base64
import copy
import hashlib
import html
import math
import re

import pymupdf as fitz

from reviewed_notes import recipe_for
from scientific_text import (html_to_notation, render_notation, render_pdf_runs,
                             render_legacy_cloze, source_runs, slice_runs,
                             recover_source_scripts, SCRIPT)

MARKER = re.compile(r"^CARTE(?:\s+(CLOZE|OCCLUSION))?$", re.I)
BULLETS = set("•●○◦▪▫□■◆◇◊–−-·§")
BULLET_PREFIX = re.compile(r"^(?:[•●○◦▪▫□■◆◇◊–−\-·§]|\d+[.)])(?:\s+|$)")


def _order(item):
    return item["page"], round(item["bbox"][1], 1), item["bbox"][0]


def _page_blocks(page):
    """Read glyphs and image geometry without materializing unused source PNGs.

    rawdict with images can decode the entire page's pictures at once, even
    though we subsequently render the visible crops. Preserve original block
    IDs and fall back to the full extraction if text grouping differs.
    """
    flags = fitz.TEXTFLAGS_RAWDICT
    tp = page.get_textpage(flags=flags)
    images = tp.extractIMGINFO()
    if not images:
        return tp.extractRAWDICT()["blocks"]
    layout = tp.extractBLOCKS()
    del tp
    text = page.get_text("rawdict", flags=flags & ~fitz.TEXT_PRESERVE_IMAGES)["blocks"]
    positions = [item for item in layout if item[6] == 0]
    # The images can influence text grouping. In that case retain the exact
    # original extraction rather than risk altered text or source identifiers.
    if len(positions) != len(text) or any(
        tuple(item[:4]) != tuple(block["bbox"])
        for item, block in zip(positions, text)
    ):
        return page.get_text("rawdict")["blocks"]
    indexed = [(item[5], block) for item, block in zip(positions, text)]
    indexed += [(image["number"], dict(image, type=1)) for image in images]
    indexed.sort(key=lambda pair: pair[0])
    if [number for number, _ in indexed] != list(range(len(indexed))):
        return page.get_text("rawdict")["blocks"]
    return [block for _, block in indexed]


def extract_elements(doc):
    """Extract physical lines, original glyph positions and displayed image regions."""
    elements = []
    for page in doc:
        page_images = 0
        for bi, block in enumerate(_page_blocks(page)):
            if block["type"] == 1:
                rect = fitz.Rect(block["bbox"]) & page.rect
                if rect.is_empty:
                    continue
                scale = max(
                    2, block["width"] / rect.width, block["height"] / rect.height
                )
                warnings = []
                if rect.width * rect.height * scale * scale > 16_000_000:
                    scale = math.sqrt(16_000_000 / (rect.width * rect.height))
                    warnings.append(
                        "Image limitée à 16 mégapixels ; comparer avec le PDF source."
                    )
                # Render at native resolution to preserve masks, rotation and overlays.
                image = page.get_pixmap(
                    matrix=fitz.Matrix(scale, scale), clip=rect, alpha=False
                ).tobytes("png")
                page_images += 1
                # A long one-page PDF can otherwise retain decoded pixmaps for
                # dozens of images in MuPDF's global cache. Release only cached
                # resources; the exported image bytes remain unchanged.
                if page_images % 4 == 0:
                    fitz.TOOLS.store_shrink(100)
                name = hashlib.sha256(image).hexdigest() + ".png"
                elements.append(
                    dict(
                        kind="image",
                        page=page.number,
                        bbox=tuple(rect),
                        media_name=name,
                        image=image,
                        warnings=warnings,
                        source_id=f"{page.number}:{bi}:image",
                    )
                )
            elif block["type"] == 0:
                for li, line in enumerate(block["lines"]):
                    chars = [c for s in line["spans"] for c in s["chars"]]
                    text = "".join(c["c"] for c in chars).strip()
                    if not text:
                        continue
                    rect = tuple(line["bbox"])
                    prefix = BULLET_PREFIX.match(text)
                    spans = line["spans"]
                    # Wingdings sometimes maps a bullet to ®. Treat it as a bullet
                    # only in its actual symbol font; preserve a literal ® otherwise.
                    symbol = len(text) == 1 and any(
                        "wingding" in s["font"].lower() for s in spans
                    )
                    bullet = bool(prefix) or symbol
                    content = (
                        text[prefix.end() :] if prefix else ("" if symbol else text)
                    )
                    stripped = len("".join(c["c"] for c in chars)) - len(
                        "".join(c["c"] for c in chars).lstrip()
                    )
                    offset = stripped + (
                        prefix.end() if prefix else (1 if symbol else 0)
                    )
                    x = chars[offset]["bbox"][0] if offset < len(chars) else rect[0]
                    # Preserve small/lowered/raised scientific glyphs without
                    # rewriting their characters (e.g. O + a smaller digit 2).
                    largest = max(spans, key=lambda s: s["size"])
                    baseline = largest["origin"][1]
                    runs = []
                    cursor = 0
                    text_end = len("".join(c["c"] for c in chars).rstrip())
                    for span in spans:
                        start = max(0, offset - cursor)
                        stop = min(len(span["chars"]), text_end - cursor)
                        if stop > start:
                            runs.append(
                                dict(
                                    text="".join(
                                        c["c"] for c in span["chars"][start:stop]
                                    ),
                                    ratio=span["size"] / largest["size"],
                                    rise=(baseline - span["origin"][1]) / span["size"],
                                )
                            )
                        cursor += len(span["chars"])
                    elements.append(
                        dict(
                            kind="text",
                            page=page.number,
                            bbox=rect,
                            text=content,
                            layout_text=content,
                            text_runs=runs,
                            original_text=text,
                            bullet=bullet,
                            bullet_text=text[: prefix.end()].strip()
                            if prefix
                            else (text if symbol else ""),
                            text_x=x,
                            font_size=max(s["size"] for s in spans),
                            uniform_font=len({s["font"] for s in spans if s["chars"]})
                            == 1,
                            bold=all(
                                bool(s["flags"] & 16) for s in spans if s["chars"]
                            ),
                            direction=tuple(line["dir"]),
                            source_id=f"{page.number}:{bi}:{li}",
                        )
                    )
        # Vector-only diagrams are not text/image blocks. Preserve their source
        # in a reviewable region instead of pretending extraction covered them.
        drawings = [
            d
            for d in page.get_drawings()
            if not (
                len(d["items"]) == 1
                and d["items"][0][0] == "re"
                and (fitz.Rect(d["rect"]) & page.rect).get_area()
                > page.rect.get_area() * 0.9
            )
        ]
        for cluster in page.cluster_drawings(drawings=drawings):
            rect = fitz.Rect(cluster) & page.rect
            if rect.is_empty or rect.width < 8 or rect.height < 8:
                continue
            if any(
                e["kind"] == "image"
                and e["page"] == page.number
                and fitz.Rect(e["bbox"]).contains(rect)
                for e in elements
            ):
                continue
            scale = min(2, math.sqrt(16_000_000 / max(rect.get_area(), 1)))
            image = page.get_pixmap(
                matrix=fitz.Matrix(scale, scale), clip=rect, alpha=False
            ).tobytes("png")
            elements.append(
                dict(
                    kind="image",
                    page=page.number,
                    bbox=tuple(rect),
                    image=image,
                    media_name=hashlib.sha256(image).hexdigest() + ".png",
                    warnings=[
                        "Schéma vectoriel conservé comme image ; vérifier les superpositions."
                    ],
                    source_id=f"{page.number}:vector:{len(elements)}",
                )
            )
    return sorted(elements, key=_order)


def detect_boundaries(elements):
    """Global boundaries: a card may span pages. Return every marker, even empty."""
    markers = [
        (i, e)
        for i, e in enumerate(elements)
        if e["kind"] == "text" and MARKER.fullmatch(e["original_text"])
    ]
    return [
        (
            marker,
            elements[i + 1 : markers[n + 1][0]]
            if n + 1 < len(markers)
            else elements[i + 1 :],
        )
        for n, (i, marker) in enumerate(markers)
    ]


def reconstruct_lines(elements):
    """Attach separately encoded bullet glyphs to the closest baseline, retaining provenance."""
    items = copy.deepcopy(elements)
    consumed = set()
    for i, item in enumerate(items):
        if item["kind"] != "text" or item["text"] or not item["bullet"]:
            continue
        matches = [
            (
                abs(other["bbox"][1] - item["bbox"][1]),
                other["bbox"][0] - item["bbox"][2],
                j,
            )
            for j, other in enumerate(items)
            if j != i
            and other["kind"] == "text"
            and other["text"]
            and other["page"] == item["page"]
            and abs(other["bbox"][1] - item["bbox"][1])
            <= max(4, item["font_size"] * 0.28)
            and 0 <= other["bbox"][0] - item["bbox"][2] <= 70
        ]
        if len(matches) > 1:
            item["warnings"] = [
                "Puce ambiguë conservée séparément : vérifier son association."
            ]
            continue
        if matches:
            j = min(matches)[2]
            if not items[j]["bullet"]:
                items[j]["bullet"] = True
                items[j]["bullet_text"] = item["bullet_text"]
                items[j]["bullet_source"] = item["source_id"]
                consumed.add(i)
    return [e for i, e in enumerate(items) if i not in consumed]


def _is_continuation(previous, current):
    return (
        previous["kind"] == current["kind"] == "text"
        and current["text"]
        and not current["bullet"]
        and previous["page"] == current["page"]
        and abs(current["text_x"] - previous["text_x"]) <= 4
        and -0.15 * current["font_size"]
        <= current["bbox"][1] - previous["bbox"][3]
        <= 0.4 * current["font_size"]
        and abs(previous["font_size"] - current["font_size"]) < 1
    )


def heading_context(items, stack):
    """Use typographic/indent evidence, never arbitrary preceding body lines.

    A stack follows typography and the measured bullet outline. Wrapped prose
    is never reused as a section label without explicit heading typography.
    Equal-indent, equal-style
    headings are siblings; a deeper heading may inherit a shallower parent.
    Ambiguous first paragraphs are retained whole, without invented parents.
    """
    if not items or items[0]["kind"] != "text" or not items[0]["text"]:
        return [], [], ["Titre absent ou ambigu : saisir un titre avant validation."]
    first = items[0]
    title_lines = [first]
    for item in items[1:]:
        if _is_continuation(title_lines[-1], item) and not (
            title_lines[-1]["bold"] and not item["bold"]
        ):
            title_lines.append(item)
        else:
            break
    styled = first["bold"] or any(
        e["kind"] == "text" and first["font_size"] > e["font_size"] * 1.15
        for e in items[len(title_lines) :]
    )
    # A plain heading can also be established by a uniform text style and
    # multiple indented bullet children. Mixed-style prose is not promoted.
    geometric = (
        not first["bullet"]
        and first.get("uniform_font", False)
        and sum(
            e["kind"] == "text"
            and e.get("bullet")
            and bool(e.get("text"))
            and e["text_x"] > first["text_x"] + 6
            for e in items[len(title_lines) :]
        )
        >= 2
    )
    warnings = []
    if styled or geometric or (stack and first["bullet"]):
        while stack and not (
            stack[-1]["x"] < first["text_x"] - 6
            or stack[-1]["size"] > first["font_size"] * 1.15
        ):
            stack.pop()
        context = [s["title"] for s in stack if s.get("context_allowed", True)]
        stack.append(
            dict(
                title="\n".join(e["text"] for e in title_lines),
                context_allowed=styled or len(title_lines) == 1,
                x=first["text_x"],
                size=first["font_size"],
            )
        )
    else:
        # Only strictly shallower, explicitly styled ancestors can be used.
        context = [
            s["title"]
            for s in stack
            if s["x"] < first["text_x"] - 6 and s.get("context_allowed", True)
        ]
        warnings.append(
            "Premier paragraphe proposé comme titre ; contexte à confirmer."
        )
    if not styled and len(title_lines) > 1:
        warnings.append(
            "Titre issu d’un paragraphe sur plusieurs lignes : confirmer le concept et les parents."
        )
    return title_lines, context, warnings


def assign_indentation(items):
    text = [e for e in items if e["kind"] == "text" and e["text"]]
    positions = []
    for x in sorted(e["text_x"] for e in text):
        if not positions or x - positions[-1] > 4:
            positions.append(x)
    anchors = [
        e.get("text_x", e["bbox"][0])
        for e in items
        if e["kind"] == "image" or e.get("text")
    ]
    origin = min(anchors) if anchors else min((e["bbox"][0] for e in items), default=0)
    previous = None
    for item in items:
        x = item.get("text_x", item["bbox"][0])
        item["indent"] = round(max(0, x - origin), 2)
        item["level"] = (
            min(range(len(positions)), key=lambda n: abs(positions[n] - x))
            if positions
            else 0
        )
        item["continuation"] = bool(previous and _is_continuation(previous, item))
        previous = item
    return positions


def associate_images(items):
    """An orphan bullet beside an image stays visible and adopts its image's row."""
    warnings = []
    for item in items:
        if item["kind"] != "text" or item["text"]:
            continue
        images = [
            e
            for e in items
            if e["kind"] == "image"
            and e["page"] == item["page"]
            and e["bbox"][0] >= item["bbox"][2]
            and e["bbox"][1] - 8 <= item["bbox"][1] <= e["bbox"][3] + 8
        ]
        if images:
            item["image_association"] = images[0]["media_name"]
            item["image_source_id"] = images[0]["source_id"]
        else:
            warnings.append("Puce isolée conservée : association à vérifier.")
    return warnings


def render_text(block):
    """Retain semantic scripts through extraction, editing and Cloze annotation."""
    value = block.get("text", "")
    runs = source_runs(block)
    if runs and value == block.get("layout_text"):
        return render_pdf_runs(runs)
    if runs and not SCRIPT.search(value):
        legacy = render_legacy_cloze(value, block["layout_text"], runs)
        if legacy is not None:
            return legacy
        value = recover_source_scripts(value, [block])
    return render_notation(value)


def block_notation(block):
    return html_to_notation(render_text(block))


def title_notation(card):
    return html_to_notation(card.get("title_html", render_notation(card.get("title", ""))))


def source_title_runs(card):
    ids = set(card.get("title_source_ids", []))
    lines = [e for e in card.get("source_elements", []) if e.get("source_id") in ids and e.get("text")]
    result = []
    for line in lines:
        if result:
            result.append(dict(text="\n", ratio=1, rise=0))
        result.extend(source_runs(line) or [dict(text=line["text"], ratio=1, rise=0)])
    return result


def original_title_notation(card):
    original = card.get("original_title", card.get("title", ""))
    runs = source_title_runs(card)
    return html_to_notation(render_pdf_runs(runs)) if "".join(r["text"] for r in runs) == original else original


def context_notation(card, key="context"):
    return [card.get("script_context", {}).get(label, label) for label in card.get(key, [])]


def render_context(card):
    return render_notation(" — ".join(context_notation(card))) + " — " if card.get("context") else ""


def _display_bullet(value, *, legacy_layout=False):
    # Wingdings' Unicode mappings (§, ®, }) do not represent the printed
    # bullet. Keep numbering; normalize other glyphs for ordinary HTML fonts.
    return value if (re.fullmatch(r"\d+[.)]", value) or (not legacy_layout and re.fullmatch(r"[ivxIVX]+[.)]", value))) else "•"


def _numbered_list_display(blocks):
    """Repair only corroborated duplicate list glyphs, in the display copy.

    Some PDFs encode a numbered label twice, and split its trailing dot into
    the wrapped line. Require a consecutive sequence and matching geometry;
    never clean arbitrary dots or numbers from scientific content.
    """
    items = copy.deepcopy(blocks)
    skip = set()

    def unchanged(b):
        return (
            b.get("kind") == "text"
            and b.get("bbox") is not None
            and b.get("page") is not None
            and b.get("text") == b.get("layout_text")
        )

    def same_column(a, b):
        return (
            a.get("page") == b.get("page")
            and abs(a["bbox"][0] - b["bbox"][0]) <= 8
        )

    def nearby(a, b):
        return (
            a.get("page") == b.get("page")
            and 0 <= b["bbox"][1] - a["bbox"][1]
            <= 2.5 * max(a.get("font_size", 12), b.get("font_size", 12))
        )

    def same_row(a, b):
        return (
            a.get("page") == b.get("page")
            and abs(a["bbox"][1] - b["bbox"][1])
            <= max(4, a.get("font_size", 12) * .28)
            and 0 <= b["bbox"][0] - a["bbox"][2] <= 70
        )

    def number(b):
        if not unchanged(b):
            return None
        if b.get("bullet"):
            m = re.fullmatch(r"([1-9]\d*)[.)]?", b.get("bullet_text", ""))
            return (int(m[1]), 0) if m and b["text"] else None
        m = re.match(r"([1-9]\d*)[.)]?\s+(?=[^\W\d_])", b["text"])
        return (int(m[1]), m.end()) if m else None

    def trim(b, offset):
        # Slice the original runs too, so remaining indices, superscripts and
        # other styled glyphs keep their exact formatting.
        if not offset:
            return
        b["text"] = b["text"][offset:]
        b["layout_text"] = b["text"]
        runs = b.get("text_runs", [])
        if runs:
            rest = []
            remaining = offset
            for run in runs:
                if remaining >= len(run["text"]):
                    remaining -= len(run["text"])
                    continue
                rest.append(dict(run, text=run["text"][remaining:]))
                remaining = 0
            b["text_runs"] = rest

    for i in range(2, len(items)):
        if i in skip:
            continue
        a, b = items[i-2:i]
        first, second = number(a), number(b)
        if not first or not second or second[0] != first[0] + 1:
            continue
        if not same_column(a, b) or not nearby(a, b):
            continue
        expected = second[0] + 1
        n = str(expected)
        current = items[i]
        if not unchanged(current) or not nearby(b, current):
            continue
        target = current
        j = i
        offset = None
        # Two copies in one physical line, e.g. "3 .3 Si ...".
        doubled = re.match(
            rf"{n}(?:[.)]\s*|\s+[.]?\s*){n}[.)]?\s+(?=[^\W\d_])",
            current["text"],
        )
        if doubled and same_column(b, current):
            offset = doubled.end()
        # A detached left-hand number and a second copy in the text line.
        elif (
            re.fullmatch(rf"{n}[.)]?", current["text"] or current.get("bullet_text", ""))
            and i + 1 < len(items)
        ):
            candidate = items[i+1]
            if unchanged(candidate) and same_row(current, candidate) and same_column(b, candidate):
                inner = re.match(rf"\.?\s*{n}[.)]?\s+(?=[^\W\d_])", candidate["text"])
                if inner:
                    j, target, offset = i+1, candidate, inner.end()
                    skip.add(i)
        # An already extracted numbered bullet duplicated inside its own text.
        if offset is None and current.get("bullet"):
            label = current.get("bullet_text", "")
            inner = re.match(rf"\.?\s*{n}[.)]?\s+(?=[^\W\d_])", current["text"])
            if re.fullmatch(rf"{n}[.)]?", label) and inner and same_column(b, current):
                offset = inner.end()
        if offset is None:
            continue
        # Only the display copy is altered. Keep source data and user edits.
        for item, (num, cut) in ((a, first), (b, second), (target, (expected, offset))):
            trim(item, cut)
            item["bullet"] = True
            item["bullet_text"] = f"{num}."
            item["continuation"] = False
        # A stray dot on the immediately following wrapped line is safe to
        # suppress only in this confirmed duplicate-label case.
        k = j + 1
        if k >= len(items) or re.search(r"[.!?;:]$", target["text"].rstrip()):
            continue
        tail = items[k]
        detached = None
        if unchanged(tail) and tail["text"] == "." and k + 1 < len(items):
            next_tail = items[k+1]
            if unchanged(next_tail) and same_row(tail, next_tail):
                detached, k, tail = k, k+1, next_tail
        if not unchanged(tail) or not nearby(target, tail) or tail.get("bullet"):
            continue
        if not same_column(target, tail):
            continue
        dot = re.match(r"(?:\.\s*){1,2}(?=[^\W\d_])", tail["text"])
        cut = dot.end() if dot else 0
        if not (dot or detached is not None) or not tail["text"][cut:cut+1].islower():
            continue
        trim(tail, cut)
        tail["continuation"] = True
        if detached is not None:
            skip.add(detached)

    return [b for i, b in enumerate(items) if i not in skip]


# PDF list numbering is sometimes drawn as independent glyphs, sometimes also
# encoded in the text run. Recover the logical list *only in the display copy*.
_LIST_NUMBER = re.compile(r"^\s*([1-9]\d{0,2}|[ivxIVX]{1,6})(?:([.)])(?=\s|$)|(?=\s|$))\s*")
_ROMAN_ORDINALS = {
    "i": 1, "ii": 2, "iii": 3, "iv": 4, "v": 5, "vi": 6,
    "vii": 7, "viii": 8, "ix": 9, "x": 10, "xi": 11, "xii": 12,
    "xiii": 13, "xiv": 14, "xv": 15, "xvi": 16, "xvii": 17,
    "xviii": 18, "xix": 19, "xx": 20,
}


def _repair_list_fragments(items):
    """Join separated labels and normalize corroborated list numbering.

    This runs after the older specific duplicate repair. It keeps every
    original block, its coordinates, media, masks and edits in the project.
    Only source-identifiable numbered fragments with geometric/sequence
    evidence are folded into their display row.
    """
    def unchanged(b):
        return (b.get("kind") == "text" and b.get("bbox") is not None
                and b.get("page") is not None
                and b.get("text") == b.get("layout_text"))

    def ordinal(label):
        if label.isdecimal():
            return ("number", int(label))
        n = _ROMAN_ORDINALS.get(label.lower())
        return ("roman", n) if n is not None else None

    def prefix(text):
        m = _LIST_NUMBER.match(text)
        if not m or not ordinal(m[1]):
            return None
        return ordinal(m[1]), m[1], bool(m[2]), m.end()

    def quantity_remainder(rest):
        return bool(re.match(
            r"(?:[=+×÷*/−<>≤≥±%]|(?:mol|mmol|µmol|μmol|nmol|kg|mg|g|mL|L|cm|mm|nm|m|s|ms|Hz|N|Pa|J|W|V|A|K|M|°C)\b)",
            rest
        ))

    def marker(b):
        if not unchanged(b) or b.get("image_source_id"):
            return None
        value = b["text"]
        external = prefix(b.get("bullet_text", "")) if b.get("bullet") else None
        if external and external[3] != len(b["bullet_text"]):
            external = None
        parsed = prefix(value)
        if external:
            key, label, explicit, _ = external
            return dict(key=key, label=label, explicit=True, cut=0,
                        detached=not value.strip(" \t.)"), external=True)
        if parsed:
            key, label, explicit, cut = parsed
            rest = value[cut:]
            # Bare quantities and equations are content, not numbering,
            # even if consecutive values happen to lie on adjacent lines.
            if not explicit and quantity_remainder(rest):
                return None
            # A bare Roman word in ordinary prose is not a list without a
            # following sibling sequence (e.g. the English pronoun I).
            return dict(key=key, label=label, explicit=explicit, cut=cut,
                        detached=not value[cut:].strip(" \t.)"), external=False)
        return None

    def x(b):
        return b.get("text_x", b["bbox"][0])

    def font(b):
        return max(1, b.get("font_size", 12))

    def close(a, b, same_line=False):
        if a["page"] != b["page"]:
            return False
        delta = b["bbox"][1] - a["bbox"][1]
        scale = max(font(a), font(b))
        return -scale * .45 <= delta <= scale * (.45 if same_line else 1.8)

    def trim(block, cut):
        if not cut:
            return
        runs = source_runs(block)
        value = block["text"]
        block["text"] = block["layout_text"] = value[cut:]
        if runs:
            block["text_runs"] = slice_runs(runs, cut, len(value))

    def repeated_prefix(value, mark, offset=0):
        """Detect a second copy, not a larger number or decimal quantity."""
        rest = value[offset:]
        # A leading punctuation fragment before the repeated digit is common.
        m = re.match(r"[.)]?\s*" + re.escape(mark["label"]) +
                     r"(?:[.)](?=\s)|(?=\s))\s+(?=[^\W\d_])", rest, re.I)
        # A detached list label next to '1 mol' does not make the 1
        # part of the list label; it is the actual quantity.
        return offset + m.end() if m and not quantity_remainder(rest[m.end():]) else None

    # A separated close parenthesis may actually close a preceding sentence
    # or formula. In that case do not fold it into a list label.
    open_before = {}
    open_parens = 0
    for i, block in enumerate(items):
        open_before[i] = open_parens
        if block.get("kind") != "text":
            continue
        value = block.get("text", "")
        desc = marker(block)
        if desc and not desc["external"]:
            value = value[desc["cut"]:]
        for char in value:
            if char == "(":
                open_parens += 1
            elif char == ")":
                open_parens = max(0, open_parens - 1)

    rows = []
    paired = set()
    for i, block in enumerate(items):
        if i in paired:
            continue
        mark = marker(block)
        if not mark:
            continue
        row = dict(mark, source=i, target=i, fragments=[], col=x(block),
                   duplicate=None, same_line=False)
        if mark["detached"]:
            fragments = []
            for j in range(i + 1, min(len(items), i + 4)):
                target = items[j]
                if not unchanged(target) or not close(block, target):
                    break
                if target["text"].strip() in (")", ".") and not target.get("bullet"):
                    if target["text"].strip() == ")" and open_before[j] > 0:
                        break
                    fragments.append(j)
                    continue
                other = marker(target)
                if other and other["key"] != mark["key"]:
                    break
                if other and other["detached"]:
                    break
                duplicate = (other["cut"] if other else
                             repeated_prefix(target["text"], mark))
                # Text to the right of a detached mark, never a separate
                # paragraph to its left. Permit equal text origins if the
                # source line repeats the exact number.
                if x(target) < x(block) + (0 if duplicate is not None else 3):
                    break
                if not target["text"].strip() or target.get("bullet") and not other:
                    break
                row.update(target=j, fragments=[i] + fragments,
                           duplicate=duplicate, cut=0,
                           same_line=close(block, target, same_line=True))
                paired.add(j)
                break
            if row["target"] == i:
                # Keep unmatched markers: they may represent real content.
                continue
        else:
            row["duplicate"] = repeated_prefix(block["text"], mark, mark["cut"])
        rows.append(row)

    # Find consecutive neighbors in each physical list column. Do not treat
    # numbers in nested lists (which restart from 1) as one flat sequence.
    sequence = set()
    links = {}
    for pos, row in enumerate(rows):
        candidate = items[row["source"]]
        for direction in (-1, 1):
            j = pos + direction
            while 0 <= j < len(rows):
                peer = rows[j]
                other = items[peer["source"]]
                if other["page"] != candidate["page"]:
                    break
                # A duplicated glyph extends the apparent left edge by one
                # label-width. Accept that small shift only when a fragment
                # was actually detected. A parent heading closes the group.
                fragment = (row["duplicate"] is not None or peer["duplicate"] is not None
                            or row["source"] != row["target"]
                            or peer["source"] != peer["target"])
                tolerance = max(12, 1.8 * max(font(candidate), font(other))) if fragment else 12
                if peer["key"][0] != row["key"][0] and peer["col"] < row["col"] - 6:
                    break
                if peer["key"][0] == row["key"][0] and abs(peer["col"] - row["col"]) <= tolerance:
                    if peer["key"][1] == row["key"][1] + direction:
                        sequence.update((pos, j))
                        links.setdefault(pos, set()).add(j)
                        links.setdefault(j, set()).add(pos)
                    break
                j += direction

    skip = set()
    normalized = set()
    paren_artifact = False
    for pos, row in enumerate(rows):
        target = items[row["target"]]
        source = items[row["source"]]
        attached = row["source"] != row["target"]
        confirmed = pos in sequence
        if attached:
            # A detached bare numeral is only safe with a sequence or a
            # physically repeated copy; explicit punctuation plus same-row
            # geometry is also sufficient.
            if not (confirmed or row["same_line"] and
                    (row["explicit"] or row["duplicate"] is not None)):
                continue
        elif not (row["explicit"] or confirmed):
            continue

        cut = row["cut"]
        duplicate = row["duplicate"]
        if duplicate is not None:
            # When the first marker is a detached glyph, a repeated *bare*
            # number in its neighboring run is corroborated by the geometry.
            # Inline duplication needs a sequence AND explicit artifact
            # punctuation, or an external label extracted from a second glyph.
            if attached and (row["same_line"] or confirmed):
                # If the neighboring text contains its own genuine list
                # marker with an additional numeric quantity, remove just
                # that list marker; do not strip the quantity.
                cut = duplicate
            elif confirmed and (
                (row["external"] and source.get("bullet_source") is not None)
                or source["text"][cut:].lstrip().startswith((".", ")"))
                or not row["explicit"]
            ):
                rest = source["text"][duplicate:].lstrip()
                # A quantity such as '1 mol' or '2 kg' can be the real
                # content of an item; preserve it rather than guess.
                if not quantity_remainder(rest):
                    cut = duplicate
        trim(target, cut)
        target.update(bullet=True, bullet_text=row["label"] + ".",
                      continuation=False, normalized_list=True)
        normalized.add(row["target"])
        if attached and (any(items[k].get("text", "").strip() == ")" for k in row["fragments"])
                         or source.get("text", "").rstrip().endswith(")") and not source.get("bullet")):
            paren_artifact = True
        skip.update(row["fragments"])

    # Align a recovered sibling group to the text column of its intact
    # entries rather than to the accidental left edge of an extra digit.
    # Honor any explicit indentation edit (its origin no longer matches).
    visited = set()
    for root in links:
        if root in visited:
            continue
        pending, group = [root], []
        while pending:
            pos = pending.pop()
            if pos in visited:
                continue
            visited.add(pos)
            group.append(pos)
            pending.extend(links.get(pos, ()))
        if not any(rows[pos]["duplicate"] is not None or rows[pos]["source"] != rows[pos]["target"]
                   for pos in group):
            continue
        siblings = [items[rows[pos]["target"]] for pos in group if rows[pos]["target"] in normalized]
        if len(siblings) < 2:
            continue
        origins = [x(b) - float(b.get("indent", 0)) for b in siblings]
        if max(origins) - min(origins) > 1:
            continue  # do not undo a user's indentation edit
        anchor = max(siblings, key=lambda b: b.get("indent", 0))
        for b in siblings:
            b["indent"], b["level"] = anchor.get("indent", 0), anchor.get("level", 0)

    # Split closing parentheses used by the PDF's numbering glyph can appear
    # at the end of a nested list. Only hide unmatched isolated ')' after a
    # confirmed list sequence, with no pending opening parenthesis in content.
    balance = 0
    previous = None
    for i, block in enumerate(items):
        if i in skip:
            continue
        if (paren_artifact and len(sequence) >= 2 and unchanged(block) and block["text"].strip() == ")"
                and not block.get("bullet") and balance == 0
                and previous in normalized and close(items[previous], block)
                and x(block) <= x(items[previous]) + 1.8 * font(block)):
            skip.add(i)
            continue
        if block.get("kind") == "text":
            text = block.get("text", "")
            for c in text:
                if c == "(":
                    balance += 1
                elif c == ")":
                    balance = max(0, balance - 1)
        previous = i

    return [b for i, b in enumerate(items) if i not in skip]


def _clean_redundant_display(blocks):
    """Hide only demonstrably redundant display text, never change source/edits.

    PDF fragments and restored source titles can overlap exactly. Compare whole
    adjacent phrases (never fuzzy words or scientific symbols). Keep images,
    distinct bullets, numbered steps, and every Cloze deletion unchanged.
    """
    def normalized(value):
        return " ".join(value.split())

    def text(block):
        return normalized(str(block.get("text", "")))

    def plain(block):
        return block.get("kind") == "text" and not re.search(
            r"\{\{(?:c\d+::)|\}\}", block.get("text", "")
        )

    result = []
    i = 0
    while i < len(blocks):
        block = blocks[i]
        # Re-restored copies of the very same source line can carry a bullet.
        if result and plain(block) and plain(result[-1]) and text(block) and (
            block.get("restored_source_title") or result[-1].get("restored_source_title")
        ) and block.get("source_id") is not None and block.get("source_id") == result[-1].get("source_id") and text(block) == text(result[-1]):
            i += 1
            continue
        # An unbulleted fragment can be a second copy of the definition
        # directly preceding it. Compare the complete phrase, even if the
        # repeated text is split across several physical PDF lines.
        if result and plain(block) and not block.get("bullet") and text(block):
            phrases = []
            for previous in reversed(result):
                if not plain(previous) or not text(previous):
                    break
                phrases.insert(0, text(previous))
                if previous.get("bullet") or previous.get("restored_source_title") or not previous.get("continuation"):
                    break
            before = " ".join(phrases)
            suffix = before.split(":", 1)[1].strip() if ":" in before else ""
            # Exact comparisons only, with whitespace normalization. A long
            # enough phrase is required to avoid treating a variable/number
            # or ordinary repeated short label as a duplicate.
            targets = {v for v in (before, suffix) if len(v) >= 16 and len(v.split()) >= 3}
            repeated = ""
            matched = None
            for j in range(i, min(i + 8, len(blocks))):
                candidate = blocks[j]
                if not plain(candidate) or candidate.get("bullet") or not text(candidate):
                    break
                repeated = normalized(repeated + " " + text(candidate))
                if repeated in targets:
                    matched = j + 1
                    break
                if not any(t.startswith(repeated + " ") for t in targets):
                    break
            if matched is not None:
                i = matched
                continue
        result.append(block)
        i += 1

    # An empty trailing generic heading is often the beginning of the next
    # source section. Do not hide a heading with any following text/image or
    # a real numbered step; keep the original block for source review.
    while result:
        last_index = len(result) - 1
        while last_index >= 0 and result[last_index].get("kind") == "text" and not text(result[last_index]):
            last_index -= 1
        if last_index < 0:
            break
        last = result[last_index]
        if not (plain(last) and re.fullmatch(
            r"(?:rappels?|remarques?|notes?|exemples?|formules?|définitions?|résumés?)\s*:",
            text(last), re.I
        )):
            break
        if re.fullmatch(r"\d+[.)]", last.get("bullet_text", "")):
            break
        if not any(
            b.get("kind") == "image" or (text(b) and not re.fullmatch(
                r"(?:rappels?|remarques?|notes?|exemples?|formules?|définitions?|résumés?)\s*:",
                text(b), re.I
            ))
            for b in result[:last_index]
        ):
            break
        del result[last_index:]
    return result


def _section_key(value):
    """Normalize layout-only spelling differences for whole-phrase comparisons."""
    value = value.casefold().translate(str.maketrans({
        "’": "'", "–": "-", "—": "-", "‑": "-", "−": "-",
    }))
    value = re.sub(r"\s*-\s*", "-", value)
    return " ".join(value.split()).strip(" :")


def _section_contains(value, label):
    phrase = _section_key(label)
    return bool(phrase and re.search(r"(?<!\w)" + re.escape(phrase) + r"(?!\w)", _section_key(value)))


def _section_words(value):
    """Match simple French plural variants without conflating different concepts."""
    words = re.findall(r"[^\W\d_]+", _section_key(value), re.UNICODE)
    return [w[:-1] if len(w) > 4 and w.endswith(("s", "x")) else w for w in words]


def _heading_words_only(label):
    return all(c.isalpha() or c.isspace() or c in "-’':–—‑" for c in label)


def _section_variant(value, label):
    if not _heading_words_only(label):
        return False
    words, target = _section_words(value), _section_words(label)
    return bool(target and any(words[i:i + len(target)] == target
                               for i in range(len(words) - len(target) + 1)))


def _heading_layout(candidate, previous):
    """Require a typographic distinction or an outdent from real answer content."""
    if candidate.get("bold"):
        return True
    x = candidate.get("text_x")
    if x is None:
        return False
    return any(b.get("kind") == "text" and b.get("text") and
               b.get("bullet") and b.get("text_x", x) >= x + 6
               for b in previous)


def _is_next_section(block):
    # The flag is derived from the PDF on each parse (including old project ZIPs).
    # A user who edits that source line must never have the edit hidden.
    return (block.get("kind") == "text"
            and not block.get("bullet")
            and block.get("next_section_heading") == block.get("text")
            and bool(block.get("text")))


def study_blocks(blocks):
    """Use the same visible content for preview, JSON requests and Anki export."""
    return [b for b in blocks if not _is_next_section(b)]


def mark_next_section_headings(cards):
    """Resolve section labels stranded just before the next CARTE marker.

    Keep original blocks, images and source metadata intact: old project files
    must still reload, and the original PDF remains auditable. Only omit a line
    from study content when the next card independently identifies that subject.
    Never remove a numbered/bulleted answer, a Cloze, a continuation, an image,
    the only answer, or a label belonging to the current card.
    """
    for current, following in zip(cards, cards[1:]):
        blocks = current["blocks"]
        if not blocks:
            continue
        # A blank extracted bullet can follow a label. It cannot itself be a heading.
        last = len(blocks) - 1
        while last >= 0 and blocks[last].get("kind") == "text" and not blocks[last].get("text", "").strip():
            last -= 1
        if last < 1:
            continue
        candidate = blocks[last]
        label = candidate.get("text", "").strip()
        if (candidate.get("kind") != "text" or candidate.get("bullet")
                or candidate.get("continuation") or candidate.get("restored_source_title")
                or label != candidate.get("layout_text", "").strip()
                or not label or len(label) > 100 or len(label.split()) > 12
                or not any(c.isalpha() for c in label)
                or re.search(r"[.!?;=<>]|\{\{|\}\}", label)):
            continue
        if not any(b.get("kind") == "image" or (b.get("kind") == "text" and b.get("text", "").strip())
                   for b in blocks[:last]):
            continue
        own = [current.get("original_title", current.get("title", "")), *current.get("source_context", [])]
        upcoming = [following.get("original_title", following.get("title", "")), *following.get("source_context", [])]
        # A whole, independent heading must identify the next source card and
        # not the current source card. This is intentionally not a keyword list
        # or a fuzzy match; it works equally for Capillarité and other subjects.
        if any(_section_contains(value, label) or _section_variant(value, label) for value in own):
            continue
        matches_title = any(_section_contains(value, label) or _section_variant(value, label)
                            for value in upcoming)
        if not matches_title:
            # OneNote often writes the heading *before* CARTE, but the next
            # question starts with a singular form or uses only the main noun.
            # Look at the first lines of the next source, not AI-generated text.
            if not _heading_layout(candidate, blocks[:last]):
                continue
            next_lines = [b["text"] for b in following.get("source_elements", [])
                          if b.get("kind") == "text" and b.get("text")][:4]
            current_lines = own + [b["text"] for b in blocks[:last]
                                   if b.get("kind") == "text" and b.get("text")]
            if any(_section_variant(value, label) for value in current_lines):
                continue
            exact_next = any(_section_variant(value, label) for value in next_lines)
            words = _section_words(label)
            # A distinctive leading noun + heading layout + the next title
            # reusing that noun is sufficient (e.g. Dipôles électrostatiques
            # before "Dipôle électrique"). Never use generic heading words.
            generic = {"définition", "structure", "fonction", "propriété", "exemple",
                       "remarque", "application", "relation", "caractéristique",
                       "principe", "effet", "type", "système", "généralité"}
            main = words[0] if words else ""
            related_next = (_heading_words_only(label) and len(words) >= 2
                            and len(main) >= 5 and main not in generic
                            and any(main in _section_words(value) for value in upcoming)
                            and not any(main in _section_words(value) for value in current_lines))
            if not exact_next and not related_next:
                continue
        candidate["next_section_heading"] = candidate["text"]
        current["back"] = render_blocks(blocks)


def render_blocks(blocks, *, legacy_layout=False):
    """HTML derived from editable text + physical indentation, preserving line order."""
    blocks = _numbered_list_display(study_blocks(blocks))
    if not legacy_layout:
        blocks = _repair_list_fragments(blocks)
    blocks = _clean_redundant_display(blocks)
    result = []
    image_ids = {b.get("source_id") for b in blocks if b["kind"] == "image"}
    associated = {}
    for b in blocks:
        if b.get("image_source_id") in image_ids and not b.get("text"):
            associated.setdefault(b["image_source_id"], []).append(b)
    for block in blocks:
        if block.get("image_source_id") in associated and not block.get("text"):
            continue  # Its glyph is rendered beside the associated image below.
        margin = float(block.get("indent", 0))
        if not math.isfinite(margin) or not 0 <= margin <= 10000:
            raise ValueError("Retrait invalide.")
        style = f"position:relative;margin-left:{margin + 24:g}px;white-space:pre-wrap;overflow-wrap:anywhere;line-height:1.4;"
        if block["kind"] == "image":
            glyphs = ""
            for linked in associated.get(block.get("source_id"), []):
                if linked.get("bullet"):
                    fraction = max(
                        0,
                        min(
                            100,
                            100
                            * (linked["bbox"][1] - block["bbox"][1])
                            / max(1, block["bbox"][3] - block["bbox"][1]),
                        ),
                    )
                    glyphs += (
                        f'<span style="position:absolute;right:100%;margin-right:8px;top:{fraction:g}%">'
                        f"{html.escape(_display_bullet(linked.get('bullet_text', '•'), legacy_layout=legacy_layout))}</span>"
                    )
            # Display at the source layout width, not the PNG's raster width.
            # Like indentation above, map PDF points to CSS pixels so small
            # images stay small; max-width lets them shrink on narrow screens.
            width_style = ""
            bbox = block.get("bbox")
            if bbox is not None:
                width = bbox[2] - bbox[0]
                if math.isfinite(width) and width > 0:
                    width_style = f"width:{width:g}px;"
            result.append(
                f'<div style="{style}">{glyphs}<img src="{html.escape(block["media_name"], quote=True)}" '
                f'style="{width_style}max-width:100%;height:auto" alt="Image du PDF"></div>'
            )
        else:
            bullet = block.get("bullet_text", "") if block.get("bullet") else ""
            list_style = ";white-space:nowrap;font-variant-numeric:tabular-nums" if block.get("normalized_list") else ""
            # Separate display lines preserve uncertain wraps and each bullet point.
            # Hanging bullets must not shift text relative to wrapped lines.
            glyph = (
                (
                    f'<span style="position:absolute;right:100%;margin-right:8px{list_style}">'
                    f"{html.escape(_display_bullet(bullet, legacy_layout=legacy_layout))}</span>"
                )
                if bullet
                else ""
            )
            value = render_text(block)
            if block.get("moved_definition"):
                value = value.replace("\n", " ")
            if (
                block.get("continuation")
                and not block.get("bullet")
                and result
                and result[-1].startswith("<div data-level=")
            ):
                result[-1] = result[-1][:-6] + " " + value + "</div>"
            else:
                result.append(
                    f'<div data-level="{block.get("level", 0)}" style="{style}">{glyph}{value}</div>'
                )
    return "\n".join(result)


def parse_pdf(data):
    cards = []
    with fitz.open(stream=data, filetype="pdf") as doc:
        elements = extract_elements(doc)
        boundaries = detect_boundaries(elements)
        stack = []
        # Only explicit styling creates context before the first marker.
        if boundaries:
            first_marker = elements.index(boundaries[0][0])
            for e in reconstruct_lines(elements[:first_marker]):
                if e["kind"] == "text" and e["bold"]:
                    heading_context([e], stack)
        for number, (marker, raw) in enumerate(boundaries):
            items = reconstruct_lines(raw)
            title_lines, context, warnings = heading_context(items, stack)
            title = "\n".join(e["text"] for e in title_lines)
            body = items[len(title_lines) :]
            if not body:
                warnings.append(
                    "Aucun verso distinct : vérifier la répartition titre/contenu."
                )
            text_items = [e for e in items if e["kind"] == "text" and e["text"]]
            for a, b in zip(text_items, text_items[1:]):
                if a["page"] == b["page"] and abs(a["bbox"][1] - b["bbox"][1]) < 3:
                    warnings.append(
                        "Colonnes ou fragments sur une même ligne : ordre à vérifier."
                    )
            for image in (e for e in items if e["kind"] == "image"):
                if any(
                    t["page"] == image["page"]
                    and (fitz.Rect(t["bbox"]) & fitz.Rect(image["bbox"])).get_area() > 4
                    for t in text_items
                ):
                    warnings.append(
                        "Texte superposé à une image : vérifier les doublons et les associations."
                    )
            # Walk only bullet-defined outline nodes beneath an established
            # heading. Wrapped lines are never new parents. This carries the
            # actual indentation tree across CARTE markers, including section
            # transitions that occur at the end of the preceding card.
            if stack and title_lines:
                previous = None
                for element in body:
                    if element["kind"] != "text" or not element["text"]:
                        continue
                    if previous and _is_continuation(previous, element):
                        if (
                            stack
                            and stack[-1].get("source_id") == previous["source_id"]
                        ):
                            stack[-1]["title"] += "\n" + element["text"]
                            stack[-1]["source_id"] = element["source_id"]
                            stack[-1]["context_allowed"] = False
                        previous = element
                        continue
                    previous = element
                    if not element["bullet"]:
                        continue
                    x = element["text_x"]
                    while stack and stack[-1]["x"] >= x - 4:
                        stack.pop()
                    if stack:
                        stack.append(
                            dict(
                                title=element["text"],
                                context_allowed=True,
                                x=x,
                                size=element["font_size"],
                                source_id=element["source_id"],
                            )
                        )
            positions = assign_indentation(body)
            warnings += associate_images(body)
            for e in items:
                warnings.extend(e.get("warnings", []))
                if e["kind"] == "text" and e.get("direction") != (1.0, 0.0):
                    warnings.append(
                        "Texte tourné : vérifier l’ordre de lecture dans le PDF."
                    )
                if e["kind"] == "text" and "\ufffd" in e["text"]:
                    warnings.append("Caractère non décodé : consulter le PDF source.")
            if any(
                e["kind"] == "text"
                and not e.get("bullet")
                and not e.get("continuation")
                for e in body
            ):
                warnings.append(
                    "Lignes sans puce conservées avec leur retrait ; vérifier les paragraphes."
                )
            kind = " ".join(marker["original_text"].upper().split())
            if kind == "CARTE CLOZE":
                warnings.append(
                    "Cloze : ajouter/vérifier les suppressions {{c1::texte}} avant export."
                )
            regions = []
            # Full card source is reviewable across page boundaries, including markers.
            for page_no in sorted({marker["page"]} | {e["page"] for e in raw}):
                page = doc[page_no]
                page_items = [e for e in [marker] + raw if e["page"] == page_no]
                rect = fitz.Rect(page_items[0]["bbox"])
                for e in page_items[1:]:
                    rect |= fitz.Rect(e["bbox"])
                rect = (
                    fitz.Rect(rect.x0 - 8, rect.y0 - 6, rect.x1 + 8, rect.y1 + 6)
                    & page.rect
                )
                regions.append(dict(page=page_no, bbox=tuple(rect)))
            media = list(
                {
                    e["media_name"]: (e["media_name"], e["image"])
                    for e in raw
                    if e["kind"] == "image"
                }.values()
            )
            # Keep coordinates and source text for audits/editing without embedding bytes.
            blocks = [
                {k: v for k, v in e.items() if k not in ("image", "warnings")}
                for e in body
            ]
            title_html = "\n".join(render_text(e) for e in title_lines)
            cards.append(
                dict(
                    id=number,
                    type=kind,
                    front=(html.escape(" — ".join(context)) + " — " if context else "")
                    + title_html
                    if title
                    else "",
                    title=title,
                    title_html=title_html,
                    context=context,
                    back=render_blocks(blocks),
                    blocks=blocks,
                    media=media,
                    warnings=list(dict.fromkeys(warnings)),
                    levels=positions,
                    page=marker["page"],
                    bbox=regions[0]["bbox"],
                    regions=regions,
                    source_elements=[
                        {k: v for k, v in e.items() if k not in ("image", "warnings")}
                        for e in raw
                    ],
                    title_source_ids=[e["source_id"] for e in title_lines]
                    + [e["bullet_source"] for e in title_lines if "bullet_source" in e],
                )
            )
    # The document is closed; release decoded PDF resources before editing/export.
    fitz.TOOLS.store_shrink(100)
    # The raw context/metadata remain unchanged so older ZIPs still validate.
    label_forms = {}
    for element in elements:
        if element.get("kind") == "text" and element.get("text"):
            label_forms.setdefault(element["text"], set()).add(block_notation(element))
    for card in cards:
        label_forms.setdefault(card["title"], set()).add(title_notation(card))
    for card in cards:
        labels = {label: next(iter(label_forms[label])) for label in card["context"]
                  if label in label_forms and len(label_forms[label]) == 1
                  and next(iter(label_forms[label])) != label}
        if labels:
            card["script_context"] = labels
        apply_reviewed_partition(card)
        simplify_question(card)
        if card["type"] == "CARTE OCCLUSION":
            from occlusion import prepare_occlusion

            prepare_occlusion(card)
    mark_next_section_headings(cards)
    return cards


def definition_split(title):
    """Move only evidenced explanatory suffixes; category separators stay intact."""
    if ":" not in title:
        return None
    left, right = title.split(":", 1)
    if not right.strip():
        return None
    # Conservative language evidence plus literal concepts verified in the references.
    concepts = {
        "Organisation hiérarchisée du vivant",
        "Théorie cellulaire",
        "Les atomes du vivant",
        "Photosynthèse",
        "Les hydrocarbures",
        "Les groupes fonctionnels",
        "Glucose, fructose et galactose",
        "Disaccharides",
        "Sucrase",
        "Lactase",
        "Polysaccharides",
        "Triglycéride",
        "Phospholipides",
        "Protéines",
        "Liaison peptidique",
        "Polypeptide",
        "Domaines fonctionnels",
        "Dénaturation",
        "Acides nucléiques",
        "Chromatine",
        "Nucléole",
        "Ribosomes",
        "Système membranaire interne",
        "RER",
        "L’appareil de Golgi",
        "Lysosomes",
        "Mitochondries",
        "Cytosquelette",
        "Solution tampons",
        "L’eau est essentielle à la vie",
        "Glandes exocrines",
        "Totémisme",
        "Nouvel objet de l’anthropologie",
    }
    if left.strip() in concepts or re.match(
        r"\s*(?:est |sont |désigne |désignent |se définit |correspond |permet |permettent )",
        right,
        re.I,
    ):
        return left.rstrip(), right
    return None


def simplify_question(card):
    """Keep exact concept and nearest ancestor; preserve original hierarchy for audits."""
    card["source_context"] = list(card["context"])
    card["original_title"] = card["title"]
    card["context"] = card["context"][-1:]
    if card["context"]:
        parent = definition_split(card["context"][0])
        if parent:
            card["context"] = [parent[0]]
    split = definition_split(card["title"])
    if split and not card.get("source_partitioned"):
        concept, explanation = split
        # The colon remains with the suffix so punctuation is neither lost nor duplicated.
        ids = list(card["title_source_ids"])
        runs = source_title_runs(card)
        if "".join(r["text"] for r in runs) != card["original_title"]:
            runs = []
        split_at = card["original_title"].index(":")
        suffix = ":" + explanation
        card["blocks"].insert(
            0,
            dict(
                kind="text",
                text=suffix,
                **({"layout_text": suffix, "text_runs": slice_runs(runs, split_at, len(card["original_title"]))} if runs else {}),
                source_id=ids[0] if ids else "definition",
                definition_source_ids=ids,
                text_x=next(
                    (
                        e["text_x"]
                        for e in card["source_elements"]
                        if e.get("source_id") in ids and "text_x" in e
                    ),
                    0,
                ),
                indent=0,
                level=0,
                continuation=False,
                moved_definition=True,
            ),
        )
        card["title"] = concept
        card["title_html"] = render_pdf_runs(slice_runs(runs, 0, len(concept))) if runs else render_notation(concept)
        card["definition_moved"] = True
    elif (
        ":" in card["title"]
        and card["title"].split(":", 1)[1].strip()
        and not card.get("source_partitioned")
    ):
        card["warnings"].append(
            "Deux-points ambigu : titre conservé, répartition à vérifier."
        )
    card["front"] = render_context(card) + card["title_html"]
    card["back"] = render_blocks(card["blocks"])


def apply_reviewed_partition(card):
    """Resolve only the ten exact passages reviewed against the supplied PDFs."""
    if card["blocks"]:
        return
    recipe = recipe_for(card["type"], card["title"])
    if recipe is None:
        return
    body = reconstruct_lines(card["source_elements"])
    source_title = card["title"]
    if recipe["title"] not in source_title:
        card["warnings"].append(
            "Passage reconnu, mais titre coupé différemment : répartition à confirmer dans l’éditeur."
        )
        return
    deletion = recipe.get("deletion")
    if deletion:
        matches = [b for b in body if b["kind"] == "text" and deletion in b["text"]]
        if len(matches) != 1 or matches[0]["text"].count(deletion) != 1:
            card["warnings"].append(
                "Passage reconnu, mais suppression ambiguë ou coupée : annoter dans l’éditeur."
            )
            return
        b = matches[0]
        b["text"] = b["text"].replace(deletion, "{{c1::" + deletion + "}}", 1)
    card["title"] = recipe["title"]
    card["title_html"] = render_notation(recover_source_scripts(recipe["title"], card["source_elements"]))
    card["front"] = render_context(card) + card["title_html"]
    card["source_title"] = source_title
    card["source_title_restored"] = True
    card["source_partitioned"] = True
    card["title_source_ids"] = []
    card["reviewed_recipe"] = recipe["id"]
    card["blocks"] = body
    card["levels"] = assign_indentation(body)
    card["back"] = render_blocks(body)
    card["warnings"] = [
        w
        for w in card["warnings"]
        if not w.startswith(
            (
                "Aucun verso distinct",
                "Cloze : ajouter",
                "Premier paragraphe",
                "Titre issu d’un paragraphe",
            )
        )
    ]
    if deletion:
        card["cloze_body_only"] = True
        card["proposed_deletion"] = deletion
        card["warnings"].append(
            "Cible Cloze proposée depuis le texte original : "
            + deletion
            + ". À confirmer avant validation."
        )
    else:
        card["warnings"].append(
            "Recto extrait littéralement du passage ; le texte source intégral est conservé au verso. À vérifier avant validation."
        )


def restore_source_title(card, source_title):
    """Recover a heading misclassified as the whole question, once only."""
    if source_title and not card.get("source_title_restored"):
        card["blocks"].insert(
            0,
            dict(
                kind="text",
                text=source_title,
                indent=0,
                level=0,
                bullet=False,
                restored_source_title=True,
            ),
        )
        card["source_title_restored"] = True


def update_edited_levels(blocks):
    """Keep exported level metadata in step with explicit editor indents."""
    positions = []
    for value in sorted(
        float(b["indent"]) for b in blocks if b["kind"] == "text" and b.get("text")
    ):
        if not positions or value - positions[-1] > 4:
            positions.append(value)
    for b in blocks:
        b["level"] = (
            min(range(len(positions)), key=lambda n: abs(positions[n] - b["indent"]))
            if positions
            else 0
        )
    return positions


def preview_html(back, media):
    for name, raw in media:
        back = back.replace(
            'src="' + name + '"',
            'src="data:image/png;base64,' + base64.b64encode(raw).decode() + '"',
        )
    return back


def crop(data, card, scale=2, region_index=0):
    region = card.get("regions", [dict(page=card["page"], bbox=card["bbox"])])[
        region_index
    ]
    with fitz.open(stream=data, filetype="pdf") as doc:
        page = doc[region["page"]]
        rect = fitz.Rect(region["bbox"]) & page.rect
        zoom = min(scale, math.sqrt(16_000_000 / max(rect.get_area(), 1)))
        result = page.get_pixmap(
            matrix=fitz.Matrix(zoom, zoom), clip=rect, alpha=False
        ).tobytes("png")
    fitz.TOOLS.store_shrink(100)
    return result

