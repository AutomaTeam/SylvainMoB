"""Saisie de la fiche réglage de la mobylette : ce qui a été monté pour un tir."""
from __future__ import annotations

from PySide6.QtWidgets import QDialog, QDialogButtonBox, QFormLayout, QLabel, QLineEdit, QVBoxLayout

from ..setup_sheet import SETUP_FIELDS, clean_setup


class SetupDialog(QDialog):
    """Fiche réglage, avec en option les notes du tir (depuis l'historique)."""

    def __init__(self, setup: dict | None, parent=None, title: str = "Fiche réglage de la mobylette",
                 notes: str | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumWidth(460)
        layout = QVBoxLayout(self)
        layout.setSpacing(10)
        intro = QLabel("Notez ce qui est monté sur la mobylette. Chaque tir garde cette fiche : la page Comparaison "
                       "regroupe les tirs faits avec la même fiche et dit si un changement a vraiment payé. "
                       "Les champs vides sont ignorés.")
        intro.setWordWrap(True)
        intro.setObjectName("Muted")
        layout.addWidget(intro)

        form = QFormLayout()
        form.setHorizontalSpacing(16)
        current = clean_setup(setup)
        self.edits: dict[str, QLineEdit] = {}
        for key, label, _, example in SETUP_FIELDS:
            edit = QLineEdit(current.get(key, ""))
            edit.setPlaceholderText(f"ex. {example}")
            edit.setMaxLength(40)
            self.edits[key] = edit
            form.addRow(label, edit)
        self.notes_edit: QLineEdit | None = None
        if notes is not None:
            self.notes_edit = QLineEdit(notes)
            form.addRow("Notes du tir", self.notes_edit)
        layout.addLayout(form)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Enregistrer")
        buttons.button(QDialogButtonBox.StandardButton.Ok).setProperty("kind", "primary")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Annuler")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def setup(self) -> dict[str, str]:
        return clean_setup({key: edit.text() for key, edit in self.edits.items()})

    def notes(self) -> str:
        return self.notes_edit.text().strip() if self.notes_edit else ""
