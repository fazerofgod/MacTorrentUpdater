#!/usr/bin/env python3
"""Crée MacTorrentUpdaterBeta6 à partir de MacTorrentUpdaterBeta5.

- Recrée l'arborescence cible.
- Copie les fichiers inchangés depuis Beta5 (jamais de modification de Beta5).
- Ne copie pas les fichiers orphelins.
- Écrit les fichiers nettoyés (hygiène uniquement, aucune logique métier modifiée).
- Ne l'écrase jamais les fichiers de données (data/).

Usage :
    python3 bootstrap_beta6.py --dry-run   # simulation
    python3 bootstrap_beta6.py             # exécution
    python3 bootstrap_beta6.py --force     # écrase code/scripts déjà présents
"""

from __future__ import annotations

import argparse
import logging
import shutil
import stat
import sys
from pathlib import Path

SOURCE_DIR = Path("/Users/valentinmillet/Documents/Perso/scripts/MacTorrentUpdaterBeta5")
TARGET_DIR = Path("/Users/valentinmillet/Documents/Perso/scripts/MacTorrentUpdaterBeta6")

DIRECTORIES: tuple[str, ...] = (
    "app",
    "app/core",
    "app/core/providers",
    "app/ui",
    "app/ui/main_window_parts",
    "data",
    "data/logs",
    "tests",
    "docs",
)

# Fichiers inchangés : copiés à l'identique.
VERBATIM_FILES: tuple[str, ...] = (
    "app/core/app_scanner.py",
    "app/core/cache_manager.py",
    "app/core/settings_manager.py",
    "app/core/version_utils.py",
    "app/core/providers/__init__.py",
    "app/core/providers/base.py",
    "app/core/providers/macappdownload.py",
    "app/core/providers/torrentmac.py",
    "app/ui/filter_model.py",
    "app/ui/main_window.py",
    "app/ui/provider_cell_delegate.py",
    "app/ui/styles.py",
    "app/ui/table_model.py",
    "app/ui/widgets.py",
    "app/ui/workers.py",
    "app/ui/main_window_parts/__init__.py",
    "app/ui/main_window_parts/about_handler.py",
    "app/ui/main_window_parts/actions.py",
    "app/ui/main_window_parts/exclusions.py",
    "app/ui/main_window_parts/table_handlers.py",
    "app/ui/main_window_parts/view_factory.py",
)

# Copiés puis première ligne (commentaire de chemin) corrigée.
HEADER_FIXES: dict[str, str] = {
    "app/ui/main_window_parts/about_handler.py": "# app/ui/main_window_parts/about_handler.py",
    "app/ui/main_window_parts/actions.py": "# app/ui/main_window_parts/actions.py",
    "app/ui/main_window_parts/exclusions.py": "# app/ui/main_window_parts/exclusions.py",
}

# Données utilisateur : copiées si absentes, JAMAIS écrasées.
DATA_FILES: tuple[str, ...] = (
    "data/settings.json",
    "data/cache.json",
)

# Orphelins / obsolètes : volontairement NON copiés (Beta5 reste intact).
ORPHANS: tuple[str, ...] = (
    "app/ui/delegates.py",
    "app/ui/link_delegate.py",
    "app/ui/excluded_apps_model.py",
    "app/ui/header_view.py",
    "app/ui/init.py",
    "app/core/init.py",
    "init.py",
    "quesrytest.py",
    "data/cache_corrupted.json",
    "Beta5.zip",
)

EXECUTABLES: tuple[str, ...] = ("run.sh", "MacTorrentUpdater.command")

_APP_INIT = ""

_CORE_INIT = "# app/core/__init__.py\n"

_UI_INIT = '''# app/ui/__init__.py
from .widgets import LogPanel

__all__ = ["LogPanel"]
'''

_MAIN_PY = '''# app/main.py
import sys
from pathlib import Path

from PySide6.QtWidgets import QApplication

from app.core.logger import setup_logger
from app.core.app_scanner import AppScanner
from app.core.cache_manager import CacheManager
from app.core.scraper import MultiProviderScraper
from app.ui.main_window import MainWindow


def main() -> int:
    Path("data/logs").mkdir(parents=True, exist_ok=True)

    setup_logger()

    cache = CacheManager()
    scanner = AppScanner(cache)

    # Charge tous les providers déclarés dans app/core/providers/__init__.py
    scraper = MultiProviderScraper()

    app = QApplication(sys.argv)
    window = MainWindow(scanner, scraper, cache)
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
'''

_LOGGER_PY = '''# app/core/logger.py
import logging
import os

LOG_PATH = "data/logs/app.log"


def setup_logger() -> None:
    os.makedirs("data/logs", exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)s | %(message)s",
        handlers=[
            logging.FileHandler(LOG_PATH, encoding="utf-8"),
            logging.StreamHandler()
        ]
    )
    logging.info("Logger initialized")
'''

