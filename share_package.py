"""Memory-bounded Apple share UI for already verified Anki packages."""

import json

import streamlit as st
import streamlit.components.v1 as components


def share_anki_package(payload):
    """Reuse the binary download URL; never put the entire archive in an iframe."""
    from streamlit import runtime

    try:
        # Same storage, MIME and filename as download_button: Streamlit deduplicates
        # by content. This URL is registered for the current session on each run.
        if not runtime.exists():
            return
        url = runtime.get_instance().media_file_mgr.add(
            payload, "application/octet-stream", "deckly-anki-share",
            file_name="anki_studio.apkg", is_for_static_download=True,
        )
    except Exception:
        # A future Streamlit version may change its media API. Classic download
        # remains available, even if the optional Apple share feature cannot load.
        st.caption("Partage direct indisponible. Utilise le téléchargement classique.")
        return
    manual_prepare = len(payload) > 16 * 1024 * 1024
    markup = r"""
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
      const mediaPath = __DECKLY_APKG_URL__;
      const manualPrepare = __DECKLY_MANUAL_PREPARE__;
      let shareNavigator = null;
      let shareData = null;
      const candidates = [];
      // A same-origin Streamlit iframe can use the top-level Web Share API.
      // User activation from the button propagates to ancestor windows.
      try { if (window.parent !== window) candidates.push(window.parent); } catch (_) {}
      candidates.push(window);
      async function prepare() {
        button.disabled = true;
        status.textContent = "Préparation du partage…";
        try {
          // Fetch the same verified file over HTTP, not via a huge WebSocket
          // message. Blob avoids a second JS array/base64 copy.
          const pageURL = new URL(window.parent.location.href);
          const base = pageURL.origin + pageURL.pathname.replace(/\/?$/, "/");
          // Streamlit returns /media/... without the configured baseUrlPath.
          const url = new URL(mediaPath.replace(/^\//, ""), base);
          const response = await fetch(url, {credentials: "same-origin", cache: "no-store"});
          if (!response.ok) throw new Error("HTTP " + response.status);
          const blob = await response.blob();
          if (!blob.size) throw new Error("Empty package");
          for (const candidate of candidates) {
            try {
              const nav = candidate.navigator;
              if (typeof nav.share !== "function" || typeof nav.canShare !== "function") continue;
              const file = new candidate.File([blob], "anki_studio.apkg",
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
          status.textContent = "Partage direct indisponible. Utilise le téléchargement classique.";
          return;
        }
        button.textContent = "Ouvrir dans Anki — iPad / iPhone";
        button.disabled = false;
        status.textContent = "Choisis Anki dans le menu de partage Apple.";
      }
      if (!candidates.some(candidate => {
        try { return typeof candidate.navigator.share === "function" &&
          typeof candidate.navigator.canShare === "function"; } catch (_) { return false; }
      })) {
        status.textContent = "Partage direct indisponible. Utilise le téléchargement classique.";
        return;
      }
      if (manualPrepare) {
        // Don't automatically download a 100+ MiB file merely to show a button.
        button.textContent = "Préparer le partage Apple";
        button.disabled = false;
        status.textContent = "Paquet volumineux : télécharge-le ou prépare le partage.";
        button.addEventListener("click", () => { if (!shareData) prepare(); }, {once: true});
      } else {
        prepare();
      }
      button.addEventListener("click", async () => {
        if (!shareData) return;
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
      window.addEventListener("pageshow", () => { if (shareData) button.disabled = false; });
      document.addEventListener("visibilitychange", () => {
        if (!document.hidden && shareData) button.disabled = false;
      });
    })();
    </script></body></html>
    """
    components.html(
        markup.replace("__DECKLY_APKG_URL__", json.dumps(url))
        .replace("__DECKLY_MANUAL_PREPARE__", json.dumps(manual_prepare)),
        height=115, scrolling=False,
    )

