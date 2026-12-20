"""iPad-friendly review of coordinate-preserving conversion and explicit partial export."""

import base64
import copy
import hashlib
import html
from pathlib import Path

import streamlit as st
import streamlit.components.v1 as components

from engine import (
    crop,
    parse_pdf,
    preview_html,
    render_blocks,
    block_notation, title_notation, context_notation, render_context,
    update_edited_levels,
)
from scientific_text import render_notation
from exporter import build_apkg, export_plan, export_reason, source_bundle, fields_for
from exporter import cloze_numbers
from cloze_preview import preview_cloze
from cloze_manager import editor as cloze_editor, apply_event as apply_cloze_event, duplicate_cloze
from manual_workflow import (
    make_request,
    chatgpt_prompt,
    apply_corrections,
    canonical,
    move_source_title,
)
from project import save_project, load_project
from occlusion import (
    apply_editor_event,
    groups,
    fingerprint,
    review_group,
    ready_to_confirm,
    confirm_note,
    invalidate,
    duplicate_occlusion,
)
from occlusion_component import editor as occlusion_editor

st.set_page_config(page_title="Deckly ♡", page_icon="🎀", layout="wide")
# Deckly visual identity: CSS-only theme, no changes to parsing, editing or export.
st.markdown(
    """
    <style>
    :root {
      --deckly-bg: #FFFBFC;
      --deckly-surface: #FFFFFF;
      --deckly-border: #F1E4E9;
      --deckly-accent: #AD7189;
      --deckly-text: #563745;
    }
    .stApp, [data-testid="stAppViewContainer"],
    [data-testid="stMain"] { background-color: var(--deckly-bg); }
    [data-testid="stHeader"] { background: rgba(255,251,252,.94); }
    h1, h2, h3 { color: var(--deckly-text); letter-spacing: -.02em; }
    h1 { font-weight: 750; }
    [data-testid="stCaptionContainer"] { color: #946F7D; }
    div.stButton > button[kind="primary"],
    div.stDownloadButton > button[kind="primary"] {
      background: var(--deckly-accent);
      color: white;
      border-color: var(--deckly-accent);
    }
    div.stButton > button, div.stDownloadButton > button {
      border-radius: 10px;
      border-color: #E7CCD6;
    }
    div.stButton > button:hover, div.stDownloadButton > button:hover {
      border-color: var(--deckly-accent);
      color: var(--deckly-accent);
    }
    [data-testid="stFileUploader"] section {
      background: var(--deckly-surface);
      border-color: #E7CCD6;
      border-radius: 12px;
    }
    [data-testid="stExpander"] {
      background: var(--deckly-surface);
      border: 1px solid var(--deckly-border);
      border-radius: 12px;
    }
    </style>
    """,
    unsafe_allow_html=True,
)
st.title("deckly.")
st.caption("Your notes, your cards, your way. ♡")
st.caption(
    "PDF → ChatGPT manuel (facultatif et gratuit) → Anki. Le document source reste la référence."
)
uploaded = st.file_uploader(
    "Importer un PDF balisé CARTE ou un projet Anki Studio (.zip)", type=["pdf", "zip"]
)
if uploaded is None:
    st.stop()
input_data = uploaded.getvalue()
input_id = hashlib.sha256(input_data).hexdigest()
if st.session_state.get("input_id") != input_id:
    try:
        with st.spinner(
            "Lecture du projet ou extraction des textes, positions et images…"
        ):
            if uploaded.name.lower().endswith(".zip"):
                loaded = load_project(input_data)
                data, cards, digest = loaded["data"], loaded["cards"], loaded["digest"]
                document_name, exchange = loaded["name"], loaded["exchange"]
                validated_input = loaded["validated"]
            else:
                data = input_data
                digest = input_id
                cards = parse_pdf(data)
                document_name, exchange, validated_input = (
                    Path(uploaded.name).stem,
                    None,
                    set(),
                )
    except Exception as error:
        st.error(f"Lecture impossible : {error}")
        st.stop()
    st.session_state.update(
        input_id=input_id,
        pdf_data=data,
        document_name=document_name,
        digest=digest,
        cards=cards,
        edits={},
        validated=validated_input,
        revisions={},
        apkg=None,
        bundle=None,
        project_payload=None,
        exchange=exchange,
        correction_notice=None,
        export_selection=None,
        pending_duplicate=None,
    )
