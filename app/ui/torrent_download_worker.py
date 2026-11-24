"""Worker de téléchargement du fichier torrent, sans blocage de la vue."""

from pathlib import Path
import logging

import requests
from lxml import etree
from PySide6.QtCore import QThread, Signal

from app.core.torrentmac_download import download_torrent


class TorrentDownloadWorker(QThread):
    progress = Signal(str, int, int, int)
    downloaded = Signal(str)
    failed = Signal(str)

    def __init__(self, page_url: str, destination: Path):
        super().__init__()
        self.page_url = page_url
        self.destination = destination

    def run(self):
        self.progress.emit(
            "Lecture de la page TorrentMac et téléchargement du torrent",
            0,
            0,
            1,
        )

        try:
            path = download_torrent(self.page_url, self.destination)
        except requests.RequestException as exc:
            logging.warning(
                "Téléchargement TorrentMac impossible (%s)",
                type(exc).__name__,
            )
            self.failed.emit(
                "Échec réseau ou HTTP pendant le téléchargement TorrentMac."
            )
        except (ValueError, OSError, etree.LxmlError) as exc:
            logging.warning("Téléchargement TorrentMac refusé : %s", exc)
            self.failed.emit(str(exc))
        except Exception:
            logging.exception("Erreur inattendue du téléchargement TorrentMac")
            self.failed.emit(
                "Erreur inattendue. Consulte le journal."
            )
        else:
            self.progress.emit("Fichier torrent téléchargé", 100, 1, 1)
            self.downloaded.emit(str(path))
