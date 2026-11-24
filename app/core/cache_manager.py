# app/core/cache_manager.py
import json
import logging
import os
import tempfile
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Dict

DEFAULT_CACHE_PATH = "data/cache.json"


class CacheManager:
    """Cache JSON des applications.

    Contrat :
    - load() retourne toujours un dict ({} si absent, illisible ou corrompu).
    - save() est atomique : le fichier existant n'est jamais laissé à moitié écrit.
    - Un cache corrompu est mis en quarantaine sous un nom horodaté, jamais écrasé.
    - Les accès sont sérialisés par un verrou (sûr entre threads du même processus).
    """

    def __init__(self, path: str = DEFAULT_CACHE_PATH) -> None:
        self.cache_path = path
        self._lock = threading.RLock()

    def exists(self) -> bool:
        return Path(self.cache_path).exists()

    def load(self) -> Dict[str, Any]:
        with self._lock:
            path = Path(self.cache_path)
            if not path.exists():
                return {}

            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, UnicodeDecodeError) as exc:
                logging.error("Cache invalide, mise en quarantaine: %s", exc)
                self._quarantine_corrupted_cache()
                return {}
            except OSError as exc:
                logging.error("Lecture du cache impossible (fichier conservé): %s", exc)
                return {}

            if not isinstance(payload, dict):
                logging.error("Cache invalide (racine non objet), mise en quarantaine")
                self._quarantine_corrupted_cache()
                return {}

            return payload

    def save(self, data: Dict[str, Any]) -> None:
        with self._lock:
            path = Path(self.cache_path)
            path.parent.mkdir(parents=True, exist_ok=True)

            fd, tmp_name = tempfile.mkstemp(
                dir=path.parent, prefix=f"{path.name}.", suffix=".tmp"
            )
            tmp_path = Path(tmp_name)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    json.dump(data, handle, indent=2, ensure_ascii=False)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(tmp_path, path)
            except BaseException:
                tmp_path.unlink(missing_ok=True)
                raise

    def clear(self) -> None:
        with self._lock:
            Path(self.cache_path).unlink(missing_ok=True)

    def _quarantine_corrupted_cache(self) -> bool:
        """Déplace le cache corrompu vers un fichier horodaté. Retourne True si OK."""
        path = Path(self.cache_path)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        backup = path.parent / f"cache_corrupted_{stamp}.json"
        counter = 1
        while backup.exists():
            backup = path.parent / f"cache_corrupted_{stamp}_{counter}.json"
            counter += 1

        try:
            os.replace(path, backup)
        except OSError as exc:
            logging.error("Impossible de mettre le cache corrompu en quarantaine: %s", exc)
            return False

        logging.warning("Cache corrompu sauvegardé: %s", backup)
        return True