_SCRAPER_PY = '''# app/core/scraper.py
import logging
from typing import Dict, Any, List

from app.core.providers import DEFAULT_PROVIDERS
from app.core.providers.base import BaseProvider


class MultiProviderScraper:
    def __init__(self, providers: List[BaseProvider] | None = None) -> None:
        self.providers = providers or DEFAULT_PROVIDERS
        logging.info(
            "[SCRAPER] providers loaded: %s",
            [getattr(p, "name", p.__class__.__name__) for p in self.providers],
        )

    def search(self, app_name: str) -> Dict[str, Any]:
        by_provider: Dict[str, Dict[str, Any]] = {}

        for provider in self.providers:
            pname = getattr(provider, "name", provider.__class__.__name__)
            try:
                result = provider.search(app_name)
                by_provider[pname] = {
                    "latest_version": result.get("latest_version"),
                    "update_url": result.get("update_url"),
                    "torrent_url": result.get("torrent_url"),
                    "downloads": result.get("downloads", []),
                }
            except Exception:
                logging.exception("[SCRAPER] provider error: %s", pname)
                by_provider[pname] = {
                    "latest_version": None,
                    "update_url": None,
                    "torrent_url": None,
                    "downloads": [],
                }

        # fallback rétro-compatible
        latest_version = None
        update_url = None
        torrent_url = None
        provider_name = None

        for provider in self.providers:
            pname = getattr(provider, "name", provider.__class__.__name__)
            p = by_provider.get(pname, {})
            if p.get("latest_version"):
                latest_version = p.get("latest_version")
                update_url = p.get("update_url")
                torrent_url = p.get("torrent_url")
                provider_name = pname
                break

        return {
            "name": app_name,
            "latest_version": latest_version,
            "update_url": update_url,
            "torrent_url": torrent_url,
            "provider": provider_name,
            "by_provider": by_provider,
            "providers_order": [getattr(p, "name", p.__class__.__name__) for p in self.providers],
        }
'''

_REQUIREMENTS = """# requirements.txt
PySide6==6.7.1
requests==2.32.3
lxml==5.2.2
"""

_GITIGNORE = """# .gitignore
.DS_Store
.venv/
__pycache__/
*.pyc
data/logs/
data/cache.json
data/cache_corrupted*.json
.env
"""

_RUN_SH = r'''#!/bin/bash
# run.sh : lance l'application depuis la racine du projet.
set -euo pipefail

if [ -t 1 ]; then clear; fi

PROJECT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$PROJECT_DIR"

PYTHON_BIN="$(command -v python3.12 || command -v python3 || true)"
if [ -z "$PYTHON_BIN" ]; then
  echo "Erreur : Python 3 introuvable (python3.12 recommandé)." >&2
  exit 1
fi

wanted_version="$("$PYTHON_BIN" -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')"

# Crée le venv si absent
if [ ! -d ".venv" ]; then
  "$PYTHON_BIN" -m venv .venv
fi

# Recrée le venv uniquement si sa version diffère de l'interpréteur choisi
venv_version="$(.venv/bin/python -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')"
if [ "$venv_version" != "$wanted_version" ]; then
  echo "Venv Python $venv_version != $wanted_version : recréation..."
  rm -rf .venv
  "$PYTHON_BIN" -m venv .venv
fi

# Installe les dépendances uniquement si requirements.txt a changé
REQ_HASH="$(shasum -a 256 requirements.txt | cut -d' ' -f1)"
STAMP=".venv/.requirements.sha256"
if [ ! -f "$STAMP" ] || [ "$(cat "$STAMP")" != "$REQ_HASH" ]; then
  echo "Installation des dépendances..."
  .venv/bin/python -m pip install -r requirements.txt
  echo "$REQ_HASH" > "$STAMP"
fi

mkdir -p data/logs

echo "Using Python: $(.venv/bin/python -V)"
.venv/bin/python -c "import PySide6; print('PySide6 OK:', PySide6.__version__)"

exec .venv/bin/python -m app.main
'''

_COMMAND_SH = r'''#!/bin/bash
# MacTorrentUpdater.command : lance run.sh dans un Terminal minimisé puis fermé.
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "$0")" && pwd)"
LOG_FILE="$PROJECT_DIR/data/logs/launcher.log"

mkdir -p "$PROJECT_DIR/data/logs"

osascript <<EOF
tell application "Terminal"
    do script "cd \"$PROJECT_DIR\"; ./run.sh >> \"$LOG_FILE\" 2>&1; exit"
    set miniaturized of front window to true
    delay 0.2
    close front window saving no
end tell
EOF
'''

GENERATED_FILES: dict[str, str] = {
    "app/__init__.py": _APP_INIT,
    "app/core/__init__.py": _CORE_INIT,
    "app/ui/__init__.py": _UI_INIT,
    "app/main.py": _MAIN_PY,
    "app/core/logger.py": _LOGGER_PY,
    "app/core/scraper.py": _SCRAPER_PY,
    "requirements.txt": _REQUIREMENTS,
    ".gitignore": _GITIGNORE,
    "run.sh": _RUN_SH,
    "MacTorrentUpdater.command": _COMMAND_SH,
}


