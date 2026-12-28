#!/usr/bin/env python3
"""NetDrop — Garde-fou d'assets GitHub Releases, écriture UTF-8 des notes et carry-over multiplateforme.

Règles strictes :
- Whitelist Windows : uniquement `NetDrop_Setup.exe` (jamais `NetDrop.exe`, `*portable*`, `*.zip`, ni `dist/NetDrop/*`).
- Whitelist complète : `NetDrop_Setup.exe`, `NetDrop.apk`, `NetDrop-macOS-arm64.dmg`, `NetDrop-macOS-x86_64.dmg`.
- Utilise uniquement la bibliothèque standard Python.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Iterable, Optional

ALLOWED_ASSETS: tuple[str, ...] = (
    "NetDrop_Setup.exe",
    "NetDrop.apk",
    "NetDrop-macOS-arm64.dmg",
    "NetDrop-macOS-x86_64.dmg",
)
ALLOWED_ASSETS_LOWER: dict[str, str] = {name.lower(): name for name in ALLOWED_ASSETS}

CARRY_OVER_START_MARKER = "<!-- NETDROP_CARRY_OVER_START -->"
CARRY_OVER_END_MARKER = "<!-- NETDROP_CARRY_OVER_END -->"


def _normalize_parts(path_str: str) -> list[str]:
    cleaned = str(path_str or "").replace("\\", "/")
    return [part.lower() for part in cleaned.split("/") if part and part != "."]


def validate_asset_path(raw_path: str | Path, *, check_exists: bool = True) -> Path:
    """Valide qu'un chemin d'asset respecte strictement la whitelist et bloque la version portable PC."""
    path_str = str(raw_path or "").strip()
    if not path_str:
        raise ValueError("Chemin d'asset vide.")

    parts_lower = _normalize_parts(path_str)
    # Bloquer explicitement tout contenu du dossier portable dist/NetDrop/
    for idx in range(len(parts_lower) - 1):
        if parts_lower[idx] == "dist" and parts_lower[idx + 1] == "netdrop":
            raise ValueError(
                f"REFUSÉ (version portable PC interdite sur GitHub Releases) : {path_str}"
            )

    path = Path(path_str)
    name = path.name
    name_lower = name.lower()

    if name_lower == "netdrop.exe":
        raise ValueError(
            f"REFUSÉ : '{name}' est la version portable Windows. Seul 'NetDrop_Setup.exe' est autorisé."
        )
    if "portable" in name_lower:
        raise ValueError(f"REFUSÉ : '{name}' ressemble à une archive portable interdite.")
    if name_lower.endswith(".zip"):
        raise ValueError(f"REFUSÉ : les archives .zip ('{name}') ne sont pas autorisées comme assets.")
    if name_lower not in ALLOWED_ASSETS_LOWER:
        allowed_txt = ", ".join(ALLOWED_ASSETS)
        raise ValueError(
            f"REFUSÉ : asset '{name}' hors whitelist stricte ({allowed_txt})."
        )
    if name != ALLOWED_ASSETS_LOWER[name_lower]:
        raise ValueError(
            f"REFUSÉ : casse exacte attendue '{ALLOWED_ASSETS_LOWER[name_lower]}', reçu '{name}'."
        )

    if check_exists:
        if not path.is_file():
            raise ValueError(f"Asset introuvable : {path}")
        if path.stat().st_size <= 0:
            raise ValueError(f"Asset vide (0 octet) : {path}")

    return path


def find_carry_over_sources(
    target_tag: str,
    target_assets: Iterable[str],
    releases: list[dict[str, Any]],
    expected_assets: Iterable[str] = ALLOWED_ASSETS,
) -> dict[str, tuple[str, dict[str, Any]]]:
    """Identifie pour chaque asset manquant la release non-draft/non-prerelease la plus récente qui le contient."""
    present_lower = {str(a).strip().lower() for a in target_assets if a}
    missing = [a for a in expected_assets if a.lower() not in present_lower]
    found: dict[str, tuple[str, dict[str, Any]]] = {}
    target_lower = str(target_tag or "").strip().lower()

    for asset_name in missing:
        want = asset_name.lower()
        for rel in releases:
            if not isinstance(rel, dict):
                continue
            if rel.get("draft") or rel.get("prerelease"):
                continue
            rel_tag = str(rel.get("tag_name") or "").strip()
            if not rel_tag or rel_tag.lower() == target_lower:
                continue
            for asset in rel.get("assets") or []:
                aname = str(asset.get("name") or "")
                if aname.lower() == want:
                    found[asset_name] = (rel_tag, asset)
                    break
            if asset_name in found:
                break
    return found


def merge_carry_over_notes(body: str, carried_items: list[tuple[str, str]]) -> str:
    """Ajoute ou remplace de façon idempotente la section des assets repris dans les notes de release."""
    raw = str(body or "")
    pattern = re.compile(
        r"\s*" + re.escape(CARRY_OVER_START_MARKER) + r".*?" + re.escape(CARRY_OVER_END_MARKER) + r"\s*",
        re.DOTALL,
    )
    cleaned = pattern.sub("\n\n", raw).rstrip()
    if not carried_items:
        return cleaned + ("\n" if cleaned else "")

    lines = [
        CARRY_OVER_START_MARKER,
        "### Assets repris automatiquement (inchangés)",
    ]
    for asset_name, source_tag in carried_items:
        lines.append(f"- `{asset_name}` (repris depuis `{source_tag}`)")
    lines.append(CARRY_OVER_END_MARKER)
    section = "\n".join(lines)
    if cleaned:
        return f"{cleaned}\n\n{section}\n"
    return f"{section}\n"


def write_utf8_notes(out_path: str | Path, text: str) -> Path:
    """Écrit les notes de release en UTF-8 sans BOM en préservant tous les caractères."""
    p = Path(out_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(str(text or ""), encoding="utf-8", newline="\n")
    return p


def _run_gh(args: list[str], *, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["gh", *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=check,
    )


def _gh_api_json(endpoint: str) -> Any:
    proc = _run_gh(["api", endpoint])
    return json.loads(proc.stdout)


def _cmd_validate(args: argparse.Namespace) -> int:
    validated: list[Path] = []
    for raw in args.paths:
        validated.append(validate_asset_path(raw, check_exists=not args.allow_missing))
    for p in validated:
        size_txt = f" ({p.stat().st_size} bytes)" if p.is_file() else ""
        print(f"OK asset validé : {p.name}{size_txt}")
    return 0


def _cmd_write_notes(args: argparse.Namespace) -> int:
    if args.text is not None:
        text = args.text
    else:
        text = sys.stdin.read()
    out = write_utf8_notes(args.out, text)
    print(f"Notes UTF-8 écrites : {out}")
    return 0


def _cmd_carry_over(args: argparse.Namespace) -> int:
    repo = str(args.repo).strip()
    tag = str(args.tag).strip()
    expected = [a.strip() for a in args.assets.split(",") if a.strip()]
    for name in expected:
        validate_asset_path(name, check_exists=False)

    target_rel = _gh_api_json(f"repos/{repo}/releases/tags/{tag}")
    target_assets = [str(a.get("name") or "") for a in (target_rel.get("assets") or [])]
    print(f"Release cible {tag} — assets déjà présents : {target_assets or ['(aucun)']}")

    releases = _gh_api_json(f"repos/{repo}/releases?per_page=30")
    sources = find_carry_over_sources(tag, target_assets, releases, expected_assets=expected)

    if not sources:
        print(f"Aucun asset manquant à reprendre pour {tag}.")
        still_missing = [a for a in expected if a.lower() not in {t.lower() for t in target_assets}]
        if still_missing:
            print(f"ATTENTION : assets introuvables dans les 30 dernières releases : {still_missing}")
        return 0

    carried_items: list[tuple[str, str]] = []
    with tempfile.TemporaryDirectory(prefix="netdrop_carry_") as tmp:
        tmp_dir = Path(tmp)
        for asset_name, (src_tag, _asset_meta) in sources.items():
            print(f"Report de '{asset_name}' depuis '{src_tag}' vers '{tag}'...")
            dl_proc = _run_gh(
                ["release", "download", src_tag, "--repo", repo, "--pattern", asset_name, "--dir", str(tmp_dir)]
            )
            if dl_proc.returncode != 0:
                raise RuntimeError(f"Échec téléchargement {asset_name} depuis {src_tag}: {dl_proc.stderr}")

            local_file = tmp_dir / asset_name
            validate_asset_path(local_file, check_exists=True)

            # Ne jamais écraser un asset déjà présent sur la release cible
            up_proc = _run_gh(["release", "upload", tag, str(local_file), "--repo", repo])
            if up_proc.returncode != 0:
                raise RuntimeError(f"Échec upload {asset_name} vers {tag}: {up_proc.stderr}")
            carried_items.append((asset_name, src_tag))
            print(f"  OK : {asset_name} repris depuis {src_tag} ({local_file.stat().st_size} bytes)")

        if carried_items:
            current_body = str(target_rel.get("body") or "")
            new_body = merge_carry_over_notes(current_body, carried_items)
            notes_file = tmp_dir / "release_notes.md"
            write_utf8_notes(notes_file, new_body)
            _run_gh(["release", "edit", tag, "--repo", repo, "--notes-file", str(notes_file)])
            print(f"Notes de {tag} mises à jour (UTF-8, --notes-file).")

    final_rel = _gh_api_json(f"repos/{repo}/releases/tags/{tag}")
    final_assets = [(a.get("name"), a.get("size")) for a in (final_rel.get("assets") or [])]
    print(f"Assets finaux sur {tag} :")
    for name, size in final_assets:
        print(f"  - {name} ({size} bytes)")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Garde-fou d'assets et carry-over NetDrop GitHub Releases.")
    sub = parser.add_subparsers(dest="command", required=True)

    p_val = sub.add_parser("validate", help="Valide strictement une liste d'assets avant upload.")
    p_val.add_argument("paths", nargs="+", help="Chemins des fichiers à uploader.")
    p_val.add_argument("--allow-missing", action="store_true", help="Valide uniquement le nom/chemin.")
    p_val.set_defaults(func=_cmd_validate)

    p_notes = sub.add_parser("write-notes", help="Écrit un fichier de notes UTF-8 sans BOM.")
    p_notes.add_argument("--out", required=True, help="Chemin du fichier de sortie.")
    p_notes.add_argument("--text", default=None, help="Texte des notes (sinon lu depuis stdin).")
    p_notes.set_defaults(func=_cmd_write_notes)

    p_carry = sub.add_parser("carry-over", help="Reporte les assets manquants depuis les releases précédentes.")
    p_carry.add_argument("--repo", required=True, help="Dépôt GitHub (ex. Emmanuel-le-geek/NetDrop).")
    p_carry.add_argument("--tag", required=True, help="Tag cible (ex. v2.10.0).")
    p_carry.add_argument(
        "--assets",
        default=",".join(ALLOWED_ASSETS),
        help="Liste d'assets attendus séparés par des virgules.",
    )
    p_carry.set_defaults(func=_cmd_carry_over)
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except Exception as exc:
        print(f"ERREUR : {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
