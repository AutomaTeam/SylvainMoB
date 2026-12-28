"""Parcours ciblé sur une bibliothèque temporaire, sans matériel."""
import os
import sys
from pathlib import Path
from unittest.mock import patch
from ui_walkthrough import QApplication, MainWindow, Qt, pump, sandbox
from PySide6.QtWidgets import QInputDialog, QMessageBox
from banc import demo
from banc.processing import RunRecorder
from banc.storage import load_run
from banc.ui import theme


def check_time_compare(app, window, original, copy, shots):
    """4 graphiques superposés : points bruts, lissage commun, découpe de tous les tirs cochés."""
    compare = window.compare
    saved = {path: path.read_bytes() for path in (original, copy)}
    first = compare.four.plots[0].listDataItems()
    assert compare.tabs.count() == 2 and first
    compare.raw_check.click()
    assert compare.tabs.currentIndex() == 1 and all(p.isVisible() for p in compare.four._raw_items)
    window.resize(1440, 900)
    pump(app, .3)
    if shots:
        window.grab().save(str(shots / "comparaison_bruts.png"))
    compare.four.plots[0].hovered.emit(1.0)
    assert "tr/min" in compare.details.text() and "km/h" in compare.details.text()
    compare.four.regions[2].setRegion((1.0, 3.0))
    assert compare.four.zone() == (1.0, 3.0)
    before = compare._time_rows[0][2].speed_kmh.copy()
    compare.smooth_slider.setValue(20)
    pump(app, .5)
    assert compare._smoothing == 2.0 and compare.four.zone() == (1.0, 3.0)
    assert not (compare._time_rows[0][2].speed_kmh == before).all()
    compare.smooth_reset.click()
    assert compare._smoothing is None and (compare._time_rows[0][2].speed_kmh == before).all()
    compare.raw_check.click()
    if shots:
        pump(app, .3)
        window.grab().save(str(shots / "comparaison_4_graphiques.png"))
    # Un tir plus court que la zone s'arrête à sa dernière impulsion
    expected = [min(3.0, row[2].t[-1] - row[4]) - 1.0 for row in compare._time_rows]
    compare.crop.click()
    pump(app, .3)
    new = [Path(path) for path in compare._selected]
    assert len(new) == 2 and not set(new) & set(saved)
    assert all(path.read_bytes() == data for path, data in saved.items())
    for _, run, result, _, _ in compare._time_rows:
        assert result.t[-1] <= 2.01
        assert run.notes.startswith("Extrait de")
    lengths = [row[2].t[-1] for row in compare._time_rows]
    assert all(abs(a - b) < .15 for a, b in zip(lengths, expected, strict=True)), (lengths, expected)
    for path in new:
        os.remove(path)
    window.ctx.library_changed.emit()


def check_favorites(app, window, shots):
    ctx, analysis = window.ctx, window.analysis
    window.go_to("analysis")
    picker = analysis.run_picker
    paths = [str(run.path) for run in ctx.library_runs()]
    index = picker.findData(paths[-1])
    picker.setCurrentIndex(index)
    picker.activated.emit(index)
    assert str(ctx.run.path) == paths[-1]
    analysis.favorite_button.click()
    assert ctx.run.favorite and picker.itemData(0) == paths[-1] and picker.currentIndex() == 0
    assert [str(run.path) for run in ctx.library_runs()] == paths, "l'ordre de l'historique ne change pas"
    analysis.tabs.setCurrentIndex(1)
    analysis.raw_check.setChecked(True)
    analysis.four.regions[3].setRegion((2.0, 5.0))
    assert ctx.result.zone == (2.0, 5.0) and analysis.zone_region.getRegion() == (2.0, 5.0)
    assert analysis.crop.isVisibleTo(analysis)
    pump(app, .8)
    if shots:
        window.grab().save(str(shots / "analyse_4_graphiques.png"))
    window.go_to("library")
    library = window.library
    library.search.setText("")
    library.source.setCurrentIndex(library.source.count() - 1)
    assert library.table.rowCount() == 1
    library.table.selectRow(0)
    library.toggle_favorites()
    assert library.table.rowCount() == 0 and not ctx.run.favorite
    library.source.setCurrentIndex(0)


def main():
    shots = Path(sys.argv[1]) if len(sys.argv) > 1 else None
    if shots:
        shots.mkdir(parents=True, exist_ok=True)
    app = QApplication([])
    app.setFont(theme.ui_font(10))
    app.setStyleSheet(theme.stylesheet())
    demo.enter(sandbox / "demo")
    demo.generate(demo.SEANCES[:1])
    window = MainWindow()
    window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    window.show()
    ctx = window.ctx
    ctx.sounds.silent = True
    window.go_to("library")
    library = window.library
    library.search.setText("")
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
    check_time_compare(app, window, original, copy, shots)
    check_favorites(app, window, shots)
    ctx.open_run(load_run(copy))
    window.go_to("library")
    library.search.setText("")
    names = [library.table.item(row, 0).data(Qt.ItemDataRole.UserRole) for row in range(library.table.rowCount())]
    library.table.selectRow(names.index(str(copy)))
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