data = st.session_state.pdf_data
digest = st.session_state.digest
cards = [st.session_state.edits.get(i, c) for i, c in enumerate(st.session_state.cards)]
validated = st.session_state.validated
if not cards:
    st.warning(
        "Aucun marqueur textuel détecté. Un PDF scanné nécessite une reconnaissance de texte "
        "(OCR), non disponible ici. Aucun contenu n’a été converti."
    )
    st.download_button(
        "Conserver le PDF source", data, file_name="source.pdf", mime="application/pdf"
    )
    st.stop()
counts = {
    k: sum(c["type"] == k for c in cards)
    for k in ("CARTE", "CARTE CLOZE", "CARTE OCCLUSION")
}
st.write(
    f"**{len(cards)} marqueurs / notes détectés** · {counts['CARTE']} Basic · "
    f"{counts['CARTE CLOZE']} Cloze · {counts['CARTE OCCLUSION']} Occlusion"
)

mode = st.radio("Méthode", ["Sans IA", "ChatGPT manuel (gratuit)"], horizontal=True)
if mode == "ChatGPT manuel (gratuit)":
    st.subheader("1. Préparer un lot pour ChatGPT")
    st.caption(
        "Aucune API ni connexion automatique. Le JSON contient les textes et les retraits, sans PDF ni images. "
        "Copiez le prompt dans ChatGPT, puis collez sa réponse ici. "
        "Les textes copiés seront partagés avec ChatGPT selon votre utilisation de ce service."
    )
    st.caption(f"Toutes les cartes du document seront incluses ({len(cards)} cartes).")
    if st.button("Générer le JSON et le prompt"):
        request, states = make_request(cards, digest)
        st.session_state.exchange = dict(request=request, states=states)
        st.session_state.project_payload = None
        st.session_state.correction_notice = None
    exchange = st.session_state.exchange
    if exchange:
        request = exchange["request"]
        st.caption(
            f"Lot actif : {len(request['cards'])} cartes · référence {request['request_id'][:12]}"
        )
        st.code(chatgpt_prompt(request), language="text")
        st.download_button(
            "Télécharger le JSON léger",
            canonical(request),
            file_name="cartes_chatgpt.json",
            mime="application/json",
        )
        st.subheader("2. Réimporter les rectos corrigés")
        answer = st.text_area(
            "Réponse JSON de ChatGPT", key="answer_" + request["request_id"], height=180
        )
        answer_file = st.file_uploader(
            "Ou importer la réponse JSON",
            type=["json"],
            key="answer_file_" + request["request_id"],
        )
        if st.button("Appliquer les corrections JSON"):
            try:
                corrected, changed = apply_corrections(
                    cards,
                    digest,
                    request,
                    exchange["states"],
                    answer_file.getvalue() if answer_file else answer,
                )
                for i in changed:
                    st.session_state.edits[i] = corrected[i]
                    st.session_state.revisions[i] = (
                        st.session_state.revisions.get(i, 0) + 1
                    )
                    validated.discard(i)
                st.session_state.apkg = None
                st.session_state.bundle = None
                st.session_state.project_payload = None
                st.session_state.correction_notice = f"{len(changed)} carte(s) corrigée(s). Versos existants et images conservés."
                st.rerun()
            except (ValueError, TypeError, KeyError, UnicodeError) as error:
                st.error(f"Corrections refusées, aucune carte modifiée : {error}")
    if st.session_state.correction_notice:
        st.success(st.session_state.correction_notice)

