"""Bouton USB qui envoie Entrée : il commande le tir sans gêner la saisie. Sans matériel."""
from ui_walkthrough import MainWindow, QApplication, Qt, pump
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QMessageBox

from banc.processing import RunRecorder


def main() -> None:
    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    window.show()
    window.activateWindow()
    dashboard, recorder = window.dashboard, window.ctx.recorder
    window.ctx.sounds.silent = True

    def press(widget=None, key=Qt.Key.Key_Return):
        pump(app, .1)
        QTest.keyClick(widget or window.focusWidget() or window, key)
        pump(app, .1)
        return recorder.state == RunRecorder.RECORDING

    assert not press(), "non connecté : aucun tir"
    dashboard.toggle_simulator()
    pump(app, 1)
    for key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
        for focus in (dashboard.run_button, dashboard.port_combo, dashboard.arm_button):
            window.go_to("dashboard")
            focus.setFocus()
            assert press(key=key), "un appui démarre"
            assert recorder.state != RunRecorder.ARMED
            assert not press(key=key), "un seul départ par appui, l'appui suivant arrête"

    # La note : Entrée la valide d'abord, l'appui suivant commande le tir
    window.go_to("dashboard")
    dashboard.notes_edit.setFocus()
    QTest.keyClicks(dashboard.notes_edit, "gicleur 62")
    assert not press() and dashboard.notes_edit.text() == "gicleur 62"
    assert press()
    # Pendant un tir : Entrée arrête depuis une autre page, sauf dans un champ de saisie
    window.go_to("diagnostics")
    window.diagnostics.command.setFocus()
    window.diagnostics.command.setText("PING")
    assert press() and window.diagnostics.command.text() == "", "Entrée envoie la commande"
    window.nav_buttons["diagnostics"].setFocus()
    assert not press()
    for page in ("library", "settings", "analysis", "wiring"):
        window.go_to(page)
        assert not press(), page

    # Une fenêtre de message garde Entrée pour elle
    window.go_to("dashboard")
    box = QMessageBox(window)
    box.open()
    assert not press(box) and not box.isVisible()

    dashboard.open_big_display()
    dashboard.big.activateWindow()
    assert press(dashboard.big)
    assert not press(dashboard.big)
    window.close()
    print("OK")


if __name__ == "__main__":
    main()
