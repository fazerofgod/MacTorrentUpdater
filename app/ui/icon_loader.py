"""Chargement asynchrone des icônes d'applications (hors thread UI)."""

from PySide6.QtCore import QObject, QRunnable, QSize, Qt, QThreadPool, Signal
from PySide6.QtGui import QImage, QImageReader, QPixmap

LOAD_SIZE = 64


def read_icon_image(path: str) -> QImage:
    """Lit un .icns/.png en QImage (<= 64x64) ; image nulle en cas d'échec.

    N'utilise que QImageReader/QImage : sûr hors du thread UI.
    """
    reader = QImageReader(path)
    reader.setAutoTransform(True)
    # Les .icns contiennent plusieurs tailles : on lit la plus proche.
    if reader.imageCount() > 1:
        best = None
        for number in range(reader.imageCount()):
            reader.jumpToImage(number)
            size = reader.size()
            if size.isValid() and size.width() >= LOAD_SIZE:
                if best is None or size.width() < best[1]:
                    best = (number, size.width())
        if best is not None:
            reader.jumpToImage(best[0])
    image = reader.read()
    if image.isNull():
        return QImage()
    if max(image.width(), image.height()) > LOAD_SIZE:
        image = image.scaled(
            QSize(LOAD_SIZE, LOAD_SIZE),
            Qt.KeepAspectRatio,
            Qt.SmoothTransformation,
        )
    return image


class _Signals(QObject):
    loaded = Signal(str, QImage)


class _IconTask(QRunnable):
    def __init__(self, path: str, signals: _Signals) -> None:
        super().__init__()
        self.path = path
        self.signals = signals

    def run(self) -> None:
        try:
            image = read_icon_image(self.path)
        except Exception:  # une icône illisible ne doit rien casser
            image = QImage()
        self.signals.loaded.emit(self.path, image)


class IconLoader(QObject):
    """Lit les fichiers icône dans un pool de threads.

    Le QImage produit par le worker est converti en QPixmap sur le thread
    UI (slot `_on_loaded`), mis en cache, puis `icon_ready(path)` est émis.
    Un chemin n'est jamais relu : cache, ensemble des chemins en cours et
    ensemble des échecs.
    """

    icon_ready = Signal(str)

    def __init__(self, parent=None, max_threads: int = 2) -> None:
        super().__init__(parent)
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(max_threads)
        self._signals = _Signals()
        self._signals.loaded.connect(self._on_loaded)
        self._cache: dict[str, QPixmap] = {}
        self._pending: set[str] = set()
        self._failed: set[str] = set()

    def pixmap(self, path: str) -> QPixmap | None:
        return self._cache.get(path)

    def has_failed(self, path: str) -> bool:
        return path in self._failed

    def is_known(self, path: str) -> bool:
        return (
            path in self._cache
            or path in self._pending
            or path in self._failed
        )

    def request(self, path: str) -> None:
        if not path or self.is_known(path):
            return
        self._pending.add(path)
        self._pool.start(_IconTask(path, self._signals))

    def clear(self) -> None:
        self._cache.clear()
        self._failed.clear()

    def wait_for_done(self, msecs: int = 5000) -> bool:
        return self._pool.waitForDone(msecs)

    def _on_loaded(self, path: str, image: QImage) -> None:
        self._pending.discard(path)
        if image.isNull():
            self._failed.add(path)
            self.icon_ready.emit(path)
            return
        self._cache[path] = QPixmap.fromImage(image)
        self.icon_ready.emit(path)
