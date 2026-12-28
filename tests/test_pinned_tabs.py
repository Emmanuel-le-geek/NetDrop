"""Tests automatisés — Onglets épinglés persistants avec chargement paresseux (lazy-loading).

Vérifie :
1. (a) Épinglage de plusieurs onglets + sauvegarde atomique dans `pinned_tabs.json`
   + rechargement simulé -> restaurés dans le même ordre tout à gauche de la barre d'onglets,
   avec chargement paresseux (`materialized == False` jusqu'au premier clic).
2. (b) Tentative d'épingler un onglet privé -> refusée (`False`), rien n'est écrit dans `pinned_tabs.json`.
3. (c) Désépinglage -> retiré du fichier `pinned_tabs.json` et replacé après les onglets épinglés restants.
4. Résilience : JSON corrompu / schéma invalide -> repart proprement sur `[]` sans crash.
5. Protection anti-fermeture accidentelle (`close_tab` refusé sur un onglet épinglé),
   icône vectorielle `pin`, raccourci `Ctrl+Shift+P` câblé dans `app.py` et `browser_adblock.py`.
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import customtkinter as ctk  # noqa: E402
import browser_adblock as ba  # noqa: E402
import browser_view as bv  # noqa: E402
import ui_icons  # noqa: E402


def test_1_store_atomic_and_corruption_resilience() -> None:
    print("[Test 1] PinnedTabsStore (écriture atomique, filtrage privé, résilience corruption)...")
    with tempfile.TemporaryDirectory(prefix="nd_pin_") as td:
        p = Path(td) / "pinned_tabs.json"
        store = bv.PinnedTabsStore(path=p)
        assert store.load() == []

        # Corruption JSON
        p.write_text("{invalid json!!!", encoding="utf-8")
        assert store.load() == []

        # Mauvais type racine
        p.write_text('{"foo": "bar"}', encoding="utf-8")
        assert store.load() == []

        # Sauvegarde filtre strictement les onglets non épinglés, privés ou sans http(s)
        store.save([
            {"id": "t1", "url": "https://www.youtube.com/", "title": "YouTube", "pinned": True, "private": False},
            {"id": "t2", "url": "https://www.secret.com/", "title": "Secret", "pinned": True, "private": True},
            {"id": "t3", "url": "https://www.normal.com/", "title": "Normal", "pinned": False, "private": False},
            {"id": "t4", "url": "about:blank", "title": "Blank", "pinned": True, "private": False},
            {"id": "t5", "url": "https://www.google.com/", "title": "Google", "pinned": True, "private": False},
        ])
        loaded = store.load()
        assert [x["id"] for x in loaded] == ["t1", "t5"], loaded
        assert [x["url"] for x in loaded] == ["https://www.youtube.com/", "https://www.google.com/"], loaded
    print("  OK")


def test_2_ui_pin_private_refuse_unpin_lazy_reload() -> None:
    print("[Test 2] EmbeddedBrowserFrame (épinglage, refus privé, désépinglage, lazy-load au redémarrage)...")
    with tempfile.TemporaryDirectory(prefix="nd_pin_ui_") as td:
        pin_file = Path(td) / "pinned_tabs.json"
        root = ctk.CTk()
        root.geometry("1100x700")
        try:
            sent_cmds: list[dict] = []
            frame1 = bv.EmbeddedBrowserFrame(
                root,
                on_download_request=lambda _p: None,
                pinned_tabs_path=pin_file,
            )
            frame1.pack(fill="both", expand=True)
            frame1._started = True
            frame1._proc = type("FakeProc", (), {"poll": lambda self: None, "stdin": None})()
            frame1._send_to_proc = lambda _p, payload: sent_cmds.append(payload)  # type: ignore[method-assign]

            # Onglet 1 normal -> Google, Onglet 2 normal -> YouTube, Onglet 3 privé -> Example
            t1 = frame1._active_tab_id
            frame1._tabs[t1]["url"] = "https://www.google.com/"
            frame1._tabs[t1]["title"] = "Google"
            t2 = frame1.new_tab("https://www.youtube.com/", private=False, bypass_debounce=True)
            frame1._tabs[t2]["title"] = "YouTube"
            t3 = frame1.new_tab("https://www.example.com/", private=True, bypass_debounce=True)
            frame1._tabs[t3]["title"] = "Privé"

            # (b) Tenter d'épingler l'onglet privé -> REFUSÉ, rien écrit sur disque
            assert frame1.pin_tab(t3) is False
            assert frame1._tabs[t3]["pinned"] is False
            assert not pin_file.exists() or json.loads(pin_file.read_text(encoding="utf-8")) == []

            # (a) Épingler t2 puis t1 -> ordre conservé tout à gauche avant t3
            assert frame1.pin_tab(t2) is True
            assert frame1.pin_tab(t1) is True
            assert frame1._tab_order[0] == t2 and frame1._tab_order[1] == t1 and frame1._tab_order[2] == t3

            # Fermer un onglet épinglé est refusé
            frame1.close_tab(t2)
            assert t2 in frame1._tabs

            saved_data = json.loads(pin_file.read_text(encoding="utf-8"))
            assert [x["url"] for x in saved_data] == ["https://www.youtube.com/", "https://www.google.com/"], saved_data
            assert all(x["url"] != "https://www.example.com/" for x in saved_data)

            # Simuler redémarrage de NetDrop -> rechargement dans un nouveau EmbeddedBrowserFrame
            frame1.destroy()
            sent_cmds2: list[dict] = []
            frame2 = bv.EmbeddedBrowserFrame(
                root,
                on_download_request=lambda _p: None,
                pinned_tabs_path=pin_file,
            )
            frame2.pack(fill="both", expand=True)
            assert len(frame2._tab_order) == 3, frame2._tab_order
            p0, p1, n0 = frame2._tab_order
            assert frame2._tabs[p0]["pinned"] is True and frame2._tabs[p0]["url"] == "https://www.youtube.com/"
            assert frame2._tabs[p1]["pinned"] is True and frame2._tabs[p1]["url"] == "https://www.google.com/"
            assert frame2._tabs[n0]["pinned"] is False
            # Lazy-loading : aucun onglet épinglé n'est matérialisé avant le premier clic
            assert frame2._tabs[p0]["materialized"] is False
            assert frame2._tabs[p1]["materialized"] is False

            # Simuler le premier clic sur le 1er onglet épinglé -> déclenche create_tab paresseux
            frame2._started = True
            frame2._proc = type("FakeProc", (), {"poll": lambda self: None, "stdin": None})()
            frame2._send_to_proc = lambda _p, payload: sent_cmds2.append(payload)  # type: ignore[method-assign]
            frame2.switch_tab(p0)
            assert frame2._tabs[p0]["materialized"] is True
            assert frame2._tabs[p1]["materialized"] is False
            assert any(c.get("cmd") == "create_tab" and c.get("tab_id") == p0 for c in sent_cmds2), sent_cmds2

            # (c) Désépingler p0 -> retiré de pinned_tabs.json et déplacé après p1
            assert frame2.unpin_tab(p0) is True
            assert frame2._tabs[p0]["pinned"] is False
            assert frame2._tab_order[0] == p1, frame2._tab_order
            saved_after = json.loads(pin_file.read_text(encoding="utf-8"))
            assert [x["url"] for x in saved_after] == ["https://www.google.com/"], saved_after

            frame2.destroy()
        finally:
            try:
                root.destroy()
            except Exception:
                pass
    print("  OK")


def test_3_icon_and_shortcut_wiring() -> None:
    print("[Test 3] Icône vectorielle 'pin' & raccourci Ctrl+Shift+P...")
    pil_pin = ui_icons.get_pil_icon("pin", size=16)
    assert pil_pin.size == (16, 16)
    app_src = (ROOT / "app.py").read_text(encoding="utf-8")
    assert '("<Control-P>", "p", True)' in app_src
    assert 'k === "p" && shiftFlag' in ba.DOCUMENT_START_SHIELD_JS
    print("  OK")


if __name__ == "__main__":
    test_1_store_atomic_and_corruption_resilience()
    test_2_ui_pin_private_refuse_unpin_lazy_reload()
    test_3_icon_and_shortcut_wiring()
    print("\nALL PINNED TABS TESTS PASSED!")
