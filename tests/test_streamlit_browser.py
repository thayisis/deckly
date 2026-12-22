"""Actual Streamlit component bridge and native download, with local synthetic PDF."""

from pathlib import Path
import shutil
import re
import socket
import subprocess
import sys
import time
import zipfile
from urllib.request import urlopen

import pymupdf as fitz
import pytest


@pytest.fixture
def local_app(tmp_path):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    log = (tmp_path / "streamlit.log").open("w")
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "streamlit",
            "run",
            "app.py",
            "--server.headless=true",
            "--server.address=127.0.0.1",
            f"--server.port={port}",
            "--browser.gatherUsageStats=false",
        ],
        cwd=Path(__file__).resolve().parents[1],
        stdout=log,
        stderr=subprocess.STDOUT,
    )
    url = f"http://127.0.0.1:{port}"
    try:
        for _ in range(150):
            if process.poll() is not None:
                raise RuntimeError((tmp_path / "streamlit.log").read_text())
            try:
                with urlopen(url + "/_stcore/health", timeout=0.3) as response:
                    if response.read() == b"ok":
                        break
            except OSError:
                time.sleep(0.1)
        else:
            raise RuntimeError("Streamlit startup timeout")
        yield url
    finally:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)
        log.close()


def test_draw_review_download_and_invalidate_in_actual_streamlit(local_app, tmp_path):
    from playwright.sync_api import sync_playwright, expect

    executable = shutil.which("chromium")
    with sync_playwright() as pw:
        executable = executable or pw.chromium.executable_path
        if not Path(executable).exists():
            pytest.skip("Chromium unavailable")
        browser = pw.chromium.launch(
            executable_path=executable,
            headless=True,
            args=["--no-sandbox", "--disable-dev-shm-usage"],
        )
        try:
            page = browser.new_page(viewport={"width": 1100, "height": 1000})
            # Simulate the OS share API; real iPadOS share-sheet behavior is device-specific.
            page.add_init_script("""() => {
                Object.defineProperty(navigator, "canShare", {configurable: true,
                    value: data => data.files?.length === 1 && data.files[0].name.endsWith(".apkg")});
                Object.defineProperty(navigator, "share", {configurable: true,
                    value: async data => {
                        const file = data.files[0];
                        const bytes = new Uint8Array(await file.arrayBuffer());
                        let binary = "";
                        for (let i = 0; i < bytes.length; i++) binary += String.fromCharCode(bytes[i]);
                        window.top.decklyShared = {name: file.name, type: file.type,
                            data: btoa(binary)};
                    }});
            }""")
            doc = fitz.open()
            source = doc.new_page()
            source.insert_text((40, 40), "CARTE OCCLUSION")
            pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 600, 400), False)
            pix.clear_with(200)
            source.insert_image(fitz.Rect(50, 80, 350, 280), pixmap=pix)
            source.insert_text((40, 310), "CARTE OCCLUSION")
            source.insert_image(fitz.Rect(50, 350, 350, 550), pixmap=pix)
            path = tmp_path / "synthetic.pdf"
            path.write_bytes(doc.tobytes())
            page.goto(local_app)
            page.locator("input[type=file]").set_input_files(path)
            frame = page.frame_locator('iframe[title*="anki_occlusion_editor"]')
            frame.locator("body[data-ready=true]").wait_for(timeout=20000)
            assert frame.locator("svg rect").count() == 0
            button = page.get_by_role(
                "button", name=re.compile(r"^Exporter (?:toutes les cartes|les cartes valides) en \.apkg")
            )
            expect(button).to_be_disabled()
            frame.locator("#overlay").scroll_into_view_if_needed()
            box = frame.locator("#overlay").bounding_box()
            page.mouse.move(
                box["x"] + 0.1 * box["width"], box["y"] + 0.1 * box["height"]
            )
            page.mouse.down()
            page.mouse.move(
                box["x"] + 0.4 * box["width"], box["y"] + 0.4 * box["height"], steps=8
            )
            page.mouse.up()
            # Finished occlusion masks are immediately exportable; review is optional.
            expect(button).to_be_enabled(timeout=15000)
            frame.locator("#question").click()
            button.click()
            page.get_by_text(
                "Archive vérifiée : 1 notes, 1 cartes et médias contrôlés.", exact=True
            ).wait_for(timeout=30000)
            link = page.get_by_role(
                "button", name="Télécharger le paquet Anki", exact=True
            )
            expect(link).to_be_visible()
            with page.expect_download() as downloaded:
                link.click()
            downloaded.value.save_as(tmp_path / "download.apkg")
            assert (tmp_path / "download.apkg").read_bytes()[:2] == b"PK"
            # Share the exact verified archive, not a URL or regenerated package.
            import base64
            share_button = page.frame_locator('iframe[srcdoc*="share-anki"]').locator("#share-anki")
            expect(share_button).to_be_enabled(timeout=15000)
            original_url = page.url
            share_button.click()
            page.wait_for_function("() => !!window.decklyShared")
            shared = page.evaluate("window.decklyShared")
            assert shared["name"] == "anki_studio.apkg"
            assert shared["type"] == "application/octet-stream"
            assert base64.b64decode(shared["data"]) == (tmp_path / "download.apkg").read_bytes()
            assert page.url == original_url
            expect(link).to_be_visible()
            with zipfile.ZipFile(tmp_path / "download.apkg") as archive:
                assert archive.testzip() is None

            # Switching notes recreates the frame but must preserve saved masks;
            # an unedited second note must still start completely blank.
            page.get_by_role("combobox").first.click()
            page.get_by_role("combobox").first.press("ArrowDown")
            page.get_by_role("combobox").first.press("Enter")
            # Streamlit briefly retains the outgoing iframe during a rerun.
            # Wait for one settled frame with the expected note's mask count.
            page.wait_for_function("""() => {
                const frames = document.querySelectorAll('iframe[title*="anki_occlusion_editor"]');
                if (frames.length !== 1) return false;
                const doc = frames[0].contentDocument;
                return doc?.querySelector('body[data-ready=true]') &&
                    doc.querySelectorAll('svg rect[data-mask]').length === 0;
            }""")
            expect(frame.locator("svg rect")).to_have_count(0)
            page.get_by_role("combobox").first.click()
            page.get_by_role("combobox").first.press("ArrowUp")
            page.get_by_role("combobox").first.press("Enter")
            page.wait_for_function("""() => {
                const frames = document.querySelectorAll('iframe[title*="anki_occlusion_editor"]');
                if (frames.length !== 1) return false;
                const doc = frames[0].contentDocument;
                return doc?.querySelector('body[data-ready=true]') &&
                    doc.querySelectorAll('svg rect[data-mask]').length === 1;
            }""")
            expect(frame.locator("svg rect[data-mask]").first).to_be_attached()
            # Any new geometry must disable export and remove the old download.
            frame.locator("#draw").click()
            frame.locator("#overlay").scroll_into_view_if_needed()
            box = frame.locator("#overlay").bounding_box()
            page.mouse.move(
                box["x"] + 0.55 * box["width"], box["y"] + 0.1 * box["height"]
            )
            page.mouse.down()
            page.mouse.move(
                box["x"] + 0.8 * box["width"], box["y"] + 0.35 * box["height"], steps=8
            )
            # While dragging, the previous completed mask remains exportable.
            # Only pointerup commits the new geometry and invalidates the download.
            expect(button).to_be_enabled(timeout=15000)
            page.mouse.up()
            expect(button).to_be_enabled(timeout=15000)
            expect(link).to_have_count(0)
            # The component must not grow on every height/resize acknowledgement.
            height = page.locator(
                'iframe[title*="anki_occlusion_editor"]'
            ).bounding_box()["height"]
            assert 440 < height < 1100
            page.on("dialog", lambda dialog: dialog.accept())
            frame.locator("#clear").click()
            expect(frame.locator("svg rect")).to_have_count(0)
            expect(button).to_be_disabled()
        finally:
            browser.close()