# Keep original storage indices stable for existing Anki GUIDs and pending exchanges.
# Display copies directly after their source, without shifting those indices.
display_indices = sorted(
    range(len(cards)), key=lambda i: (cards[i].get("duplicate_of", i), i)
)
io_indices = [
    i for i in display_indices
    if cards[i]["type"] == "CARTE OCCLUSION" and cards[i].get("io", {}).get("canvas")
]
cloze_indices = [i for i in display_indices if cards[i]["type"] == "CARTE CLOZE"]
# Keep navigation in non-widget state: Streamlit can recreate a selectbox
# when its formatted labels or options change (e.g. editing a Cloze title).
selection_key = f"selected_card_{input_id}"
if selection_key not in st.session_state:
    st.session_state[selection_key] = st.session_state.get(f"select_{digest}", display_indices[0])
pending = st.session_state.pop("pending_duplicate", None)
if pending is not None:
    st.session_state[selection_key] = pending
    if cards[pending]["type"] == "CARTE CLOZE":
        st.session_state["cloze_missing_only"] = False

def exclusive_mode(own, other):
    if st.session_state.get(own):
        st.session_state[other] = False

io_mode = st.toggle("Gérer les occlusions", disabled=not io_indices, key="io_mode",
                    on_change=exclusive_mode, args=("io_mode", "cloze_mode"))
cloze_mode = st.toggle("Gérer les clozes", disabled=not cloze_indices, key="cloze_mode",
                       on_change=exclusive_mode, args=("cloze_mode", "io_mode"))
active_indices = display_indices
mode_label = None
if io_mode and io_indices:
    active_indices, mode_label = io_indices, "Occlusion"
elif cloze_mode and cloze_indices:
    mode_label = "Cloze"
    missing = [i for i in cloze_indices if not cloze_numbers(fields_for(cards[i])[0])]
    only_missing = st.checkbox(f"Clozes à compléter ({len(missing)})", key="cloze_missing_only")
    active_indices = missing if only_missing else cloze_indices
    if not active_indices:
        st.success("Toutes les cartes Cloze contiennent une suppression valide.")
        active_indices = cloze_indices
if st.session_state[selection_key] not in active_indices:
    st.session_state[selection_key] = active_indices[0]
if mode_label:
    position = active_indices.index(st.session_state[selection_key])
    a, b, c = st.columns([1, 2, 1])
    with a:
        if st.button("← Précédente", disabled=position == 0):
            st.session_state[selection_key] = active_indices[position - 1]
            st.rerun()
    with b:
        st.caption(f"{mode_label} {position + 1} / {len(active_indices)}")
    with c:
        if st.button("Suivante →", disabled=position == len(active_indices) - 1):
            st.session_state[selection_key] = active_indices[position + 1]
            st.rerun()

def persistent_selectbox(label, options, state_key, format_func=str):
    """Preserve the selected value even when Streamlit rebuilds the widget."""
    labels = {value: format_func(value) for value in options}
    signature = hashlib.sha256(repr(list(labels.items())).encode()).hexdigest()[:20]
    widget_key = f"{state_key}_widget_{signature}"
    if st.session_state.get(state_key) not in options:
        st.session_state[state_key] = options[0]
    if st.session_state.get(widget_key) != st.session_state[state_key]:
        st.session_state[widget_key] = st.session_state[state_key]

    def remember_selection():
        value = st.session_state.get(widget_key)
        if value in options:
            st.session_state[state_key] = value

    value = st.selectbox(label, options, index=None, format_func=labels.__getitem__,
                         key=widget_key, on_change=remember_selection)
    return value if value in options else st.session_state[state_key]


index = persistent_selectbox(
    "Choisir une carte",
    active_indices,
    selection_key,
    format_func=lambda i, reviewed=frozenset(validated): (
        f"{'✓ ' if i in reviewed else ''}{i + 1} · "
        f"{'Copie de ' + str(cards[i]['duplicate_of'] + 1) + ' · ' if 'duplicate_of' in cards[i] else ''}"
        f"{' — '.join(cards[i]['context'] + [cards[i]['title']])[:90] or ('[Occlusion sans titre]' if cards[i]['type'] == 'CARTE OCCLUSION' else '[Titre à renseigner]')}"
    ),
)
card = cards[index]
revision = st.session_state.revisions.get(index, 0)
prefix = f"{digest}_{index}_{revision}"
if uploaded.name.lower().endswith(".zip"):
    prefix += "_" + input_id[:12]
