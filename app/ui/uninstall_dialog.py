"""Popin de désinstallation : liste des traces à cocher, taille totale."""

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog, QHBoxLayout, QLabel, QPushButton, QTreeWidget,
    QTreeWidgetItem, QVBoxLayout,
)

from app.core.installer import _human
from app.ui.i18n import retranslate, t
from app.ui.styles import app_stylesheet


def short_path(path) -> str:
    text, home = str(path), str(Path.home())
    return "~" + text[len(home):] if text == home or text.startswith(home + "/") else text


class UninstallDialog(QDialog):
    def __init__(self, app_name, traces, parent=None):
        super().__init__(parent)
        self.setWindowTitle(t("Désinstaller {name}", name=app_name))
        self.setMinimumSize(760, 460)
        self.setStyleSheet(app_stylesheet())
        self.traces = list(traces)

        title = QLabel(t("Désinstaller {name}", name=app_name))
        title.setObjectName("dialog_title")
        note = QLabel(
            "Les éléments cochés seront placés dans la corbeille (restaurables). "
            "Ceux marqués « admin » demandent le mot de passe administrateur."
        )
        note.setObjectName("muted")
        note.setWordWrap(True)

        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Catégorie", "Chemin", "Taille"])
        self.tree.setRootIsDecorated(False)
        self.tree.setColumnWidth(0, 200)
        self.tree.setColumnWidth(1, 400)
        for trace in self.traces:
            label = t(trace.category) + (" (admin)" if trace.needs_admin else "")
            if trace.shared:
                label += t(" - partagé avec d'autres apps")
            item = QTreeWidgetItem([label, short_path(trace.path), _human(trace.size_bytes)])
            item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
            item.setCheckState(0, Qt.Unchecked if trace.shared else Qt.Checked)
            item.setToolTip(1, str(trace.path))
            self.tree.addTopLevelItem(item)
        self.tree.itemChanged.connect(lambda *_: self._refresh())

        self.total = QLabel()
        self.cancel_btn = QPushButton("Annuler")
        self.cancel_btn.setAutoDefault(False)
        self.cancel_btn.clicked.connect(self.reject)
        self.ok_btn = QPushButton("Placer dans la corbeille")
        self.ok_btn.setObjectName("danger")
        self.ok_btn.setAutoDefault(False)
        self.ok_btn.clicked.connect(self.accept)

        buttons = QHBoxLayout()
        buttons.addWidget(self.total, 1)
        buttons.addWidget(self.cancel_btn)
        buttons.addWidget(self.ok_btn)
        layout = QVBoxLayout(self)
        layout.addWidget(title)
        layout.addWidget(note)
        layout.addWidget(self.tree, 1)
        layout.addLayout(buttons)
        retranslate(self)
        self._refresh()

    def selected(self):
        return [
            tr for i, tr in enumerate(self.traces)
            if self.tree.topLevelItem(i).checkState(0) == Qt.Checked
        ]

    def total_bytes(self) -> int:
        return sum(tr.size_bytes for tr in self.selected())

    def _refresh(self):
        chosen = self.selected()
        self.total.setText(t(
            "{n} élément(s) · {size}", n=len(chosen),
            size=_human(self.total_bytes()),
        ))
        self.ok_btn.setEnabled(bool(chosen))