def test_cloze_touch_create_scroll_renumber_remove(local_app, tmp_path):
    """Touch interaction through the real iframe and Python component bridge."""
    from playwright.sync_api import sync_playwright, expect

    with sync_playwright() as pw:
        executable = shutil.which("chromium") or pw.chromium.executable_path
        if not Path(executable).exists():
            pytest.skip("Chromium unavailable")
        browser = pw.chromium.launch(executable_path=executable, headless=True,
                                      args=["--no-sandbox", "--disable-dev-shm-usage"])
        try:
            page = browser.new_page(viewport={"width": 950, "height": 1100},
                                    has_touch=True, is_mobile=True)
            doc = fitz.open()
            source = doc.new_page()
            source.insert_text((40, 40), "CARTE CLOZE")
            source.insert_text((40, 70), "Une autre phrase.")
            source.insert_text((40, 130), "CARTE CLOZE")
            source.insert_text((40, 160), "La vitesse de propagation change.")
            path = tmp_path / "cloze.pdf"
            path.write_bytes(doc.tobytes())
            page.goto(local_app)
            page.locator("input[type=file]").set_input_files(path)
            page.get_by_text("Gérer les clozes", exact=True).click()
            expect(page.get_by_text("Cloze 1 / 2", exact=True)).to_be_visible(timeout=20000)
            page.get_by_role("button", name="Suivante →", exact=True).click()
            expect(page.get_by_text("Cloze 2 / 2", exact=True)).to_be_visible(timeout=20000)
            frame = page.frame_locator('iframe[title*="deckly_cloze_editor"]')
            frame.locator("body[data-ready=true]").wait_for(timeout=20000)
            words = frame.locator("#plain .word")
            expect(words.filter(has_text="vitesse")).to_have_count(1)
            word = words.filter(has_text="vitesse")
            frame.locator("#pan").tap()
            word.tap()
            expect(frame.locator("#selection")).to_have_text("Aucune sélection.")
            expect(frame.locator("#add")).to_be_disabled()
            frame.locator("#tap").tap()
            word.tap()
            expect(frame.locator("#selection")).to_have_text("Sélection : vitesse")
            frame.locator("#add").tap()
            expect(frame.locator("#masks")).to_contain_text("C1 — vitesse", timeout=20000)
            expect(frame.locator("#status")).to_contain_text("Cloze créée", timeout=20000)
            expect(page.get_by_text("Cloze 2 / 2", exact=True)).to_be_visible()
            export = page.get_by_role("button", name=re.compile(r"^Exporter (?:toutes les cartes|les cartes valides) en \.apkg"))
            expect(export).to_be_enabled()
            frame.locator("#masks input").fill("2")
            frame.get_by_role("button", name="Changer le groupe").tap()
            expect(frame.locator("#masks")).to_contain_text("C2 — vitesse", timeout=20000)
            expect(frame.locator("#status")).to_contain_text("Groupe enregistré", timeout=20000)
            expect(page.get_by_text("Cloze 2 / 2", exact=True)).to_be_visible()
            page.get_by_role("button", name="← Précédente", exact=True).click()
            expect(page.get_by_text("Cloze 1 / 2", exact=True)).to_be_visible()
            expect(frame.locator("#plain .word").filter(has_text="autre")).to_have_count(1)
            page.get_by_role("button", name="Suivante →", exact=True).click()
            expect(page.get_by_text("Cloze 2 / 2", exact=True)).to_be_visible()
            expect(frame.locator("#masks")).to_contain_text("C2 — vitesse", timeout=20000)
            frame.get_by_role("button", name="Supprimer", exact=True).tap()
            expect(frame.locator("#masks")).to_contain_text("Aucune cloze", timeout=20000)
            expect(page.get_by_text("Cloze 2 / 2", exact=True)).to_be_visible()
            expect(export).to_be_disabled()
        finally:
            browser.close()