def copy_file(src: Path, dst: Path, *, overwrite: bool, dry_run: bool) -> str:
    """Copie src vers dst. Retourne copied / skipped / missing / dry-run."""
    if not src.is_file():
        logging.error("Source introuvable : %s", src)
        return "missing"
    if dst.exists() and not overwrite:
        logging.warning("Existe déjà, ignoré : %s", dst)
        return "skipped"
    if dry_run:
        logging.info("[DRY-RUN] copierait : %s", dst)
        return "dry-run"
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)
    logging.info("Copié : %s", dst)
    return "copied"


def write_text(path: Path, content: str, *, overwrite: bool, dry_run: bool) -> str:
    """Écrit un fichier généré. Retourne written / skipped / dry-run."""
    if path.exists() and not overwrite:
        logging.warning("Existe déjà, ignoré : %s", path)
        return "skipped"
    if dry_run:
        logging.info("[DRY-RUN] écrirait : %s", path)
        return "dry-run"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    logging.info("Écrit : %s", path)
    return "written"


def fix_header(path: Path, expected_first_line: str) -> None:
    """Remplace la première ligne d'un fichier si elle diffère de l'attendu."""
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    if not lines or lines[0].strip() == expected_first_line:
        return
    lines[0] = expected_first_line + "\n"
    path.write_text("".join(lines), encoding="utf-8")
    logging.info("En-tête corrigé : %s", path)


def make_executable(path: Path) -> None:
    mode = path.stat().st_mode
    path.chmod(mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def verify_target(target: Path) -> list[str]:
    """Vérifie syntaxe Python, absence d'orphelins et présence des fichiers attendus."""
    errors: list[str] = []

    for rel in ORPHANS:
        if (target / rel).exists():
            errors.append(f"Orphelin présent dans la cible : {rel}")

    expected = [*VERBATIM_FILES, *GENERATED_FILES]
    for rel in expected:
        if not (target / rel).is_file():
            errors.append(f"Fichier attendu absent : {rel}")

    for py_file in sorted((target / "app").rglob("*.py")):
        try:
            compile(py_file.read_text(encoding="utf-8"), str(py_file), "exec")
        except SyntaxError as exc:
            errors.append(f"Erreur de syntaxe {py_file}: {exc}")

    return errors


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Crée MacTorrentUpdaterBeta6 depuis Beta5.")
    parser.add_argument("--dry-run", action="store_true", help="Simule sans rien écrire.")
    parser.add_argument(
        "--force",
        action="store_true",
        help="Écrase code et scripts déjà présents (jamais les fichiers data/).",
    )
    return parser


def main() -> int:
    args = build_parser().parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s | %(message)s")

    if not SOURCE_DIR.is_dir():
        logging.error("Dossier source introuvable : %s", SOURCE_DIR)
        return 1

    logging.info("Source : %s", SOURCE_DIR)
    logging.info("Cible  : %s", TARGET_DIR)

    # 1) Arborescence
    for rel in DIRECTORIES:
        directory = TARGET_DIR / rel
        if args.dry_run:
            logging.info("[DRY-RUN] créerait le dossier : %s", directory)
        else:
            directory.mkdir(parents=True, exist_ok=True)

    failures = 0

    # 2) Fichiers inchangés
    for rel in VERBATIM_FILES:
        status = copy_file(SOURCE_DIR / rel, TARGET_DIR / rel, overwrite=args.force, dry_run=args.dry_run)
        failures += status == "missing"

    # 3) Corrections d'en-tête
    if not args.dry_run:
        for rel, header in HEADER_FIXES.items():
            target_file = TARGET_DIR / rel
            if target_file.is_file():
                fix_header(target_file, header)

    # 4) Fichiers nettoyés / générés
    for rel, content in GENERATED_FILES.items():
        write_text(TARGET_DIR / rel, content, overwrite=args.force, dry_run=args.dry_run)

    # 5) Données utilisateur : jamais écrasées
    for rel in DATA_FILES:
        status = copy_file(SOURCE_DIR / rel, TARGET_DIR / rel, overwrite=False, dry_run=args.dry_run)
        failures += status == "missing"

    # 6) Scripts exécutables
    if not args.dry_run:
        for rel in EXECUTABLES:
            script = TARGET_DIR / rel
            if script.is_file():
                make_executable(script)

    # 7) Vérifications
    if args.dry_run:
        logging.info("Dry-run terminé : aucune vérification de cible effectuée.")
        return 1 if failures else 0

    errors = verify_target(TARGET_DIR)
    for message in errors:
        logging.error(message)

    if failures or errors:
        logging.error("Terminé avec %d erreur(s).", failures + len(errors))
        return 1

    logging.info("Terminé : Beta6 créé et vérifié. Beta5 n'a pas été modifié.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
