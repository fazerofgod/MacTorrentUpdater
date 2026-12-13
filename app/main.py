# app/main.py
import sys
from pathlib import Path

from PySide6.QtWidgets import QApplication

from app.core.logger import setup_logger
from app.core.paths import use_support_dir
from app.core.app_scanner import AppScanner
from app.core.cache_manager import CacheManager
from app.core.scraper import MultiProviderScraper
from app.ui.main_window import MainWindow


def main() -> int:
    # Avant tout accès à data/ : réglages dans Application Support.
    use_support_dir()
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