if cloze_mode and card["type"] == "CARTE CLOZE":
    st.subheader("Créer et modifier les clozes")
    st.caption("Sélectionne le texte ; les changements sont enregistrés dans le projet en cours.")
    token = f"{input_id}:{index}:{revision}"
    ack_key = f"cloze_ack_{input_id}_{index}"
    ack = st.session_state.get(ack_key)
    event = cloze_editor(card, token, key=f"cloze_editor_{input_id}_{index}", ack=ack)
    if isinstance(event, dict) and isinstance(event.get("event_id"), str) and (
        not ack or event["event_id"] != ack["event_id"]
    ):
        try:
            if event.get("token") != token:
                raise ValueError("Cette carte a changé. Sélectionne à nouveau le texte.")
            updated = apply_cloze_event(card, event, token)
            if updated != card:
                st.session_state.edits[index] = updated
                st.session_state.revisions[index] = revision + 1
                validated.discard(index)
                st.session_state.apkg = None
                st.session_state.bundle = None
                st.session_state.project_payload = None
                if st.session_state.get("cloze_missing_only") and cloze_numbers(fields_for(updated)[0]):
                    st.session_state.pending_duplicate = index
            if event.get("action") == "renumber" and event.get("number") in cloze_numbers(fields_for(updated)[0]):
                st.session_state[f"preview_group_{input_id}_{index}"] = event["number"]
            messages = {"add": "Cloze créée et enregistrée.", "remove": "Cloze supprimée.", "renumber": "Groupe enregistré."}
            message = messages.get(event.get("action"), "Modification enregistrée.")
        except (ValueError, KeyError, TypeError) as error:
            message = "Modification refusée : " + str(error)
        st.session_state[ack_key] = dict(event_id=event["event_id"], message=message)
        st.rerun()
    if not cloze_numbers(fields_for(card)[0]):
        st.warning("Cette carte n’a pas de suppression Cloze valide. Elle reste exclue de l’export.")
    a_copy, b_copy = st.columns(2)
    with a_copy:
        empty_cloze = st.button("Dupliquer sans les clozes", key="duplicate_cloze_empty_" + prefix)
    with b_copy:
        masked_cloze = st.button("Dupliquer avec les clozes", key="duplicate_cloze_masked_" + prefix)
    if empty_cloze or masked_cloze:
        try:
            duplicate = duplicate_cloze(card, with_masks=masked_cloze)
            st.session_state.cards = [*st.session_state.cards, duplicate]
            st.session_state.pending_duplicate = len(cards)
            st.session_state.apkg = None
            st.session_state.bundle = None
            st.session_state.project_payload = None
            st.rerun()
        except (ValueError, TypeError) as error:
            st.error(str(error))
zoom = st.slider("Zoom du PDF original", 1.0, 4.0, 2.0, 0.25)
left, right = st.columns(2)
with left:
    st.subheader("PDF original")
    # Single-page PDFs need no page selector; preserve multi-page navigation.
    if len(card["regions"]) == 1:
        region = 0
    else:
        region = st.selectbox(
            "Page de cette carte",
            range(len(card["regions"])),
            format_func=lambda r: f"Page {card['regions'][r]['page'] + 1}",
            key="region_" + prefix,
        )
    try:
        image = crop(data, card, zoom, region)
        encoded = base64.b64encode(image).decode()
        components.html(
            '<div style="height:600px;overflow:auto"><img alt="Zone du PDF" '
            f'src="data:image/png;base64,{encoded}" style="max-width:none"></div>',
            height=620,
            scrolling=True,
        )
    except Exception as error:
        st.error(f"Aperçu du PDF impossible : {error}")
