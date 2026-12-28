"""Tests complets du pipeline de publication GitHub Releases & auto-updaters NetDrop.

Vérifie :
1. Validation YAML des workflows `.github/workflows/*.yml` et absence totale d'upload portable PC (`NetDrop.exe`, `*portable*`, `dist/NetDrop/*`).
2. `scripts/release_assets_guard.py` : whitelist stricte, rejet portable, carry-over, notes UTF-8 idempotentes & backslashes préservés.
3. Fallback multi-releases de `app.fetch_latest_release` (Windows & macOS) sans jamais accepter `NetDrop.exe`.
4. Fallback multi-releases de `web-mobile/app.js` (`checkForUpdates` / `resolveLatestApkRelease`) via Node.js.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import release_assets_guard as guard  # noqa: E402


def test_1_workflows_yaml_and_no_portable_upload() -> None:
    print("[Test 1] Validation YAML des workflows & interdiction stricte d'upload portable PC...")
    wf_dir = ROOT / ".github" / "workflows"
    wf_files = sorted(wf_dir.glob("*.yml"))
    assert {f.name for f in wf_files} >= {"release.yml", "build-android.yml", "build-macos.yml"}

    try:
        import yaml  # type: ignore[import-untyped]
    except ImportError:
        yaml = None

    for wf in wf_files:
        raw = wf.read_text(encoding="utf-8")
        if yaml is not None:
            parsed = yaml.safe_load(raw)
            assert isinstance(parsed, dict) and "jobs" in parsed and isinstance(parsed["jobs"], dict), wf.name
            # Note: PyYAML 1.1 converts unquoted 'on' key to boolean True
            assert ("on" in parsed or True in parsed), wf.name
        # Aucun passage inline de --notes (doit utiliser --notes-file)
        assert not re.search(r"gh release (create|edit)[^\n]*--notes(\s|=)", raw), f"--notes inline trouvé dans {wf.name}"
        # Vérifier qu'aucun gh release upload n'envoie la version portable PC
        for line in raw.splitlines():
            if "gh release upload" in line:
                low = line.lower()
                assert "portable" not in low, f"Upload portable interdit dans {wf.name}: {line}"
                assert not re.search(r"\bnetdrop\.exe\b", low), f"Upload NetDrop.exe interdit dans {wf.name}: {line}"
                assert "dist/netdrop/" not in low and "dist\\netdrop\\" not in low, f"Upload dist/NetDrop interdit dans {wf.name}: {line}"
                assert ".zip" not in low, f"Upload .zip interdit dans {wf.name}: {line}"

    # Seul release.yml se déclenche automatiquement sur push de tags v*
    rel_src = (wf_dir / "release.yml").read_text(encoding="utf-8")
    and_src = (wf_dir / "build-android.yml").read_text(encoding="utf-8")
    mac_src = (wf_dir / "build-macos.yml").read_text(encoding="utf-8")
    assert 'tags:' in rel_src and '"v*"' in rel_src
    assert 'tags:' not in and_src, "build-android.yml ne doit plus dupliquer le trigger tag v*"
    assert 'tags:' not in mac_src, "build-macos.yml ne doit plus dupliquer le trigger tag v*"
    assert "release_assets_guard.py carry-over" in rel_src
    assert "release_assets_guard.py carry-over" in and_src
    assert "release_assets_guard.py carry-over" in mac_src
    assert "release_assets_guard.py validate dist\\NetDrop_Setup.exe" in rel_src
    assert "release_assets_guard.py validate NetDrop.apk" in rel_src
    assert "release_assets_guard.py validate \"${{ matrix.dmg_name }}\"" in rel_src

    # publish_release.ps1 : --onedir local, --notes-file UTF-8, whitelist Setup uniquement, carry-over
    ps_src = (ROOT / "publish_release.ps1").read_text(encoding="utf-8")
    assert r"dist\NetDrop\NetDrop.exe" in ps_src
    assert r"dist\NetDrop_Setup.exe" in ps_src
    assert "--notes-file" in ps_src
    assert not re.search(r"gh release (create|edit)[^\n]*--notes(\s|=)", ps_src)
    assert "release_assets_guard.py" in ps_src and "carry-over" in ps_src
    for line in ps_src.splitlines():
        if "gh release upload" in line:
            assert "$SetupPath" in line
            assert not re.search(r"\bNetDrop\.exe\b", line, re.IGNORECASE)
    print("  OK")


def test_2_guard_whitelist_and_carry_over() -> None:
    print("[Test 2] Garde-fou whitelist, rejet portable, carry-over & notes UTF-8...")
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        for ok_name in guard.ALLOWED_ASSETS:
            f = d / ok_name
            f.write_bytes(b"OKDATA")
            assert guard.validate_asset_path(f) == f

        bad_cases = [
            d / "NetDrop.exe",
            d / "dist" / "NetDrop" / "NetDrop.exe",
            d / "dist" / "NetDrop" / "NetDrop_Setup.exe",
            d / "NetDrop-portable.zip",
            d / "netdrop_win64.zip",
            d / "random.exe",
            d / "netdrop_setup.exe",  # mauvaise casse
        ]
        for bad in bad_cases:
            bad.parent.mkdir(parents=True, exist_ok=True)
            bad.write_bytes(b"BAD")
            try:
                guard.validate_asset_path(bad)
            except ValueError:
                pass
            else:
                raise AssertionError(f"Aurait dû être refusé : {bad}")

        # Carry-over : ignore draft/prerelease et la release cible
        releases: list[dict[str, Any]] = [
            {"tag_name": "v2.10.0", "draft": False, "prerelease": False, "assets": [{"name": "NetDrop.apk"}]},
            {"tag_name": "v2.9.10-rc1", "draft": False, "prerelease": True, "assets": [{"name": "NetDrop_Setup.exe"}]},
            {"tag_name": "v2.9.9", "draft": False, "prerelease": False, "assets": [
                {"name": "NetDrop.apk"},
                {"name": "NetDrop-macOS-arm64.dmg"},
                {"name": "NetDrop-macOS-x86_64.dmg"},
            ]},
            {"tag_name": "v2.9.8", "draft": False, "prerelease": False, "assets": [
                {"name": "NetDrop_Setup.exe"},
            ]},
        ]
        sources = guard.find_carry_over_sources("v2.10.0", ["NetDrop.apk"], releases)
        assert sources["NetDrop-macOS-arm64.dmg"][0] == "v2.9.9"
        assert sources["NetDrop-macOS-x86_64.dmg"][0] == "v2.9.9"
        assert sources["NetDrop_Setup.exe"][0] == "v2.9.8"
        assert "NetDrop.apk" not in sources

        # Notes UTF-8 + préservation exacte des backslashes + idempotence
        raw_notes = "## NetDrop v2.10.0\n- Serveur: `\\netdrop-signaling`\n- Erreur: `\\traffic_active_elsewhere`"
        notes_path = d / "notes.md"
        guard.write_utf8_notes(notes_path, raw_notes)
        read_back = notes_path.read_text(encoding="utf-8")
        assert "\\netdrop-signaling" in read_back and "\\traffic_active_elsewhere" in read_back
        assert not notes_path.read_bytes().startswith(b"\xef\xbb\xbf"), "Pas de BOM UTF-8"

        merged1 = guard.merge_carry_over_notes(read_back, [("NetDrop-macOS-arm64.dmg", "v2.9.9")])
        merged2 = guard.merge_carry_over_notes(merged1, [("NetDrop-macOS-arm64.dmg", "v2.9.9")])
        assert merged1 == merged2
        assert merged1.count(guard.CARRY_OVER_START_MARKER) == 1
        assert "NetDrop-macOS-arm64.dmg" in merged1 and "v2.9.9" in merged1
    print("  OK")


def test_3_pc_updater_multi_release_fallback() -> None:
    print("[Test 3] Auto-updater PC : fallback multi-releases & rejet NetDrop.exe...")
    import app

    latest_apk_only = {
        "tag_name": "v2.11.0",
        "html_url": "https://github.com/Emmanuel-le-geek/NetDrop/releases/tag/v2.11.0",
        "assets": [
            {"name": "NetDrop.apk", "browser_download_url": "https://example/NetDrop.apk", "size": 100},
            {"name": "NetDrop.exe", "browser_download_url": "https://example/NetDrop.exe", "size": 200},
        ],
    }
    releases_list = [
        latest_apk_only,
        {
            "tag_name": "v2.10.5-beta",
            "draft": False,
            "prerelease": True,
            "html_url": "https://example/v2.10.5-beta",
            "assets": [{"name": "NetDrop_Setup.exe", "browser_download_url": "https://example/beta.exe", "size": 300}],
        },
        {
            "tag_name": "v2.10.0",
            "draft": False,
            "prerelease": False,
            "html_url": "https://github.com/Emmanuel-le-geek/NetDrop/releases/tag/v2.10.0",
            "assets": [{"name": "NetDrop_Setup.exe", "browser_download_url": "https://example/NetDrop_Setup.exe", "size": 500}],
        },
    ]

    def _fake_fetch(url: str, timeout: float = 8.0) -> Any:
        if "releases/latest" in url:
            return latest_apk_only
        return releases_list

    with patch.object(app, "get_expected_update_asset_name", return_value="NetDrop_Setup.exe"), patch.object(
        app, "_fetch_github_json", side_effect=_fake_fetch
    ):
        info = app.fetch_latest_release()
        assert info["tag_name"] == "v2.10.0", info
        assert info["asset_name"] == "NetDrop_Setup.exe"
        assert info["download_url"] == "https://example/NetDrop_Setup.exe"
        assert info["has_setup_asset"] is True
    print("  OK")


def test_4_android_updater_multi_release_fallback() -> None:
    print("[Test 4] Auto-updater Android JS : fallback multi-releases...")
    js_src = (ROOT / "web-mobile" / "app.js").read_text(encoding="utf-8")
    assert "GITHUB_RELEASES_LIST_API" in js_src
    assert "resolveLatestApkRelease" in js_src
    m = re.search(
        r"(function findApkInRelease\(rel\).*?function resolveLatestApkRelease\(\).*?\n  \})",
        js_src,
        re.S,
    )
    assert m is not None, "Fonctions updater Android introuvables"
    snippet = m.group(1)

    node_test = f"""
