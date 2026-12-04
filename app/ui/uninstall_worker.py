"""Threads de désinstallation : recherche des traces, puis mise à la corbeille."""

from PySide6.QtCore import QThread, Signal

from app.core import uninstaller


class FindTracesWorker(QThread):
    found = Signal(list)
    refused = Signal(str)

    def __init__(self, app_path, parent=None):
        super().__init__(parent)
        self.app_path = app_path

    def run(self):
        try:
            self.found.emit(uninstaller.find_traces(
                self.app_path,
                other_bundle_ids=uninstaller.installed_bundle_ids(),
                other_groups=uninstaller.installed_groups(exclude=self.app_path),
            ))
        except uninstaller.UninstallError as exc:
            self.refused.emit(str(exc))
        except Exception as exc:  # noqa: BLE001 - jamais de thread qui meurt en silence
            self.refused.emit(f"Recherche impossible : {exc}")


class TrashWorker(QThread):
    done = Signal(object)

    def __init__(self, traces, parent=None):
        super().__init__(parent)
        self.traces = traces

    def run(self):
        try:
            self.done.emit(uninstaller.move_to_trash(self.traces))
        except Exception as exc:  # noqa: BLE001
            result = uninstaller.TrashResult()
            result.failed = [(t.path, str(exc)) for t in self.traces]
            self.done.emit(result)