with right:
    st.subheader("Carte Anki")
    front_content = card["front"]
    back_content = preview_html(render_blocks(card["blocks"]), card["media"])
    if card["type"] == "CARTE CLOZE":
        numbers = sorted(cloze_numbers(fields_for(card)[0]))
        group_key = f"preview_group_{input_id}_{index}"
        if len(numbers) > 1:
            active = persistent_selectbox("Suppression Cloze", numbers, group_key)
        else:
            active = numbers[0] if numbers else 1
            if numbers:
                st.session_state[group_key] = active
        source = preview_html(fields_for(card)[0], card["media"])
        front_content = preview_cloze(source, answer=False, active_number=active)
        back_content = preview_cloze(source, answer=True, active_number=active)
    components.html(
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        '<div style="font:18px/1.5 sans-serif;overflow-wrap:anywhere">'
        '<div style="font-size:13px;color:#666">RECTO</div>'
        '<div style="padding:14px;border:1px solid #bbb;border-radius:9px">'
        + front_content +
        '</div><hr style="margin:20px 0">'
        '<div style="font-size:13px;color:#666">VERSO</div>'
        '<div style="padding:14px;border:1px solid #bbb;border-radius:9px">'
        + back_content + '</div></div>',
        height=620,
        scrolling=True,
    )
if card["type"] == "CARTE OCCLUSION" and card.get("io", {}).get("canvas"):
    st.subheader("Dessiner les zones d’occlusion")
    st.caption(
        "Aucun masque automatique. Dessiner, déplacer ou redimensionner ; utiliser Défiler pour naviguer dans l’image."
    )
    editor_id = f"{input_id}:{index}:{card['io']['canvas']['sha256']}"
    event = occlusion_editor(card, editor_id, key=f"io_{input_id}_{index}")
    try:
        before_editor = fingerprint(card)
        updated, accepted = apply_editor_event(card, event, editor_id)
        if accepted:
            card = updated
            cards[index] = card
            st.session_state.edits[index] = card
            if event["kind"] in ("editing", "commit") or before_editor != fingerprint(
                card
            ):
                validated.discard(index)
                st.session_state.apkg = None
                st.session_state.bundle = None
                st.session_state.project_payload = None
    except (ValueError, KeyError, TypeError) as error:
        validated.discard(index)
        st.session_state.apkg = None
        st.session_state.bundle = None
        st.session_state.project_payload = None
        invalidate(card)
        card["io"]["draft"] = True
        st.session_state.edits[index] = card
        cards[index] = card
        st.error(f"Zones refusées : {error}")
    state = card["io"]
    # Optional per-mask review controls are intentionally not shown.
    if state["draft"]:
        st.warning("Modification en cours : l’export de cette note est désactivé.")
    st.caption("Dupliquer cette image pour apprendre dans les deux sens, sans modifier l’original.")
    copy_empty, copy_masked = st.columns(2)
    with copy_empty:
        empty_clicked = st.button(
            "Dupliquer sans les masques", key="duplicate_empty_" + prefix,
            disabled=state["draft"],
        )
    with copy_masked:
        masked_clicked = st.button(
            "Dupliquer avec les masques", key="duplicate_masks_" + prefix,
            disabled=state["draft"],
        )
    if empty_clicked or masked_clicked:
        duplicate = duplicate_occlusion(card, with_masks=masked_clicked)
        new_index = len(cards)
        st.session_state.cards = [*st.session_state.cards, duplicate]
        st.session_state.pending_duplicate = new_index
        st.session_state.apkg = None
        st.session_state.bundle = None
        st.session_state.project_payload = None
        st.rerun()

with st.expander("Afficher les problèmes potentiels", expanded=False):
    for warning in card["warnings"]:
        st.warning(warning)