const assert = require("assert");
const APK_ASSET_NAME = "NetDrop.apk";
const GITHUB_RELEASES_API = "https://api.example/latest";
const GITHUB_RELEASES_LIST_API = "https://api.example/list";
global.fetch = async (url) => {{
  if (url === GITHUB_RELEASES_API) {{
    return {{ ok: true, json: async () => ({{ tag_name: "v2.11.0", assets: [{{ name: "NetDrop_Setup.exe", browser_download_url: "https://x/setup.exe" }}] }}) }};
  }}
  return {{
    ok: true,
    json: async () => ([
      {{ tag_name: "v2.11.0", draft: false, prerelease: false, assets: [{{ name: "NetDrop_Setup.exe", browser_download_url: "https://x/setup.exe" }}] }},
      {{ tag_name: "v2.10.9", draft: true, prerelease: false, assets: [{{ name: "NetDrop.apk", browser_download_url: "https://x/draft.apk", size: 1 }}] }},
      {{ tag_name: "v2.10.0", draft: false, prerelease: false, assets: [{{ name: "NetDrop.apk", browser_download_url: "https://x/NetDrop.apk", size: 999 }}] }}
    ])
  }};
}};
{snippet}
resolveLatestApkRelease().then((res) => {{
  assert.ok(res, "résultat null");
  assert.strictEqual(res.version, "2.10.0");
  assert.strictEqual(res.url, "https://x/NetDrop.apk");
  assert.strictEqual(res.size, 999);
  console.log("ANDROID_UPDATER_OK");
}}).catch((e) => {{ console.error(e); process.exit(1); }});
"""
    proc = subprocess.run(["node", "-e", node_test], capture_output=True, text=True, check=True)
    assert "ANDROID_UPDATER_OK" in proc.stdout
    print("  OK")


def main() -> None:
    test_1_workflows_yaml_and_no_portable_upload()
    test_2_guard_whitelist_and_carry_over()
    test_3_pc_updater_multi_release_fallback()
    test_4_android_updater_multi_release_fallback()
    print("\nALL RELEASE PIPELINE & UPDATER TESTS PASSED!")


if __name__ == "__main__":
    main()
