"""Parcours ciblé sur une bibliothèque temporaire, sans matériel."""
from unittest.mock import patch
from ui_walkthrough import QApplication, MainWindow, Qt, pump, sandbox
from PySide6.QtWidgets import QInputDialog, QMessageBox
from banc import demo
from banc.processing import RunRecorder


def main():
    app = QApplication([])
    demo.enter(sandbox / "demo")
    demo.generate(demo.SEANCES[:1])
    window = MainWindow()
    window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    window.show()
    ctx = window.ctx
    ctx.sounds.silent = True
    window.go_to("library")
    library = window.library
    library.table.selectRow(0)
    with patch.object(QInputDialog, "getText", return_value=("Essai 72", True)):
        library.rename_selected()
    library.search.setText("essai 72")
    assert library.table.rowCount() == 1
    library.table.selectRow(0)
    library.open_selected()
    original = ctx.run.path
    raw = original.read_bytes()
    analysis = window.analysis
    analysis.zone_region.setRegion((1, 4))
    analysis.zoom.click()
    assert analysis.time_plot.viewRange()[0][1] < 4.2
    analysis.crop.click()
    copy = ctx.run.path
    assert copy != original and original.read_bytes() == raw
    analysis.overlay.click()
    compare = window.compare
    assert compare._selected == [str(copy)]
    compare.select_runs([str(copy), str(original)])
    assert len(compare._rows) == 2
    compare._details_at(ctx.result.peak_power_x)
    assert "N·m" in compare.details.text()
    window.go_to("library")
    library.search.setText("")
    library.table.selectRow(0)
    with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
        library.delete_selected()
    assert not copy.exists() and ctx.run is None
    pump(app, .7)
    assert not copy.exists()
    window.go_to("dashboard")
    window.dashboard.toggle_simulator()
    ctx.link.parser.parse_line("#BUTTON")
    window.dashboard.tick()
    assert ctx.recorder.state == RunRecorder.RECORDING
    pump(app, 1)
    window.usb_shortcut.activated.emit()
    assert ctx.recorder.state == RunRecorder.IDLE
    window.close()
    print("OK")


if __name__ == "__main__":
    main()