with st.expander("Corriger le titre, le texte et les retraits", expanded=False):
    st.caption(
        "Pas de HTML : chaque ligne reste à sa place. Un retrait est mesuré en points PDF. "
        "Les images restent dans l’ordre des lignes. Les changements annulent la validation. "
        "Indices : H_[2]O ; exposants : 10^[−9]. Ces balises sont affichées comme de vrais indices/exposants dans Anki."
    )
    with st.form("editor_" + prefix):
        title = st.text_area("Titre exact", value=title_notation(card), key="title_" + prefix)
        context = st.text_area(
            "Sections parentes confirmées (une par ligne)",
            value="\n".join(context_notation(card)),
            key="context_" + prefix,
        )
        restore_title = st.checkbox(
            "Replacer aussi le titre source au début du verso",
            key="restore_" + prefix,
            disabled=card.get("source_title_restored", False),
        )
        # An empty Basic/Cloze back has no rows to edit; offer a dedicated field.
        empty_back = (
            card["type"] in ("CARTE", "CARTE CLOZE")
            and not any(
                block["kind"] == "text" and block.get("text", "").strip()
                or block["kind"] == "image"
                for block in card["blocks"]
            )
        )
        new_back = (
            st.text_area(
                "Texte du verso (une ligne par paragraphe)",
                key="new_back_" + prefix,
                height=180,
                placeholder="Écris ici le contenu du verso…",
            )
            if empty_back else ""
        )
        rows = [
            {
                "Élément": "Image" if b["kind"] == "image" else "Texte",
                "Texte": block_notation(b) if b["kind"] == "text" else "",
                "Retrait": float(b.get("indent", 0)),
                "Puce": bool(b.get("bullet", False)),
                "Média": b.get("media_name", ""),
            }
            for b in card["blocks"]
        ]
        edited = (
            st.data_editor(
                rows,
                num_rows="fixed",
                hide_index=True,
                disabled=["Élément", "Média"],
                use_container_width=True,
                key="rows_" + prefix,
                column_config={
                    "Retrait": st.column_config.NumberColumn(
                        min_value=0, max_value=10000, step=1
                    )
                },
            )
            if rows
            else []
        )
        st.caption(
            "Cloze : écrire {{c1::mot à masquer}}, {{c2::autre mot}} dans le titre ou le texte. "
            "Aucune suppression n’est inventée depuis le simple marqueur CARTE CLOZE."
        )
        saved = st.form_submit_button("Enregistrer les corrections")
    if saved:
        try:
            if not title.strip() and card["type"] != "CARTE OCCLUSION":
                raise ValueError("Renseignez un titre.")
            updated = copy.deepcopy(card)
            updated.update(
                title=card["title"] if title == title_notation(card) else title,
                context=card["context"] if context == "\n".join(context_notation(card)) else [line for line in context.splitlines() if line.strip()],
            )
            updated["title_html"] = (
                card.get("title_html", render_notation(title))
                if title == title_notation(card)
                else render_notation(title)
            )
            updated["front"] = render_context(updated) + updated["title_html"]
            for block, row in zip(updated["blocks"], edited):
                block["indent"] = float(row["Retrait"])
                if block["kind"] == "text":
                    if (row["Texte"] or "") != block_notation(block):
                        block["text"] = row["Texte"] or ""
                    block["bullet"] = bool(row["Puce"])
                    if block["bullet"] and not block.get("bullet_text"):
                        block["bullet_text"] = "•"
            if empty_back and new_back.strip():
                updated["blocks"].extend(
                    {
                        "kind": "text",
                        "text": line,
                        "indent": 0.0,
                        "bullet": False,
                        "level": 0,
                    }
                    for line in new_back.splitlines()
                    if line.strip()
                )
            if restore_title:
                move_source_title(updated)
            updated["levels"] = update_edited_levels(updated["blocks"])
            updated["back"] = render_blocks(updated["blocks"])
            if updated.get("io"):
                invalidate(updated)
            if (
                updated.get("proposed_deletion")
                and "{{c1::" + updated["proposed_deletion"] + "}}"
                not in updated["back"]
            ):
                updated["warnings"] = [
                    w
                    for w in updated["warnings"]
                    if not w.startswith("Cible Cloze proposée")
                ]
                updated.pop("proposed_deletion", None)
            st.session_state.edits[index] = updated
            st.session_state.revisions[index] = revision + 1
            validated.discard(index)
            st.session_state.apkg = None
            st.session_state.bundle = None
            st.session_state.project_payload = None
            st.rerun()
        except (ValueError, TypeError) as error:
            st.error(str(error))

# Manual fidelity verification UI intentionally hidden.
# Preserve existing validated state and export/occlusion safety checks.
current_issue = export_reason(card)
if current_issue:
    st.info(current_issue)
