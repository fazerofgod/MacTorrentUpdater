"""Banc d'essai de la vérification parallèle (sans réseau).

24 applications x 3 faux providers de 0,3 s, pour plusieurs valeurs de
max_parallel, puis un cas avec un provider bloqué (délai réduit).

Usage : QT_QPA_PLATFORM=offscreen .venv/bin/python tools/bench_parallel_check.py
"""

from copy import deepcopy
import logging
from pathlib import Path
import sys
import tempfile
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.core.cache_manager import CacheManager  # noqa: E402
from app.core.installation_identity import installation_id  # noqa: E402
from app.core.scraper import MultiProviderScraper  # noqa: E402
from app.ui.workers import ScanWorker  # noqa: E402

APPS = 24
PROVIDER_DELAY = 0.3


class FakeProvider:
    def __init__(self, name, delay=PROVIDER_DELAY, hang=None):
        self.name = name
        self.delay = delay
        self.hang = hang

    def search(self, app_name):
        if self.hang is not None:
            self.hang.wait()
        time.sleep(self.delay)
        return {"latest_version": "2.0", "update_url": f"https://x/{self.name}"}


class Scanner:
    def __init__(self, rows):
        self.rows = rows

    def scan_apps(self):
        return {installation_id(r): deepcopy(r) for r in self.rows}


def official(row):
    return {"source": "sparkle", "status": "unknown", "reason": ""}


def run(max_parallel, providers, timeout=60.0, per_provider_limit=3):
    rows = [
        {
            "name": f"App{i:02d}",
            "path": f"/Applications/App{i:02d}.app",
            "version": "1.0",
            "build_version": "1",
        }
        for i in range(APPS)
    ]
    with tempfile.TemporaryDirectory() as tmp:
        worker = ScanWorker(
            Scanner(rows),
            MultiProviderScraper(
                providers,
                timeout=timeout,
                per_provider_limit=per_provider_limit,
            ),
            CacheManager(str(Path(tmp) / "cache.json")),
            official_checker=official,
            max_parallel=max_parallel,
        )
        started = time.monotonic()
        worker.run()
        return time.monotonic() - started


def main():
    logging.disable(logging.CRITICAL)
    print(f"{APPS} apps x 3 providers de {PROVIDER_DELAY} s")
    for per_provider in (3, 8):
        print(f"- au plus {per_provider} requêtes simultanées par provider")
        baseline = None
        for limit in (1, 3, 6, 8):
            providers = [FakeProvider(f"p{i}") for i in range(3)]
            elapsed = run(limit, providers, per_provider_limit=per_provider)
            baseline = baseline or elapsed
            print(
                f"  max_parallel={limit}: {elapsed:5.2f} s"
                f"  (x{baseline / elapsed:.1f})"
            )

    release = threading.Event()
    providers = [
        FakeProvider("ok-a"),
        FakeProvider("stuck", hang=release),
        FakeProvider("ok-b"),
    ]
    elapsed = run(6, providers, timeout=1.0)
    release.set()
    print(f"  provider bloqué, timeout=1 s, max_parallel=6: {elapsed:5.2f} s")


if __name__ == "__main__":
    main()
