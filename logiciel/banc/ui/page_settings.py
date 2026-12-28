"""Réglages : rouleau et calcul d'inertie, moteur, filtres, corrections, fichiers."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog, QFormLayout, QGridLayout,
                               QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPushButton, QScrollArea, QSpinBox,
                               QVBoxLayout, QWidget)

from pathlib import Path

from ..backup import backup_name, read_backup_config, restore_backup, write_backup
from ..config import MATERIALS, Config, desktop_dir, library_dir
from ..storage import roller_of
from ..tuning import TRANSMISSIONS
from . import theme
from .context import AppContext
from .recompute import count_text, recompute_runs, stale_runs
from .widgets import Banner, card, fr_number, page_header


class _NoWheelDouble(QDoubleSpinBox):
    """Faire défiler la page ne doit jamais modifier un réglage au passage."""

    def wheelEvent(self, event) -> None:
        event.ignore()


class _NoWheelInt(QSpinBox):
    def wheelEvent(self, event) -> None:
        event.ignore()


class _NoWheelCombo(QComboBox):
    def wheelEvent(self, event) -> None:
        event.ignore()


def _double(minimum: float, maximum: float, decimals: int = 1, suffix: str = "", width: int = 120) -> QDoubleSpinBox:
    box = _NoWheelDouble()
    box.setRange(minimum, maximum)
    box.setDecimals(decimals)
    box.setSuffix(f" {suffix}" if suffix else "")
    box.setFixedWidth(width)
    box.setKeyboardTracking(False)
    return box


def _integer(minimum: int, maximum: int, suffix: str = "", width: int = 120) -> QSpinBox:
    box = _NoWheelInt()
    box.setRange(minimum, maximum)
    box.setSuffix(f" {suffix}" if suffix else "")
    box.setFixedWidth(width)
    box.setKeyboardTracking(False)
    return box


def _form() -> QFormLayout:
    form = QFormLayout()
    form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft)
    form.setFormAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
    form.setHorizontalSpacing(16)
    form.setVerticalSpacing(7)
    form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.FieldsStayAtSizeHint)
    return form


def _note(text: str = "") -> QLabel:
    label = QLabel(text)
    label.setObjectName("Faint")
    label.setWordWrap(True)
    return label


class SettingsPage(QWidget):
    def __init__(self, ctx: AppContext) -> None:
        super().__init__()
        self.setObjectName("Page")
        self.ctx = ctx
        self._loading = True

        root = QVBoxLayout(self)
        root.setContentsMargins(22, 16, 22, 16)
        root.setSpacing(10)
        header, _, _ = page_header("Réglages", "Enregistrés automatiquement. Les tirs déjà faits restent recalculables.")
        reset = QPushButton("Valeurs par défaut")
        reset.setProperty("kind", "ghost")
        reset.clicked.connect(self.reset_defaults)
        header.addWidget(reset)
        root.addLayout(header)

        self.banner = Banner("Le cahier des charges ne donne ni l'inertie ni le diamètre du rouleau. Les valeurs ci-dessous "
                             "sont des exemples : renseignez les vôtres, puis cochez la confirmation.")
        root.addWidget(self.banner)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        body = QWidget()
        body.setObjectName("ScrollBody")
        scroll.setWidget(body)
        grid = QGridLayout(body)
        grid.setContentsMargins(0, 0, 8, 0)
        grid.setSpacing(12)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        root.addWidget(scroll, 1)

        grid.addWidget(self._build_roller(), 0, 0, 2, 1)
        grid.addWidget(self._build_engine(), 0, 1)
        grid.addWidget(self._build_filters(), 1, 1)
        grid.addWidget(self._build_firmware(), 2, 0)
        grid.addWidget(self._build_corrections(), 2, 1)
        grid.addWidget(self._build_run(), 3, 0)
        grid.addWidget(self._build_files(), 3, 1)
        grid.addWidget(self._build_backup(), 4, 0, 1, 2)
        grid.setRowStretch(5, 1)

        self.load()
        self._loading = False
        self._saving = False
        self._connect_all()
        # Le plan de montage modifie aussi des réglages (aimants, étincelles, anti-rebonds) :
        # sans relecture, la prochaine modification ici écraserait ses valeurs.
        ctx.config_changed.connect(self._reload_if_external)

    def _reload_if_external(self) -> None:
        if self._saving:
            return
        self._loading = True
        try:
            self.load()
        finally:
            self._loading = False

    # --- Sections -------------------------------------------------------------

    def _build_roller(self) -> QWidget:
        frame, layout = card("Rouleau d'inertie")
        form = _form()
        self.diameter = _double(20, 1000, 1, "mm")
        self.inner = _double(0, 1000, 1, "mm")
        self.length = _double(1, 2000, 1, "mm")
        self.material = _NoWheelCombo()
        self.material.addItems(list(MATERIALS))
        self.material.setFixedWidth(120)
        self.shaft_d = _double(0, 200, 1, "mm")
        self.shaft_l = _double(0, 3000, 1, "mm")
        form.addRow("Diamètre extérieur", self.diameter)
        form.addRow("Diamètre intérieur (0 si plein)", self.inner)
        form.addRow("Longueur", self.length)
        form.addRow("Matière", self.material)
        form.addRow("Diamètre de l'axe", self.shaft_d)
        form.addRow("Longueur de l'axe", self.shaft_l)
        layout.addLayout(form)

        self.computed = QLabel("")
        self.computed.setFont(theme.num_font(10.5))
        self.computed.setStyleSheet(f"color: {theme.BRASS};")
        self.computed.setWordWrap(True)
        layout.addWidget(self.computed)
        use = QPushButton("Reprendre cette inertie calculée")
        use.clicked.connect(self.use_computed)
        layout.addWidget(use)
        calibrate = QPushButton("Mesurer l'inertie par masse tombante...")
        calibrate.setProperty("kind", "primary")
        calibrate.setToolTip("Plus fiable que le calcul : la mesure tient compte de tout ce qui tourne, "
                             "flasques et roulements compris.")
        calibrate.clicked.connect(self.open_calibration)
        layout.addWidget(calibrate)

        form2 = _form()
        self.inertia = _double(0.001, 100, 4, "kg·m²", 140)
        self.extra = _double(0, 100, 4, "kg·m²", 140)
        self.extra.setToolTip("Roue arrière et transmission ramenées au rouleau, si vous les avez estimées.")
        self.pulses = _integer(1, 60)
        self.pulses.setToolTip("1 aimant dans le cahier des charges. 4 aimants régulièrement répartis donnent "
                               "4 fois plus de points de mesure.")
        form2.addRow("Inertie J utilisée dans les calculs", self.inertia)
        form2.addRow("Inertie additionnelle", self.extra)
        form2.addRow("Impulsions par tour (aimants)", self.pulses)
        layout.addLayout(form2)
        self.confirmed = QCheckBox("J'ai vérifié les dimensions de mon rouleau")
        layout.addWidget(self.confirmed)
        layout.addWidget(_note("Formule : J = m/8 × (D² + d²) pour le rouleau, plus son axe. Une erreur de 10 % sur J "
                               "donne 10 % d'erreur sur la puissance : c'est le réglage le plus important du banc."))
        layout.addStretch(1)
        return frame

    def _build_engine(self) -> QWidget:
        frame, layout = card("Moteur et cadrans")
        form = _form()
        self.vehicle = QLineEdit()
        self.vehicle.setFixedWidth(180)
        self.transmission = _NoWheelCombo()
        for key, label in TRANSMISSIONS.items():
            self.transmission.addItem(label, key)
        self.transmission.setToolTip("Oriente les conseils de réglage. La détection automatique ne distingue pas "
                                     "toujours un variateur d'un embrayage qui patine.")
        self.sparks = _double(0.5, 4, 1)
        self.sparks.setToolTip("1 étincelle par tour pour un monocylindre deux-temps.")
        self.gauge_rpm = _integer(2000, 30000, "tr/min")
        self.gauge_red = _integer(1000, 30000, "tr/min")
        self.gauge_speed = _integer(20, 300, "km/h")
        self.gauge_power = _double(1, 50, 1, "ch")
        self.gauge_torque = _double(1, 50, 1, "N·m")
        form.addRow("Véhicule", self.vehicle)
        form.addRow("Transmission", self.transmission)
        form.addRow("Étincelles par tour moteur", self.sparks)
        form.addRow("Cadran régime : maximum", self.gauge_rpm)
        form.addRow("Cadran régime : zone rouge", self.gauge_red)
        form.addRow("Cadran vitesse : maximum", self.gauge_speed)
        form.addRow("Cadran puissance : maximum", self.gauge_power)
        form.addRow("Cadran couple : maximum", self.gauge_torque)
        layout.addLayout(form)
        return frame

    def _build_filters(self) -> QWidget:
        frame, layout = card("Traitement des mesures")
        form = _form()
        self.rpm_min = _integer(100, 5000, "tr/min")
        self.rpm_max = _integer(1000, 40000, "tr/min")
        self.misfire = _integer(50, 5000, "tr/min")
        self.n_eval = _integer(50, 5000, "points")
        self.smoothing = _double(0.1, 3.0, 2, "s")
        self.smoothing.setSingleStep(0.1)
        self.rpm_bin = _integer(10, 1000, "tr/min")
        self.max_power = _double(1, 100, 1, "ch")
        self.max_torque = _double(1, 200, 1, "N·m")
        form.addRow("Régime valide : minimum", self.rpm_min)
        form.addRow("Régime valide : maximum", self.rpm_max)
        form.addRow("Raté d'allumage : chute de", self.misfire)
        form.addRow("Grille temporelle", self.n_eval)
        form.addRow("Fenêtre de lissage", self.smoothing)
        form.addRow("Pas des courbes en régime", self.rpm_bin)
        form.addRow("Puissance vraisemblable jusqu'à", self.max_power)
        form.addRow("Couple vraisemblable jusqu'à", self.max_torque)
        layout.addLayout(form)
        return frame

    def _build_firmware(self) -> QWidget:
        frame, layout = card("Anti-rebond de l'Arduino")
        form = _form()
        self.blank_b = _integer(100, 60000, "µs")
        self.blank_r = _integer(100, 60000, "µs")
        form.addRow("Bougie", self.blank_b)
        form.addRow("Rouleau", self.blank_r)
        layout.addLayout(form)
        self.limits = QLabel("")
        self.limits.setWordWrap(True)
        layout.addWidget(self.limits)
        return frame

    def _build_corrections(self) -> QWidget:
        frame, layout = card("Corrections (facultatives)")
        self.atmos = QCheckBox("Correction atmosphérique DIN 70020")
        layout.addWidget(self.atmos)
        form = _form()
        self.temp = _double(-30, 60, 1, "°C")
        self.pressure = _double(700, 1100, 0, "hPa")
        form.addRow("Température de l'air", self.temp)
        form.addRow("Pression", self.pressure)
        layout.addLayout(form)
        self.losses = QCheckBox("Ajouter les pertes estimées en roue libre")
        layout.addWidget(self.losses)
        self.follow = QCheckBox("Corriger la vitesse du rouleau par le régime quand le capteur décroche")
        self.follow.setToolTip("Quand le rouleau suivait le régime et que sa vitesse saute sans raison, elle est déduite\n"
                               "du régime. Les zones corrigées sont colorées en violet dans Analyse et Comparaison.")
        layout.addWidget(self.follow)
        self.air_sensor = QCheckBox("Prendre la température et la pression du capteur d'air, s'il est branché")
        layout.addWidget(self.air_sensor)
        layout.addWidget(_note("L'air et les pertes désactivés, les résultats suivent exactement les formules du cahier des charges. "
                               "Pour les pertes, laissez le rouleau ralentir plusieurs secondes après le tir, gaz coupés."))
        return frame

    def _build_run(self) -> QWidget:
        frame, layout = card("Tir automatique")
        form = _form()
        self.auto_start = _double(1, 100, 1, "km/h")
        self.auto_stop = _double(0.5, 30, 1, "s")
        self.preroll = _double(0, 10, 1, "s")
        self.max_run = _integer(5, 600, "s")
        form.addRow("Démarre au-dessus de", self.auto_start)
        form.addRow("S'arrête après une décélération de", self.auto_stop)
        form.addRow("Temps conservé avant le départ", self.preroll)
        form.addRow("Durée maximale", self.max_run)
        layout.addLayout(form)
        return frame

    def _build_backup(self) -> QWidget:
        frame, layout = card("Sauvegarde")
        layout.addWidget(_note("Tous les réglages, le plan de montage et tous les tirs dans un seul zip sur le "
                               "Bureau : pour changer de PC ou se protéger d'une panne. La restauration ajoute les "
                               "tirs absents, sans jamais remplacer un tir déjà là."))
        row = QHBoxLayout()
        save = QPushButton("Tout sauvegarder")
        save.clicked.connect(self.make_backup)
        restore = QPushButton("Restaurer une sauvegarde...")
        restore.setProperty("kind", "ghost")
        restore.clicked.connect(self.restore_backup)
        row.addWidget(save)
        row.addWidget(restore)
        row.addStretch(1)
        layout.addLayout(row)
        return frame

    def make_backup(self) -> Path | None:
        try:
            path, count = write_backup(desktop_dir() / backup_name(), self.ctx.cfg, library_dir())
        except OSError as exc:
            QMessageBox.warning(self, "Sauvegarde", f"Écriture impossible sur le Bureau : {exc}")
            return None
        self.ctx.toast.emit(f"Sauvegarde sur le Bureau : {path.name} ({count_text(count)})")
        return path

    def restore_backup(self, path: str = "", confirm: bool = True) -> str:
        if not path:
            path, _ = QFileDialog.getOpenFileName(self, "Restaurer une sauvegarde", str(desktop_dir()),
                                                  "Sauvegarde du banc (sauvegarde_banc_*.zip *.zip)")
            if not path:
                return ""
        try:
            _, count = read_backup_config(Path(path))
        except ValueError as exc:
            QMessageBox.warning(self, "Restaurer une sauvegarde", str(exc))
            return ""
        if confirm:
            answer = QMessageBox.question(
                self, "Restaurer une sauvegarde",
                f"Remplacer tous les réglages et le plan de montage par ceux de la sauvegarde, et ajouter ses "
                f"{count} tirs à l'historique ? Les tirs déjà présents sont gardés tels quels.")
            if answer != QMessageBox.StandardButton.Yes:
                return ""
        restored = restore_backup(Path(path), library_dir())
        # Le même objet, mis à jour : les pages gardent leur référence aux réglages
        for name, value in restored.cfg.to_dict().items():
            setattr(self.ctx.cfg, name, value)
        self.ctx.save_config()
        self.ctx.library_changed.emit()
        message = (f"Sauvegarde restaurée : réglages remis, {count_text(restored.added)} ajouté"
                   f"{'s' if restored.added > 1 else ''}"
                   + (f", {restored.skipped} déjà présent{'s' if restored.skipped > 1 else ''}"
                      if restored.skipped else "") + ".")
        self.ctx.toast.emit(message)
        return message

    def _build_files(self) -> QWidget:
        frame, layout = card("Fichiers")
        row = QHBoxLayout()
        self.csv_dir = QLineEdit()
        self.csv_dir.setPlaceholderText(f"Bureau ({desktop_dir()})")
        self.csv_dir.setReadOnly(True)
        choose = QPushButton("Choisir...")
        choose.clicked.connect(self.choose_folder)
        restore = QPushButton("Bureau")
        restore.setProperty("kind", "ghost")
        restore.clicked.connect(self.reset_folder)
        row.addWidget(self.csv_dir, 1)
        row.addWidget(choose)
        row.addWidget(restore)
        layout.addWidget(QLabel("Dossier des fichiers tir_dyno_AAAA-MM-JJ_HHMM"))
        layout.addLayout(row)
        self.also_xlsx = QCheckBox("Créer aussi un classeur Excel à chaque tir")
        self.also_xlsx.setToolTip("Le CSV du cahier des charges utilise des virgules : un Excel français "
                                  "l'ouvre sur une seule colonne. Le classeur s'ouvre directement, avec ses graphiques.")
        layout.addWidget(self.also_xlsx)
        self.sounds_check = QCheckBox("Signaux sonores")
        self.sounds_check.setToolTip("Un bip à l'armement, au début et à la fin du tir, à la fin du repos du moteur "
                                     "et à chaque nouvelle alerte de montage : utile depuis la selle.")
        layout.addWidget(self.sounds_check)
        return frame

    # --- Chargement et enregistrement -----------------------------------------

    def _bindings(self):
        return [
            (self.diameter, "roller_diameter_mm"), (self.inner, "roller_inner_diameter_mm"),
            (self.length, "roller_length_mm"), (self.shaft_d, "shaft_diameter_mm"),
            (self.shaft_l, "shaft_length_mm"), (self.inertia, "roller_inertia"), (self.extra, "extra_inertia"),
            (self.pulses, "pulses_per_rev"), (self.sparks, "sparks_per_rev"), (self.gauge_rpm, "gauge_rpm_max"),
            (self.gauge_red, "gauge_rpm_red"), (self.gauge_speed, "gauge_speed_max"),
            (self.gauge_power, "gauge_power_max"), (self.gauge_torque, "gauge_torque_max"),
            (self.rpm_min, "rpm_min"), (self.rpm_max, "rpm_max"), (self.misfire, "misfire_drop_rpm"),
            (self.n_eval, "n_eval"), (self.smoothing, "smoothing_s"), (self.rpm_bin, "rpm_bin"),
            (self.max_power, "max_plausible_power_ch"), (self.max_torque, "max_plausible_torque_nm"),
            (self.blank_b, "blanking_bougie_us"), (self.blank_r, "blanking_rouleau_us"),
            (self.temp, "atmos_temp_c"), (self.pressure, "atmos_pressure_hpa"),
            (self.auto_start, "auto_start_kmh"), (self.auto_stop, "auto_stop_coast_s"),
            (self.preroll, "preroll_s"), (self.max_run, "max_run_s"),
        ]

    def load(self) -> None:
        cfg = self.ctx.cfg
        for widget, name in self._bindings():
            widget.setValue(getattr(cfg, name))
        self.material.setCurrentText(cfg.roller_material)
        self.transmission.setCurrentIndex(max(self.transmission.findData(cfg.transmission), 0))
        self.vehicle.setText(cfg.vehicle_name)
        self.confirmed.setChecked(cfg.roller_confirmed)
        self.atmos.setChecked(cfg.atmos_enabled)
        self.losses.setChecked(cfg.losses_enabled)
        self.follow.setChecked(cfg.follow_engine)
        self.also_xlsx.setChecked(cfg.also_xlsx)
        self.sounds_check.setChecked(cfg.sounds_enabled)
        self.air_sensor.setChecked(cfg.atmos_from_sensor)
        self.csv_dir.setText(cfg.csv_dir)
        self._refresh_computed()

    def _connect_all(self) -> None:
        for widget, _ in self._bindings():
            widget.valueChanged.connect(self.save)
        self.material.currentTextChanged.connect(self.save)
        self.transmission.currentIndexChanged.connect(self.save)
        self.vehicle.editingFinished.connect(self.save)
        for box in (self.confirmed, self.atmos, self.losses, self.also_xlsx, self.air_sensor, self.sounds_check):
            box.toggled.connect(self.save)

    def save(self, *_args) -> None:
        if self._loading:
            return
        cfg = self.ctx.cfg
        previous_blanking = (cfg.blanking_bougie_us, cfg.blanking_rouleau_us)
        for widget, name in self._bindings():
            setattr(cfg, name, widget.value())
        cfg.roller_material = self.material.currentText()
        cfg.transmission = self.transmission.currentData() or "auto"
        cfg.vehicle_name = self.vehicle.text().strip() or "Mobylette"
        cfg.roller_confirmed = self.confirmed.isChecked()
        cfg.atmos_enabled = self.atmos.isChecked()
        cfg.losses_enabled = self.losses.isChecked()
        cfg.follow_engine = self.follow.isChecked()
        cfg.also_xlsx = self.also_xlsx.isChecked()
        cfg.sounds_enabled = self.sounds_check.isChecked()
        cfg.atmos_from_sensor = self.air_sensor.isChecked()
        cfg.csv_dir = self.csv_dir.text().strip()
        self._refresh_computed()
        self._saving = True
        try:
            self.ctx.save_config()
        finally:
            self._saving = False
        if self.ctx.link.connected and previous_blanking != (cfg.blanking_bougie_us, cfg.blanking_rouleau_us):
            self.ctx.link.apply_blanking(cfg)

    def _refresh_computed(self) -> None:
        cfg = self.ctx.cfg
        preview = Config.from_dict(cfg.to_dict())
        preview.roller_diameter_mm = self.diameter.value()
        preview.roller_inner_diameter_mm = self.inner.value()
        preview.roller_length_mm = self.length.value()
        preview.roller_material = self.material.currentText()
        preview.shaft_diameter_mm = self.shaft_d.value()
        preview.shaft_length_mm = self.shaft_l.value()
        preview.pulses_per_rev = self.pulses.value()
        preview.sparks_per_rev = self.sparks.value()
        preview.blanking_bougie_us = self.blank_b.value()
        preview.blanking_rouleau_us = self.blank_r.value()
        self._computed_inertia, mass = preview.computed_inertia()
        self.computed.setText(f"Géométrie : J = {fr_number(self._computed_inertia, 4)} kg·m²,  "
                              f"masse = {fr_number(mass, 1)} kg")
        self.banner.setVisible(not self.confirmed.isChecked())

        speed_limit = preview.speed_limit_kmh()
        rpm_limit = preview.rpm_limit()
        color = theme.ERROR if speed_limit < 80 or rpm_limit < 12000 else theme.MUTED
        text = (f"Ces valeurs coupent les impulsions au-delà de {fr_number(rpm_limit, 0)} tr/min "
                f"et de {fr_number(speed_limit, 0)} km/h.")
        if speed_limit < 80:
            text += " La limite de vitesse est basse : réduisez l'anti-rebond rouleau."
        if rpm_limit < 12000:
            text += " La limite de régime est basse : réduisez l'anti-rebond bougie."
        self.limits.setText(text)
        self.limits.setStyleSheet(f"color: {color}; font-size: 9pt;")

    def open_calibration(self) -> None:
        from .page_calibration import CalibrationDialog
        dialog = CalibrationDialog(self.ctx, self)
        if dialog.exec() and dialog.measured:
            self.ctx.cfg.inertia_measured = True
            self.inertia.setValue(dialog.measured)
            self.save()
            self.ctx.toast.emit(f"Inertie mesurée enregistrée : {fr_number(dialog.measured, 4)} kg·m²")
            self.offer_recompute()

    def offer_recompute(self) -> None:
        """Les tirs déjà faits gardent l'ancienne inertie tant qu'ils ne sont pas recalculés."""
        roller = roller_of(self.ctx.cfg.to_dict())
        stale = [run for run in stale_runs(self.ctx, self.ctx.library_runs())
                 if roller_of(run.config) != roller]
        if not stale:
            return
        answer = QMessageBox.question(
            self, "Recalculer l'historique",
            f"{count_text(len(stale))} de l'historique {'ont' if len(stale) > 1 else 'a'} été "
            f"calculé{'s' if len(stale) > 1 else ''} avec l'ancien rouleau. Les recalculer avec la nouvelle inertie ?\n\n"
            "Les impulsions brutes sont conservées : seules les puissances changent. Sans recalcul, ces tirs ne se "
            "comparent plus aux prochains.")
        if answer == QMessageBox.StandardButton.Yes:
            recompute_runs(self, self.ctx, stale)

    def use_computed(self) -> None:
        self.inertia.setValue(self._computed_inertia)

    def choose_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Dossier des CSV", self.csv_dir.text() or str(desktop_dir()))
        if folder:
            self.csv_dir.setText(folder)
            self.save()

    def reset_folder(self) -> None:
        self.csv_dir.setText("")
        self.save()

    def reset_defaults(self) -> None:
        answer = QMessageBox.question(self, "Valeurs par défaut",
                                      "Remettre tous les réglages à leurs valeurs par défaut, y compris les "
                                      "dimensions du rouleau ?")
        if answer != QMessageBox.StandardButton.Yes:
            return
        fresh = Config()
        fresh.last_port = self.ctx.cfg.last_port
        fresh.current_setup = self.ctx.cfg.current_setup  # la fiche de la mobylette n'est pas un réglage du banc
        self.ctx.cfg = fresh
        self._loading = True
        self.load()
        self._loading = False
        self.ctx.save_config()
        if self.ctx.link.connected:
            self.ctx.link.apply_blanking(fresh)