# Rebuild on each validation change so old downloads cannot expose stale selections.
plan = export_plan(cards, validated)
selection = (tuple(plan["included"]), tuple(sorted(validated)))
if st.session_state.get("export_selection") != selection:
    st.session_state.apkg = None
    st.session_state.bundle = None
    st.session_state.project_payload = None
    st.session_state.export_selection = selection
# The optional verification counter is intentionally hidden from the UI.
st.subheader("Exporter vers Anki")
st.write(
    f"**{plan['notes']} notes incluses → {plan['cards']} cartes Anki**"
)
if plan["excluded"]:
    excluded_numbers = ", ".join(str(e["index"] + 1) for e in plan["excluded"])
    st.error(
        f"### ⚠️ {len(plan['excluded'])} note(s) EXCLUE(S) DE L’EXPORT !\n\n"
        f"**Cartes concernées : {excluded_numbers}.**\n\n"
        "Ces notes ne seront pas importées dans Anki."
    )
if plan["warnings"]:
    st.warning(
        "Export avec avertissements : les contrôles automatiques ne garantissent pas la fidélité sémantique. Consultez le tableau de correction."
    )
if plan["excluded"] or plan["warnings"]:
    with st.expander("Afficher le tableau des problèmes potentiels", expanded=bool(plan["excluded"])):
        st.dataframe(
        [
            {
                "Carte": e["index"] + 1,
                "Type": e["type"],
                "Statut": e["status"],
                "Motif": e["reason"],
            }
            for e in [
                dict(e, status="Exclue : correction nécessaire")
                for e in plan["excluded"]
            ]
            + [
                dict(
                    w,
                    type=cards[w["index"]]["type"],
                    status="Exportée avec avertissement"
                    if w["index"] in plan["included"]
                    else "Avertissement sur carte exclue",
                )
                for w in plan["warnings"]
            ]
        ],
        hide_index=True,
        use_container_width=True,
    )
st.caption(
    "Les Basic et Cloze compatibles sont exportables immédiatement, sans validation individuelle. Les anomalies bloquantes sont exclues et signalées ; les autres sont exportées avec avertissements. "
    "Une note Cloze ou Occlusion peut produire plusieurs cartes. Les zones dessinées et terminées sont exportées au format natif ; leur revue reste facultative. Les sources restent inchangées."
)
if st.button(
    "Exporter toutes les cartes en .apkg"
    if not plan["excluded"]
    else f"Exporter les cartes valides en .apkg ({len(plan['excluded'])} exclues)",
    disabled=not plan["included"],
):
    try:
        payload, report = build_apkg(
            cards, validated, st.session_state.document_name, digest
        )
        st.session_state.apkg = payload
        st.success(
            f"Archive vérifiée : {report['notes']} notes, {report['cards']} cartes et médias contrôlés."
        )
    except Exception as error:
        st.error(f"Export impossible : {error}")
