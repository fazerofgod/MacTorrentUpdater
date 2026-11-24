#!/usr/bin/env python3
"""Crée et liste les checkpoints du projet (data/saves/SAUVEGARDE_###).

Usage (depuis la racine du projet) :
    python3 tools/checkpoint.py create "message"
    python3 tools/checkpoint.py list

Les commandes restore et compare ne sont pas encore implémentées.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import re
import shutil
import sys
from datetime import datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SAVES_DIR = PROJECT_ROOT / "data" / "saves"

EXCLUDED_NAMES = {".DS_Store"}
EXCLUDED_DIR_NAMES = {".venv", "__pycache__", ".git", ".pytest_cache"}
EXCLUDED_PREFIXES = (("data", "saves"), ("data", "logs"))
SAVE_PATTERN = re.compile(r"^SAUVEGARDE_(\d{3})$")


def is_excluded(relative: Path) -> bool:
    """Indique si un chemin relatif doit être ignoré par le checkpoint."""
    parts = relative.parts
    if relative.name in EXCLUDED_NAMES:
        return True
    if any(part in EXCLUDED_DIR_NAMES for part in parts):
        return True
    return any(parts[: len(prefix)] == prefix for prefix in EXCLUDED_PREFIXES)


def collect_files(root: Path) -> list[Path]:
    """Retourne la liste triée des fichiers (chemins relatifs) à sauvegarder."""
    files = [
        path.relative_to(root)
        for path in root.rglob("*")
        if path.is_file() and not is_excluded(path.relative_to(root))
    ]
    return sorted(files)


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(65536), b""):
            digest.update(block)
    return digest.hexdigest()


def existing_numbers(saves_dir: Path) -> list[int]:
    if not saves_dir.is_dir():
        return []
    numbers = []
    for entry in saves_dir.iterdir():
        match = SAVE_PATTERN.match(entry.name)
        if match and entry.is_dir():
            numbers.append(int(match.group(1)))
    return sorted(numbers)


def create_checkpoint(message: str) -> Path:
    """Crée le prochain checkpoint et retourne son dossier."""
    numbers = existing_numbers(SAVES_DIR)
    next_number = (numbers[-1] + 1) if numbers else 1
    target = SAVES_DIR / f"SAUVEGARDE_{next_number:03d}"
    target.mkdir(parents=True, exist_ok=False)

    files_meta = []
    for relative in collect_files(PROJECT_ROOT):
        source = PROJECT_ROOT / relative
        destination = target / "files" / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination)
        files_meta.append(
            {
                "path": relative.as_posix(),
                "size": source.stat().st_size,
                "sha256": sha256_of(source),
            }
        )

    manifest = {
        "name": target.name,
        "message": message,
        "timestamp": datetime.now().isoformat(timespec="seconds"),
        "project": PROJECT_ROOT.name,
        "file_count": len(files_meta),
        "files": files_meta,
    }
    (target / "manifest.json").write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    logging.info("Checkpoint créé : %s (%d fichiers)", target.name, len(files_meta))
    return target


def list_checkpoints() -> int:
    numbers = existing_numbers(SAVES_DIR)
    if not numbers:
        print("Aucun checkpoint.")
        return 0
    for number in numbers:
        manifest_path = SAVES_DIR / f"SAUVEGARDE_{number:03d}" / "manifest.json"
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            print(
                f"{manifest['name']} | {manifest['timestamp']} | "
                f"{manifest['file_count']} fichiers | {manifest['message']}"
            )
        except (OSError, json.JSONDecodeError, KeyError) as exc:
            print(f"SAUVEGARDE_{number:03d} | manifeste illisible : {exc}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Gestion des checkpoints du projet.")
    sub = parser.add_subparsers(dest="command", required=True)
    create = sub.add_parser("create", help="Crée un checkpoint.")
    create.add_argument("message", help="Description du checkpoint.")
    sub.add_parser("list", help="Liste les checkpoints.")
    return parser


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s | %(message)s")
    args = build_parser().parse_args()
    try:
        if args.command == "create":
            create_checkpoint(args.message)
            return 0
        return list_checkpoints()
    except OSError as exc:
        logging.error("Échec du checkpoint : %s", exc)
        return 1


if __name__ == "__main__":
    sys.exit(main())
