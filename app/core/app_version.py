"""Version de l'application : <VERSION>.<commits depuis le dernier changement de VERSION>.

VERSION contient « majeure.mineure » (à modifier à la main pour une version
majeure ou mineure) ; chaque commit incrémente ensuite le correctif. Sans git
(dossier copié, archive), le correctif vaut 0. Une VERSION à trois nombres
est rendue telle quelle.
"""

import functools
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(root), *args],
        capture_output=True, text=True, timeout=5, check=True,
    ).stdout.strip()


def app_version(root: Path = ROOT) -> str:
    try:
        base = (root / "VERSION").read_text(encoding="utf-8").strip()
    except OSError:
        base = "0.0"
    if base.count(".") >= 2:
        return base
    try:
        since = _git(root, "log", "-1", "--format=%H", "--", "VERSION")
        patch = _git(root, "rev-list", "--count", f"{since}..HEAD" if since else "HEAD")
    except (OSError, subprocess.SubprocessError):
        patch = "0"
    return f"{base}.{patch if patch.isdigit() else 0}"


@functools.cache
def current_version() -> str:
    """Version du dépôt courant, calculée une fois par processus."""
    return app_version()


if __name__ == "__main__":
    print(app_version())