def share_anki_package(payload):
    """Offer the native share sheet without navigating away from Deckly."""
    encoded = base64.b64encode(payload).decode("ascii")
    markup = """
    <!doctype html>
    <html lang="fr"><head><meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <style>
      body { margin: 0; font: 14px system-ui, sans-serif; color: #946F7D; }
      button { background: #AD7189; color: white; border: 0; border-radius: 10px;
        min-height: 44px; padding: 8px 15px; font: 600 15px system-ui, sans-serif;
        cursor: pointer; }
      button:disabled { opacity: .55; cursor: default; }
      #share-status { margin-top: 6px; overflow-wrap: anywhere; }
    </style></head><body>
    <button id="share-anki" type="button" disabled>Ouvrir dans Anki — iPad / iPhone</button>
    <div id="share-status" role="status" aria-live="polite">Préparation du partage…</div>
    <script>
    (() => {
      const button = document.getElementById("share-anki");
      const status = document.getElementById("share-status");
      const encoded = "__DECKLY_APKG_BASE64__";
      let shareNavigator = null;
      let shareData = null;
      const candidates = [];
      // A same-origin Streamlit iframe can use the top-level Web Share API.
      // User activation from the button propagates to ancestor windows.
      try { if (window.parent !== window) candidates.push(window.parent); } catch (_) {}
      candidates.push(window);
      try {
        const parts = [];
        for (let offset = 0; offset < encoded.length; offset += 32768) {
          const raw = atob(encoded.slice(offset, offset + 32768));
          const bytes = new Uint8Array(raw.length);
          for (let i = 0; i < raw.length; i++) bytes[i] = raw.charCodeAt(i);
          parts.push(bytes);
        }
        for (const candidate of candidates) {
          try {
            const nav = candidate.navigator;
            if (typeof nav.share !== "function" || typeof nav.canShare !== "function") continue;
            const file = new candidate.File(parts, "anki_studio.apkg",
              {type: "application/octet-stream"});
            const data = {files: [file]};
            if (nav.canShare(data)) {
              shareNavigator = nav;
              shareData = data;
              break;
            }
          } catch (_) { /* Try the local iframe if parent access is restricted. */ }
        }
      } catch (_) { /* Keep the ordinary download available if preparation fails. */ }
      if (!shareNavigator) {
        status.textContent = "Partage direct indisponible sur cet appareil. Utilise le téléchargement classique.";
        return;
      }
      button.disabled = false;
      status.textContent = "Choisis Anki dans le menu de partage Apple.";
      button.addEventListener("click", async () => {
        button.disabled = true;
        status.textContent = "Ouverture du menu de partage…";
        try {
          // No fetch, server round trip, download or navigation before share:
          // iPadOS requires the original user gesture.
          await shareNavigator.share(shareData);
          status.textContent = "Partage terminé. Tu peux reprendre Deckly.";
        } catch (error) {
          if (error && error.name === "AbortError") {
            status.textContent = "Partage annulé. Tu peux réessayer.";
          } else {
            status.textContent = "Partage refusé (" + (error && error.name || "erreur") +
              "). Utilise le téléchargement classique si nécessaire.";
          }
        } finally {
          button.disabled = false;
        }
      });
      // Some iOS versions suspend the app or leave the share promise pending.
      // Do not permanently disable retry after the app becomes visible again.
      window.addEventListener("pageshow", () => { button.disabled = false; });
      document.addEventListener("visibilitychange", () => {
        if (!document.hidden) button.disabled = false;
      });
    })();
    </script></body></html>
    """
    components.html(markup.replace("__DECKLY_APKG_BASE64__", encoded),
                    height=115, scrolling=False)


if st.session_state.apkg:
    st.download_button(
        "Télécharger le paquet Anki",
        st.session_state.apkg,
        file_name="anki_studio.apkg",
        mime="application/octet-stream",
    )
    share_anki_package(st.session_state.apkg)
if st.button("Préparer le dossier source complet (.zip)"):
    try:
        with st.spinner("Conservation du PDF, des cartes et des médias…"):
            st.session_state.bundle = source_bundle(data, cards, validated)
    except Exception as error:
        st.error(f"Dossier source impossible : {error}")
if st.session_state.bundle:
    st.download_button(
        "Télécharger toutes les sources (ZIP, pas un paquet Anki)",
        st.session_state.bundle,
        file_name="anki_studio_sources.zip",
        mime="application/zip",
    )
st.caption(
    "Le dossier source contient le PDF original, toutes les notes, les images et les zones PDF. "
    "Les zones dessinées sont exportées en notes Image Occlusion natives, éditables dans un client Anki compatible."
)

st.subheader("Conserver et reprendre le projet")
st.caption(
    "Le projet ZIP réimportable conserve le PDF, toutes les cartes, les corrections, les images, les masques et le lot ChatGPT actif. Importez-le en haut de cette page pour reprendre, même sans IA."
)
if st.button("Préparer le projet réimportable (.zip)"):
    try:
        st.session_state.project_payload = save_project(
            data,
            cards,
            validated,
            st.session_state.document_name,
            st.session_state.exchange,
        )
    except (ValueError, TypeError) as error:
        st.error(f"Sauvegarde impossible : {error}")
if st.session_state.project_payload:
    st.download_button(
        "Télécharger le projet réimportable",
        st.session_state.project_payload,
        file_name="anki_studio_projet.zip",
        mime="application/zip",
    )
