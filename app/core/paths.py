"""Dossier des données de l'utilisateur (réglages, cache, journaux, téléchargements).

Tous les chemins de l'application sont relatifs (« data/settings.json »…) : il
suffit de faire du dossier Application Support le dossier courant. Ainsi l'app
autonome (lancée depuis le Finder avec « / » pour dossier courant) et le
lancement depuis les sources partagent les mêmes réglages.
"""

import os
import shutil
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SUPPORT_DIR = (
    Path.home() / "Library" / "Application Support" / "MacTorrentUpdater"
)
# Repartent de zéro : journaux et fichiers de téléchargement en cours.
NOT_MIGRATED = frozenset({"logs", "downloads"})


def use_support_dir(
    support: Path = SUPPORT_DIR, legacy: Path = PROJECT_ROOT / "data"
) -> Path:
    """Crée `support/data` (copie unique de `legacy` s'il existe), puis fait de
    `support` le dossier courant. Retourne le dossier des données."""
    data = support / "data"
    if not data.exists():
        support.mkdir(parents=True, exist_ok=True, mode=0o700)
        staging = support / "data.migration"
        shutil.rmtree(staging, ignore_errors=True)  # essai précédent interrompu
        staging.mkdir(mode=0o700)
        if legacy.is_dir():
            for item in legacy.iterdir():
                if item.name in NOT_MIGRATED:
                    continue
                target = staging / item.name
                if item.is_dir():
                    shutil.copytree(item, target, symlinks=True)
                else:
                    shutil.copy2(item, target)  # garde le mode 0600 des réglages
        # Renommage atomique : jamais de dossier de données à moitié copié.
        staging.rename(data)
    os.chdir(support)
    return data
