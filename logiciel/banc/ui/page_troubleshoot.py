"""Dépannage : vérification guidée du montage, et recherche de panne par questions."""
from __future__ import annotations

import html
import logging
import math
import os
import subprocess
import time
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from .. import config as config_module
from ..commissioning import check_record, milestones
from ..diagnostics import AUTOTEST_COMMAND, AUTOTEST_STOP
from ..installation import Installation, apply_fix, causes_for
from ..plan_history import snapshot
from ..health import DEFAULT_LIMITS, LEARN_MIN_WINDOWS, LIMIT_LABELS, learn_baseline, limits
from ..processing import pulse_rate
from ..simulator import SimFaults
from ..support import build_bundle, bundle_name, recent_stream
from ..troubleshoot import (
    HAND_TURNS,
    STEPS,
    TREES,
    Counters,
    Issue,
    Measurement,
    StepResult,
    causes_of,
    evaluate,
    evaluate_link,
    evaluate_plan,
    trees_for,
    instruction_text,
    node_text,
)
from . import theme
from .context import AppContext
from .page_settings import _NoWheelCombo
from .widgets import card, page_header

LEVEL_COLORS = {"ok": theme.OK, "info": theme.SPEED, "warn": theme.WARN, "error": theme.ERROR}
STATUS_MARKS = {"ok": "✓", "warn": "!", "error": "✕"}

# Pannes que le simulateur sait reproduire, pour découvrir l'assistant sans matériel
SIM_FAULTS: dict[str, tuple[str, SimFaults]] = {
    "aucune": ("Aucune panne", SimFaults()),
    "doubles": ("Étincelles comptées en double", SimFaults(double_spark=0.5)),
    "bruit": ("Parasites d'allumage sur le rouleau", SimFaults(spark_noise_roller=0.4)),
    "aimant": ("Aimant mal vu : impulsions manquées", SimFaults(missed_roller=0.35)),
    "rouleau_muet": ("Capteur rouleau muet", SimFaults(missed_roller=1.0)),
    "bougie_muette": ("Aucun signal bougie", SimFaults(misfire=1.0)),
    "secteur": ("Ronflement 50 Hz sur le rouleau (masse débranchée)", SimFaults(hum_r_hz=50.0)),
    "resets": ("Redémarrages de l'UNO, moteur tournant", SimFaults(resets_per_min=20.0)),
}
REV_SCRIPT = [(0.3, 0.0), (2.5, 0.9), (1.5, 0.0), (2.5, 1.0), (3.0, 0.0)]
BENCH_STATES = {"arret": "moteur arrêté", "ralenti": "moteur tournant, rouleau immobile",
                "charge": "moteur tournant, rouleau entraîné", "autotest": "autotest en cours"}
HOME, WIZARD, TREE, ALERTS = range(4)


def _rich(text: str, color: str | None = None, bold: bool = False) -> str:
    style = f"color:{color};" if color else ""
    style += "font-weight:600;" if bold else ""
    return f'<span style="{style}">{html.escape(text)}</span>'


class TroubleshootPage(QWidget):
    def __init__(self, ctx: AppContext) -> None:
        super().__init__()
        self.setObjectName("Page")
        self.ctx = ctx
        self.results: dict[str, StepResult] = {}
        self.step_index = 0
        self.tree_key = ""
        self.node_key = ""
        self.history: list[tuple[str, str]] = []
        # Mesure en cours
        self.measuring = False
        self._settle_until = 0.0
        self._started = 0.0
        self._before: Counters | None = None
        self._start_us = 0

        root = QVBoxLayout(self)
        root.setContentsMargins(22, 16, 22, 16)
        root.setSpacing(10)
        header, _, _ = page_header("Dépannage", "Vérifier le montage pas à pas, ou trouver la cause d'un problème.")
        support = QPushButton("Paquet pour demander de l'aide")
        support.setProperty("kind", "ghost")
        support.setToolTip("Rassemble dans un zip sur le Bureau le plan de montage, les réglages, les derniers tirs, "
                           "les alertes et le journal : à envoyer à la personne qui vous aide.")
        support.clicked.connect(self.make_support_bundle)
        header.addWidget(support)
        plan = QPushButton("Plan de montage")
        plan.setProperty("kind", "ghost")
        plan.clicked.connect(lambda: ctx.navigate.emit("wiring"))
        header.addWidget(plan)
        root.addLayout(header)

        body = QHBoxLayout()
        body.setSpacing(12)
        root.addLayout(body, 1)

        # Colonne de gauche : menu
        left = QVBoxLayout()
        left.setSpacing(12)
        watch_frame, watch_layout = card("Surveillance en direct")
        self.watch_text = QLabel("")
        self.watch_text.setWordWrap(True)
        self.watch_text.setTextFormat(Qt.TextFormat.RichText)
        watch_layout.addWidget(self.watch_text)
        self.watch_button = QPushButton("Voir le détail")
        self.watch_button.clicked.connect(self.show_alerts)
        watch_layout.addWidget(self.watch_button)
        left.addWidget(watch_frame)
        guided_frame, guided_layout = card("Vérification guidée")
        intro = QLabel("Le banc passe par des états connus, et chaque mesure est comparée à votre plan de montage.")
        intro.setObjectName("Muted")
        intro.setWordWrap(True)
        guided_layout.addWidget(intro)
        self.step_buttons: list[QPushButton] = []
        for index, step in enumerate(STEPS):
            button = QPushButton()
            button.setProperty("kind", "ghost")
            button.setStyleSheet("text-align: left; padding: 6px 10px;")
            button.clicked.connect(lambda _c=False, i=index: self.open_step(i))
            self.step_buttons.append(button)
            guided_layout.addWidget(button)
        restart = QPushButton("Commencer la vérification")
        restart.setProperty("kind", "primary")
        restart.clicked.connect(self.start_wizard)
        guided_layout.addWidget(restart)
        left.addWidget(guided_frame)

        trees_frame, trees_layout = card("J'ai un problème")
        for key, tree in TREES.items():
            button = QPushButton(tree.title)
            button.setStyleSheet("text-align: left; padding: 6px 10px;")
            button.clicked.connect(lambda _c=False, k=key: self.open_tree(k))
            trees_layout.addWidget(button)
        left.addWidget(trees_frame)

        self.sim_frame, sim_layout = card("Panne simulée")
        sim_note = QLabel("Avec le simulateur, reproduisez une panne pour voir comment l'assistant la trouve.")
        sim_note.setObjectName("Faint")
        sim_note.setWordWrap(True)
        sim_layout.addWidget(sim_note)
        self.sim_combo = _NoWheelCombo()
        for key, (label, _) in SIM_FAULTS.items():
            self.sim_combo.addItem(label, key)
        self.sim_combo.currentIndexChanged.connect(self._apply_sim_fault)
        sim_layout.addWidget(self.sim_combo)
        left.addWidget(self.sim_frame)
        left.addStretch(1)
        left_box = QWidget()
        left_box.setLayout(left)
        left_box.setFixedWidth(330)
        body.addWidget(left_box)

        # Colonne de droite : contenu
        content_frame, content_layout = card(None)
        self.stack = QStackedWidget()
        content_layout.addWidget(self.stack)
        body.addWidget(content_frame, 1)

        self.stack.addWidget(self._build_home())
        self.stack.addWidget(self._build_wizard())
        self.stack.addWidget(self._build_tree())
        self.stack.addWidget(self._build_alerts())
        self.stack.setCurrentIndex(HOME)
        self._alerts_revision = -1
        self._refresh_step_buttons()
        self.refresh_milestones()
        ctx.config_changed.connect(self.refresh_milestones)
        ctx.library_changed.connect(self.refresh_milestones)
        ctx.health_changed.connect(self._refresh_alerts)
        ctx.show_alerts.connect(self.show_alerts)
        self.tick()

    # --- Construction ------------------------------------------------------------

    def _build_home(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(4, 4, 4, 4)
        title = QLabel("Par où commencer ?")
        title.setObjectName("CardTitle")
        layout.addWidget(title)
        text = QLabel(
            "<p><b>Premier montage, ou après une modification :</b> lancez la <b>vérification guidée</b>. En sept "
            "étapes et cinq minutes, elle contrôle le plan, l'Arduino, les capteurs au repos, le rouleau tourné à la "
            "main, le ralenti puis quelques coups de gaz.</p>"
            "<p><b>Un problème précis :</b> choisissez-le dans « J'ai un problème ». Quelques questions simples, avec "
            "les valeurs à mesurer au multimètre calculées pour votre montage, mènent à la cause.</p>"
            "<p>Dans les deux cas, les causes proposées sont classées d'après votre <b>plan de montage</b> "
            "(page Câblage) : plus il est fidèle, plus l'assistant vise juste.</p>")
        text.setWordWrap(True)
        text.setTextFormat(Qt.TextFormat.RichText)
        layout.addWidget(text)
        start = QPushButton("Commencer la vérification guidée")
        start.setProperty("kind", "primary")
        start.clicked.connect(self.start_wizard)
        layout.addWidget(start, 0, Qt.AlignmentFlag.AlignLeft)
        layout.addSpacing(14)
        self.milestones_title = QLabel("Mise en service")
        self.milestones_title.setObjectName("CardTitle")
        layout.addWidget(self.milestones_title)
        self.milestones_box = QVBoxLayout()
        self.milestones_box.setSpacing(6)
        layout.addLayout(self.milestones_box)
        layout.addStretch(1)
        return page

    def _build_alerts(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(10)
        title = QLabel("Surveillance du montage en direct")
        title.setObjectName("CardTitle")
        layout.addWidget(title)
        intro = QLabel("Pendant que vous utilisez le banc, le logiciel analyse les signaux toutes les quatre secondes "
                       "et recherche les signatures d'un problème de montage : parasites d'allumage, entrée en l'air, "
                       "impulsions doublées ou manquées, redémarrages de l'UNO, plafond de l'anti-rebond. Une alerte "
                       "doit se confirmer deux fois avant d'apparaître, et disparaît trente secondes après la fin du "
                       "problème.")
        intro.setObjectName("Muted")
        intro.setWordWrap(True)
        layout.addWidget(intro)
        self.alerts_state = QLabel("")
        self.alerts_state.setObjectName("Readout")
        self.alerts_state.setTextFormat(Qt.TextFormat.RichText)
        layout.addWidget(self.alerts_state)
        self.alerts_box = QVBoxLayout()
        self.alerts_box.setSpacing(10)
        layout.addLayout(self.alerts_box)
        nav = QHBoxLayout()
        guided = QPushButton("Lancer la vérification guidée")
        guided.clicked.connect(self.start_wizard)
        support = QPushButton("Paquet pour demander de l'aide")
        support.clicked.connect(self.make_support_bundle)
        replay = QPushButton("Relire un paquet d'aide...")
        replay.setProperty("kind", "ghost")
        replay.setToolTip("Rejoue le flux brut et les tirs d'un paquet d'aide reçu : chaque alerte, chaque grandeur "
                          "comparée à son seuil.")
        replay.clicked.connect(self.open_bundle_replay)
        nav.addWidget(guided)
        nav.addWidget(support)
        nav.addWidget(replay)
        nav.addStretch(1)
        layout.addLayout(nav)
        # Apprentissage du bruit normal du banc
        learn_title = QLabel("Adapter la surveillance à votre banc")
        learn_title.setObjectName("CardTitle")
        layout.addSpacing(8)
        layout.addWidget(learn_title)
        self.learn_text = QLabel("")
        self.learn_text.setWordWrap(True)
        self.learn_text.setTextFormat(Qt.TextFormat.RichText)
        layout.addWidget(self.learn_text)
        learn_row = QHBoxLayout()
        self.learn_button = QPushButton("Apprendre le bruit normal de mon banc")
        self.learn_button.setToolTip("Montage vérifié et sain : faites tourner le moteur au ralenti puis entraînez le "
                                     "rouleau pendant une minute, puis cliquez.")
        self.learn_button.clicked.connect(self.learn_noise)
        self.forget_button = QPushButton("Revenir aux seuils d'origine")
        self.forget_button.setProperty("kind", "ghost")
        self.forget_button.clicked.connect(self.forget_noise)
        learn_row.addWidget(self.learn_button)
        learn_row.addWidget(self.forget_button)
        learn_row.addStretch(1)
        layout.addLayout(learn_row)
        layout.addStretch(1)
        return page

    def _refresh_learning(self) -> None:
        cfg, health = self.ctx.cfg, self.ctx.health
        baseline = cfg.health_baseline or {}
        current = limits(cfg)
        raised = [f"{LIMIT_LABELS[k]} {DEFAULT_LIMITS[k] * 100:.0f} → {v * 100:.0f} %"
                  for k, v in current.items() if v > DEFAULT_LIMITS[k] + 1e-9]
        if baseline:
            text = (f"Seuils appris le {html.escape(str(baseline.get('date', '?')))} sur "
                    f"{baseline.get('windows', '?')} fenêtres de mesure"
                    + (" : " + html.escape(" ; ".join(raised)) + "." if raised else " : seuils d'origine gardés."))
        else:
            text = ("Les seuils d'alerte ont été réglés sur un banc simulé. Une fois la vérification guidée réussie, "
                    "faites tourner le moteur au ralenti puis entraînez le rouleau pendant une minute : le logiciel "
                    "apprendra le bruit normal de votre montage et ne criera plus au loup.")
        windows = len(health.samples)
        plural = "s" if windows > 1 else ""
        text += (f'<br><span style="color:{theme.FAINT}">{windows} fenêtre{plural} moteur en marche '
                 f"disponible{plural} (au moins {LEARN_MIN_WINDOWS}).</span>")
        self.learn_text.setText(text)
        self.learn_button.setEnabled(windows >= LEARN_MIN_WINDOWS)
        self.forget_button.setVisible(bool(baseline))

    def learn_noise(self, confirm: bool = True) -> str:
        health = self.ctx.health
        errors = [a for a in health.active if a.issue.level == "error"]
        if errors and confirm:
            answer = QMessageBox.question(
                self, "Apprendre le bruit normal",
                f"Une alerte est en cours (« {errors[0].issue.title} »). Apprendre maintenant ferait passer ce défaut "
                "pour du bruit normal.\n\nApprendre quand même ?")
            if answer != QMessageBox.StandardButton.Yes:
                return ""
        result = learn_baseline(list(health.samples), datetime.now().strftime("%d/%m/%Y %H:%M"))
        if result.ok:
            self.ctx.cfg.health_baseline = result.baseline
            self.ctx.save_config()
            health.reset_learning_windows()
        self._refresh_learning()
        if confirm:
            QMessageBox.information(self, "Apprendre le bruit normal", result.message)
        return result.message

    def forget_noise(self) -> None:
        self.ctx.cfg.health_baseline = {}
        self.ctx.save_config()
        self._refresh_learning()
        self.ctx.toast.emit("Seuils de la surveillance remis à leurs valeurs d'origine.")

    def _build_wizard(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(10)
        self.step_title = QLabel("")
        self.step_title.setObjectName("CardTitle")
        layout.addWidget(self.step_title)
        self.step_text = QLabel("")
        self.step_text.setWordWrap(True)
        self.step_text.setTextFormat(Qt.TextFormat.RichText)
        layout.addWidget(self.step_text)
        self.live = QLabel("")
        self.live.setObjectName("Readout")
        self.live.setTextFormat(Qt.TextFormat.RichText)
        layout.addWidget(self.live)
        self.progress = QProgressBar()
        self.progress.setRange(0, 1000)
        self.progress.setTextVisible(False)
        self.progress.hide()
        layout.addWidget(self.progress)

        buttons = QHBoxLayout()
        self.prev_button = QPushButton("Étape précédente")
        self.prev_button.setProperty("kind", "ghost")
        self.prev_button.clicked.connect(lambda: self.open_step(self.step_index - 1))
        self.skip_button = QPushButton("Passer")
        self.skip_button.setProperty("kind", "ghost")
        self.skip_button.setToolTip("Passer à l'étape suivante sans la valider.")
        self.skip_button.clicked.connect(lambda: self.open_step(self.step_index + 1))
        self.action_button = QPushButton("Mesurer")
        self.action_button.setProperty("kind", "primary")
        self.action_button.clicked.connect(self.run_step)
        self.done_button = QPushButton("Terminé")
        self.done_button.setProperty("kind", "primary")
        self.done_button.clicked.connect(self.finish_measure)
        self.cancel_button = QPushButton("Annuler")
        self.cancel_button.clicked.connect(self.cancel_measure)
        self.next_button = QPushButton("Étape suivante")
        self.next_button.setProperty("kind", "primary")
        self.next_button.clicked.connect(lambda: self.open_step(self.step_index + 1))
        buttons.addWidget(self.prev_button)
        buttons.addStretch(1)
        for button in (self.skip_button, self.cancel_button, self.action_button, self.done_button, self.next_button):
            buttons.addWidget(button)
        layout.addLayout(buttons)

        self.result_title = QLabel("")
        self.result_title.setWordWrap(True)
        self.result_title.setTextFormat(Qt.TextFormat.RichText)
        layout.addWidget(self.result_title)
        self.issues_box = QVBoxLayout()
        self.issues_box.setSpacing(10)
        layout.addLayout(self.issues_box)
        layout.addStretch(1)
        return page

    def _build_tree(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(10)
        self.tree_title = QLabel("")
        self.tree_title.setObjectName("CardTitle")
        layout.addWidget(self.tree_title)
        self.tree_path = QLabel("")
        self.tree_path.setObjectName("Faint")
        self.tree_path.setWordWrap(True)
        layout.addWidget(self.tree_path)
        self.tree_text = QLabel("")
        self.tree_text.setWordWrap(True)
        self.tree_text.setTextFormat(Qt.TextFormat.RichText)
        self.tree_text.setStyleSheet("font-size: 11pt;")
        layout.addWidget(self.tree_text)
        self.tree_hint = QLabel("")
        self.tree_hint.setObjectName("Readout")
        self.tree_hint.setTextFormat(Qt.TextFormat.RichText)
        layout.addWidget(self.tree_hint)
        self.options_box = QVBoxLayout()
        self.options_box.setSpacing(6)
        layout.addLayout(self.options_box)
        self.tree_causes = QLabel("")
        self.tree_causes.setWordWrap(True)
        self.tree_causes.setTextFormat(Qt.TextFormat.RichText)
        layout.addWidget(self.tree_causes)
        nav = QHBoxLayout()
        self.back_button = QPushButton("Question précédente")
        self.back_button.setProperty("kind", "ghost")
        self.back_button.clicked.connect(self.tree_back)
        restart = QPushButton("Recommencer")
        restart.setProperty("kind", "ghost")
        restart.clicked.connect(lambda: self.open_tree(self.tree_key))
        self.tree_plan = QPushButton("Voir le plan de montage")
        self.tree_plan.clicked.connect(lambda: self.ctx.navigate.emit("wiring"))
        self.tree_guided = QPushButton("Lancer la vérification guidée")
        self.tree_guided.clicked.connect(self.start_wizard)
        nav.addWidget(self.back_button)
        nav.addWidget(restart)
        nav.addStretch(1)
        nav.addWidget(self.tree_plan)
        nav.addWidget(self.tree_guided)
        layout.addLayout(nav)
        layout.addStretch(1)
        return page

    # --- Utilitaires ---------------------------------------------------------------

    @property
    def inst(self) -> Installation:
        return Installation.from_dict(self.ctx.cfg.installation)

    @property
    def busy(self) -> bool:
        return self.measuring

    def _clear(self, layout) -> None:
        while layout.count():
            item = layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                # Masqué et détaché tout de suite : deleteLater seul le laisserait affiché un instant
                widget.hide()
                widget.setParent(None)
                widget.deleteLater()
            elif item.layout() is not None:
                self._clear(item.layout())

    def _rates(self) -> tuple[float, float]:
        link = self.ctx.link
        if not link.connected:
            return 0.0, 0.0
        t_b, t_r = link.store.tail(240)
        now = link.store.latest_us
        return pulse_rate(t_b, now), pulse_rate(t_r, now)

    def _live_text(self) -> str:
        link = self.ctx.link
        if not link.connected:
            return _rich("Arduino non connecté", theme.FAINT)
        cfg = self.ctx.cfg
        rate_b, rate_r = self._rates()
        rpm = rate_b * 60.0 / max(cfg.sparks_per_rev, 0.1)
        speed = rate_r / max(cfg.pulses_per_rev, 1) * math.pi * cfg.roller_diameter_mm / 1000.0 * 3.6
        stats = link.stats
        spark, roller = ("D3", "D2") if self.inst.ardyno else ("D2", "D3")
        parts = [f'<span style="color:{theme.RPM}">{spark}</span> {rate_b:.0f} Hz · {rpm:.0f} tr/min',
                 f'<span style="color:{theme.SPEED}">{roller}</span> {rate_r:.1f} Hz · {speed:.1f} km/h'.replace(".", ","),
                 f"rejetés {stats.rejected_b} / {stats.rejected_r}",
                 f'<span style="color:{theme.ERROR if stats.resets else theme.MUTED}">redémarrages {stats.resets}</span>']
        return "&nbsp;&nbsp;·&nbsp;&nbsp;".join(parts)

    # --- Simulateur ------------------------------------------------------------------

    def _virtual(self):
        link = self.ctx.link
        return link.virtual if link.connected and link.simulated else None

    def _apply_sim_fault(self) -> None:
        virtual = self._virtual()
        if virtual is not None:
            virtual.bench.faults = SIM_FAULTS[self.sim_combo.currentData()][1]

    def _play_scenario(self, scenario: str) -> None:
        virtual = self._virtual()
        if virtual is None:
            return
        bench = virtual.bench
        if scenario in ("autotest", "stop"):
            virtual.play_script([])
            bench.stop_engine()
            bench.omega = 0.0
        elif scenario == "hand":
            virtual.play_script([])
            bench.hand_spin(HAND_TURNS, 0.8)
        elif scenario == "idle":
            virtual.play_script([])
            bench.omega = 0.0
        elif scenario == "rev":
            bench.omega = 0.0
            virtual.play_script(REV_SCRIPT)

    def _scenario_over(self, scenario: str) -> bool:
        virtual = self._virtual()
        if virtual is None:
            return False
        if scenario == "hand":
            return not virtual.bench.hand_spinning
        if scenario == "rev":
            return not virtual.script_active
        return False

    def _restore_simulator(self) -> None:
        virtual = self._virtual()
        if virtual is not None:
            virtual.play_script([])

    # --- Vérification guidée ----------------------------------------------------------

    def start_wizard(self) -> None:
        self.cancel_measure()
        self.results.clear()
        self._refresh_step_buttons()
        self.open_step(0)

    def open_step(self, index: int) -> None:
        if self.measuring:
            self.cancel_measure()
        self.stack.setCurrentIndex(WIZARD)
        if index >= len(STEPS):
            self._show_summary()
            return
        self.step_index = max(index, 0)
        step = STEPS[self.step_index]
        self.step_title.setText(f"Étape {self.step_index + 1} sur {len(STEPS)} · {step.title}")
        self.step_text.setText(instruction_text(step, self.inst, self.ctx.cfg))
        self.action_button.setText("Mesurer" if step.duration_s else "Vérifier")
        self._show_result(self.results.get(step.key))
        self._update_buttons()
        self._refresh_step_buttons()

    def _update_buttons(self) -> None:
        step = STEPS[self.step_index] if self.step_index < len(STEPS) else None
        summary = step is None
        result = None if summary else self.results.get(step.key)
        self.prev_button.setVisible(self.step_index > 0 or summary)
        self.action_button.setVisible(not summary and not self.measuring)
        if result is not None:
            self.action_button.setText("Recommencer la mesure" if step.duration_s else "Vérifier à nouveau")
            self.action_button.setProperty("kind", "")
        else:
            self.action_button.setProperty("kind", "primary")
        self.action_button.style().unpolish(self.action_button)
        self.action_button.style().polish(self.action_button)
        self.done_button.setVisible(self.measuring and step is not None and step.manual_end)
        self.cancel_button.setVisible(self.measuring)
        self.skip_button.setVisible(not summary and not self.measuring and result is None)
        self.next_button.setVisible(not summary and not self.measuring and result is not None)
        self.next_button.setText("Voir le bilan" if self.step_index == len(STEPS) - 1 else "Étape suivante")
        self.progress.setVisible(self.measuring)

    def run_step(self) -> None:
        step = STEPS[self.step_index]
        if step.key == "plan":
            self._store_result(evaluate_plan(self.inst, self.ctx.cfg))
            return
        link = self.ctx.link
        if step.key == "link":
            self._store_result(evaluate_link(link.connected, link.simulated, link.stats, link.warning,
                                             self.inst))
            return
        if not link.connected:
            self._store_result(StepResult("error", "Arduino non connecté", [Issue(
                "error", "Arduino non connecté", "Connectez-le depuis le Tableau de bord, puis recommencez.")]))
            return
        self.measuring = True
        self.ctx.calibrating = True  # pas de départ automatique de tir pendant la mesure
        self._play_scenario(step.sim)
        if step.key == "autotest":
            link.send(AUTOTEST_COMMAND)
        self._settle_until = time.monotonic() + step.settle_s
        self._before = None
        self.result_title.setText(_rich("Mesure en cours...", theme.BRASS, True))
        self._clear(self.issues_box)
        self._update_buttons()

    def cancel_measure(self) -> None:
        if not self.measuring:
            return
        self.measuring = False
        self.ctx.calibrating = False
        if self.step_index < len(STEPS) and STEPS[self.step_index].key == "autotest" and self.ctx.link.connected:
            self.ctx.link.send(AUTOTEST_STOP)
        self._restore_simulator()
        self.result_title.setText("")
        self._update_buttons()

    def finish_measure(self) -> None:
        if not self.measuring:
            return
        step = STEPS[self.step_index]
        link = self.ctx.link
        if self._before is None:  # « Terminé » pendant la stabilisation : rien n'a encore été mesuré
            self._before = Counters.of(link.stats)
            self._start_us = link.store.latest_us
            self._started = time.monotonic()
        after = Counters.of(link.stats)
        end_us = link.store.latest_us
        t_b, t_r = link.store.window(self._start_us + 1, end_us)
        duration = max((end_us - self._start_us) / 1e6, time.monotonic() - self._started, 0.1)
        if after.resets > self._before.resets:
            duration = max(time.monotonic() - self._started, 0.1)
        measurement = Measurement.between(t_b, t_r, duration, self._before, after)
        self.measuring = False
        self.ctx.calibrating = False
        if step.key == "autotest":
            link.send(AUTOTEST_STOP)
        if step.sim in ("hand", "rev"):
            self._restore_simulator()
        self._store_result(evaluate(step, measurement, self.inst, self.ctx.cfg))

    def _store_result(self, result: StepResult) -> None:
        step = STEPS[self.step_index]
        self.results[step.key] = result
        self._show_result(result)
        self._update_buttons()
        self._refresh_step_buttons()

    def _show_result(self, result: StepResult | None) -> None:
        self._clear(self.issues_box)
        if result is None:
            self.result_title.setText("")
            return
        color = LEVEL_COLORS[result.level]
        self.result_title.setText(f'<span style="color:{color};font-size:12.5pt;font-weight:600">'
                                  f'{STATUS_MARKS[result.level]}&nbsp; {html.escape(result.summary)}</span>')
        inst, cfg = self.inst, self.ctx.cfg
        for issue in result.issues:
            self.issues_box.addWidget(self._issue_widget(issue, inst, cfg))

    def _issue_widget(self, issue: Issue, inst: Installation, cfg, extra: list[QPushButton] | None = None) -> QWidget:
        box = QWidget()
        layout = QVBoxLayout(box)
        layout.setContentsMargins(12, 8, 12, 8)
        box.setObjectName("IssueBox")
        box.setStyleSheet(f"#IssueBox {{ background: {theme.RAISED}; border-radius: 8px; }}")
        color = LEVEL_COLORS.get(issue.level, theme.MUTED)
        lines = [f'<span style="color:{color};font-weight:600">● {html.escape(issue.title)}</span>']
        if issue.detail:
            lines.append(f'<span style="color:{theme.MUTED}">{html.escape(issue.detail)}</span>')
        causes = causes_of(issue, inst, cfg)
        if causes:
            items = "".join(f"<li>{html.escape(c.text)}</li>" for c in causes)
            lines.append(f'<span style="color:{theme.TEXT}">Causes probables, de la plus à la moins probable '
                         f"d'après votre montage :</span><ol style=\"margin-top:2px\">{items}</ol>")
        label = QLabel("<br>".join(lines))
        label.setWordWrap(True)
        label.setTextFormat(Qt.TextFormat.RichText)
        label.setStyleSheet("background: transparent;")
        layout.addWidget(label)
        row = QHBoxLayout()
        row.addStretch(1)
        for button in extra or []:
            row.addWidget(button)
        if causes and any(c.anchor for c in causes):
            plan = QPushButton("Voir sur le plan")
            plan.setProperty("kind", "ghost")
            plan.clicked.connect(lambda: self.ctx.navigate.emit("wiring"))
            row.addWidget(plan)
        if issue.fix:
            fix = QPushButton(issue.fix_label or "Corriger")
            fix.setProperty("kind", "primary")
            fix.clicked.connect(lambda _c=False, key=issue.fix: self._apply_fix(key))
            row.addWidget(fix)
        if row.count() > 1:
            layout.addLayout(row)
        return box

    def _apply_fix(self, key: str) -> None:
        message = apply_fix(key, self.inst, self.ctx.cfg)
        self.ctx.save_config()
        if self.stack.currentIndex() == ALERTS:
            if self.ctx.link.connected:
                self.ctx.link.apply_blanking(self.ctx.cfg)
            self.ctx.toast.emit(message + " : l'alerte disparaîtra d'elle-même si le problème est réglé.")
            return
        self.ctx.toast.emit(message + " : recommencez la mesure pour vérifier.")
        # Le résultat n'est plus d'actualité
        step = STEPS[self.step_index] if self.step_index < len(STEPS) else None
        if step is not None:
            self.results.pop(step.key, None)
            self.open_step(self.step_index)

    def _show_summary(self) -> None:
        self.step_index = len(STEPS)
        self.step_title.setText("Bilan de la vérification")
        done = [s for s in STEPS if s.key in self.results]
        failed = [s for s in done if self.results[s.key].level == "error"]
        warned = [s for s in done if self.results[s.key].level == "warn"]
        missing = [s for s in STEPS if s.key not in self.results]
        if not failed and not missing:
            text = (f'<span style="color:{theme.OK};font-size:12.5pt;font-weight:600">✓ Montage validé</span><br>'
                    "Toutes les étapes sont passées : vous pouvez faire un premier tir depuis le Tableau de bord.")
            if not self.ctx.cfg.health_baseline:
                text += ("<br>Conseil : le montage étant sain, faites tourner le moteur puis le rouleau une minute et "
                         "cliquez sur « Apprendre le bruit normal de mon banc » (Surveillance en direct, Voir le "
                         "détail) : la surveillance s'adaptera à votre banc.")
            if warned:
                text += f"<br>{len(warned)} étape(s) avec des points à surveiller : " + ", ".join(
                    html.escape(s.title) for s in warned) + "."
        else:
            text = ""
            if failed:
                text += (f'<span style="color:{theme.ERROR};font-weight:600">✕ À corriger : </span>'
                         + ", ".join(html.escape(s.title) for s in failed) + "<br>")
            if missing:
                text += (f'<span style="color:{theme.FAINT}">Non faites : </span>'
                         + ", ".join(html.escape(s.title) for s in missing) + "<br>")
            text += "Cliquez sur une étape à gauche pour la reprendre."
        self.step_text.setText(text)
        self.result_title.setText("")
        self._clear(self.issues_box)
        self._update_buttons()
        self._refresh_step_buttons()
        if done:
            cfg = self.ctx.cfg
            cfg.last_check = check_record(self.results, self.ctx.link.simulated or not self.ctx.link.connected,
                                          datetime.now().strftime("%d/%m/%Y %H:%M"), [s.key for s in STEPS],
                                          {s.key: s.title for s in STEPS}, snapshot(cfg))
            self.ctx.save_config()

    def _refresh_step_buttons(self) -> None:
        for index, (button, step) in enumerate(zip(self.step_buttons, STEPS, strict=True)):
            result = self.results.get(step.key)
            mark = STATUS_MARKS[result.level] if result else "○"
            color = LEVEL_COLORS[result.level] if result else theme.MUTED
            current = self.stack.currentIndex() == WIZARD and index == self.step_index
            weight = "font-weight: 600;" if current else ""
            border = f"border-color: {theme.BRASS};" if current else ""
            button.setText(f"{mark}   {index + 1}. {step.title}")
            button.setStyleSheet(f"text-align: left; padding: 6px 10px; color: {color}; {weight} {border}")

    # --- Arbres de questions ------------------------------------------------------

    def open_tree(self, key: str) -> None:
        self.cancel_measure()
        self.tree_key = key
        self.history = []
        self._show_node(trees_for(self.inst)[key].start)
        self.stack.setCurrentIndex(TREE)
        self._refresh_step_buttons()

    def _choose(self, target: str) -> None:
        self.history.append((self.tree_key, self.node_key))
        if target.startswith("arbre:"):
            self.tree_key = target[6:]
            target = trees_for(self.inst)[self.tree_key].start
        self._show_node(target)

    def tree_back(self) -> None:
        if self.history:
            self.tree_key, node = self.history.pop()
            self._show_node(node)

    def _show_node(self, key: str) -> None:
        self.node_key = key
        tree = trees_for(self.inst)[self.tree_key]
        node = tree.nodes[key]
        inst, cfg = self.inst, self.ctx.cfg
        self.tree_title.setText(tree.title)
        self.tree_path.setText(f"Question {len(self.history) + 1}" if node.options else "Conclusion")
        self.tree_text.setText(node_text(node.text, inst, cfg))
        self._clear(self.options_box)
        for label, target in node.options:
            button = QPushButton(label)
            button.setStyleSheet("text-align: left; padding: 8px 14px; font-size: 10.5pt;")
            button.clicked.connect(lambda _c=False, t=target: self._choose(t))
            self.options_box.addWidget(button)
        if node.problem:
            causes = causes_for(node.problem, inst, cfg)[:5]
            items = "".join(f"<li>{html.escape(c.text)}</li>" for c in causes)
            self.tree_causes.setText(f'<span style="color:{theme.BRASS};font-weight:600">Causes probables, de la '
                                     f"plus à la moins probable d'après votre montage :</span>"
                                     f'<ol style="margin-top:4px">{items}</ol>')
        else:
            self.tree_causes.setText("")
        conclusion = not node.options
        self.tree_plan.setVisible(conclusion)
        self.tree_guided.setVisible(conclusion)
        self.back_button.setEnabled(bool(self.history))
        self._update_hint()

    def _update_hint(self) -> None:
        if self.stack.currentIndex() != TREE or not self.tree_key:
            return
        node = trees_for(self.inst)[self.tree_key].nodes.get(self.node_key)
        if node is None:  # la carte reconnue entre-temps a changé les questions
            self.open_tree(self.tree_key)
            return
        link = self.ctx.link
        if node.hint == "connected":
            text = (_rich("Mesuré : l'Arduino est connecté", theme.OK) if link.connected
                    else _rich("Mesuré : aucun Arduino connecté", theme.ERROR))
        elif node.hint in ("d2", "d3"):
            if not link.connected:
                text = _rich("Connectez l'UNO pour voir le compteur en direct ici.", theme.FAINT)
            else:
                rate_b, rate_r = self._rates()
                stats = link.stats
                spark, roller = ("D3", "D2") if self.inst.ardyno else ("D2", "D3")
                if node.hint == "d2":
                    text = f"En direct : {spark} reçoit {rate_b:.0f} Hz, {stats.received_b} impulsions au total"
                else:
                    text = f"En direct : {roller} reçoit {rate_r:.1f} Hz, {stats.received_r} impulsions au total".replace(
                        ".", ",", 1)
        else:
            text = ""
        self.tree_hint.setText(text)

    # --- Rafraîchissement -----------------------------------------------------------

    # --- Mise en service, surveillance et paquet d'aide -----------------------------------

    def refresh_milestones(self) -> None:
        self._clear(self.milestones_box)
        steps = milestones(self.ctx.cfg, self.ctx.has_real_run())
        done = sum(s.done for s in steps)
        self.milestones_title.setText(f"Mise en service : {done} étape{'s' if done > 1 else ''} sur {len(steps)}")
        first_todo = True
        for step in steps:
            row = QWidget()
            row.setObjectName("MilestoneRow")
            row.setStyleSheet(f"#MilestoneRow {{ background: {theme.RAISED}; border-radius: 8px; }}")
            line = QHBoxLayout(row)
            line.setContentsMargins(12, 6, 8, 6)
            if step.done:
                mark, color = "✓", theme.OK
            elif step.level == "error":
                mark, color = "✕", theme.ERROR
            else:
                mark, color = "○", theme.BRASS if first_todo else theme.MUTED
            label = QLabel(f'<span style="color:{color};font-weight:600">{mark}&nbsp; {html.escape(step.title)}</span>'
                           f'<br><span style="color:{theme.MUTED}">{html.escape(step.detail)}</span>')
            label.setWordWrap(True)
            label.setTextFormat(Qt.TextFormat.RichText)
            label.setStyleSheet("background: transparent;")
            line.addWidget(label, 1)
            if not step.done:
                button = QPushButton(step.action)
                if first_todo:
                    button.setProperty("kind", "primary")
                target = step.target
                if target == "troubleshoot":
                    button.clicked.connect(self.start_wizard)
                else:
                    button.clicked.connect(lambda _c=False, t=target: self.ctx.navigate.emit(t))
                line.addWidget(button)
                first_todo = False
            self.milestones_box.addWidget(row)

    def show_alerts(self) -> None:
        self.cancel_measure()
        self.stack.setCurrentIndex(ALERTS)
        self._alerts_revision = -1
        self._refresh_alerts()
        self._refresh_step_buttons()

    def _mute(self, key: str) -> None:
        self.ctx.health.mute(key)
        self.ctx.health_changed.emit()

    def _mute_forever(self, key: str) -> None:
        """Une alerte injustifiée sur ce banc : elle ne reviendra plus, même après reconnexion."""
        cfg = self.ctx.cfg
        if key not in cfg.muted_alerts:
            cfg.muted_alerts = [*cfg.muted_alerts, key]
            self.ctx.save_config()
        self.ctx.health.always_muted.add(key)
        self.ctx.health.revision += 1
        self.ctx.health_changed.emit()
        self.ctx.toast.emit("Alerte désactivée sur ce banc. Elle se réactive en bas de la page des alertes.")

    def unmute_all(self) -> None:
        self.ctx.cfg.muted_alerts = []
        self.ctx.save_config()
        self.ctx.health.always_muted.clear()
        self.ctx.health.revision += 1
        self.ctx.health_changed.emit()

    def _muted_row(self) -> QWidget | None:
        count = len(self.ctx.cfg.muted_alerts)
        if not count:
            return None
        row = QWidget()
        line = QHBoxLayout(row)
        line.setContentsMargins(0, 6, 0, 0)
        label = QLabel(f"{count} alerte{'s' if count > 1 else ''} désactivée{'s' if count > 1 else ''} sur ce banc "
                       "(« Ne plus signaler »).")
        label.setObjectName("Faint")
        label.setWordWrap(True)
        line.addWidget(label, 1)
        button = QPushButton("Tout réactiver")
        button.setProperty("kind", "ghost")
        button.clicked.connect(self.unmute_all)
        line.addWidget(button)
        return row

    def _refresh_alerts(self) -> None:
        health = self.ctx.health
        alerts = health.active
        if self.stack.currentIndex() == ALERTS:
            self._refresh_learning()
        if alerts:
            errors = sum(a.issue.level == "error" for a in alerts)
            color = theme.ERROR if errors else theme.WARN
            self.watch_text.setText(_rich(f"{len(alerts)} alerte{'s' if len(alerts) > 1 else ''} en cours", color, True)
                                    + "<br>" + html.escape(alerts[0].issue.title))
        else:
            self.watch_text.setText(self._watch_idle_text())
        if self.stack.currentIndex() != ALERTS or self._alerts_revision == health.revision:
            return
        self._alerts_revision = health.revision
        self._clear(self.alerts_box)
        if not alerts:
            empty = QLabel(_rich("✓ Rien à signaler pour l'instant.", theme.OK, True) + "<br>" + html.escape(
                "Faites tourner le moteur et le rouleau comme pour un tir : la surveillance juge ce qu'elle voit."))
            empty.setWordWrap(True)
            empty.setTextFormat(Qt.TextFormat.RichText)
            self.alerts_box.addWidget(empty)
            muted = self._muted_row()
            if muted is not None:
                self.alerts_box.addWidget(muted)
            return
        inst, cfg = self.inst, self.ctx.cfg
        for alert in alerts:
            seen = time.strftime("%H:%M:%S", time.localtime(time.time() - (time.monotonic() - alert.first_seen)))
            mute = QPushButton("Ignorer")
            mute.setProperty("kind", "ghost")
            mute.setToolTip("Ne plus afficher cette alerte jusqu'à la prochaine connexion.")
            mute.clicked.connect(lambda _c=False, k=alert.key: self._mute(k))
            never = QPushButton("Ne plus signaler")
            never.setProperty("kind", "ghost")
            never.setToolTip("Votre montage est bon et cette alerte revient quand même : la désactiver sur ce banc, "
                             "même après reconnexion. Réactivable en bas de cette page.")
            never.clicked.connect(lambda _c=False, k=alert.key: self._mute_forever(k))
            widget = self._issue_widget(alert.issue, inst, cfg, [mute, never])
            stamp = QLabel(f"Vue depuis {seen}, confirmée {alert.hits} fois")
            stamp.setObjectName("Faint")
            stamp.setStyleSheet("background: transparent;")
            widget.layout().insertWidget(1, stamp)
            self.alerts_box.addWidget(widget)
        muted = self._muted_row()
        if muted is not None:
            self.alerts_box.addWidget(muted)

    def _watch_idle_text(self) -> str:
        link = self.ctx.link
        if not link.connected:
            return _rich("Arduino non connecté : rien à surveiller.", theme.FAINT)
        if self.measuring:
            return _rich("En pause pendant la vérification guidée.", theme.MUTED)
        state = BENCH_STATES.get(self.ctx.health.state, "")
        return _rich("✓ Rien à signaler", theme.OK, True) + (f"<br>{html.escape(state.capitalize())}" if state else "")

    def write_support_bundle(self) -> Path:
        """Écrit le paquet d'aide sur le Bureau et renvoie son chemin (sans boîte de dialogue)."""
        from .page_wiring import wiring_svg

        ctx, link = self.ctx, self.ctx.link
        try:
            runs = sorted(config_module.library_dir().glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
        except OSError:
            runs = []
        try:
            svg = wiring_svg(self.inst)
        except Exception:
            logging.exception("Schéma du paquet d'aide")
            svg = ""
        terminal, _ = link.parser.log_since(0)
        return build_bundle(config_module.desktop_dir() / bundle_name(), ctx.cfg, stats=link.stats,
                            connected=link.connected, simulated=link.simulated,
                            alerts=[a.issue for a in ctx.health.active], terminal=terminal, runs=runs,
                            has_real_run=ctx.has_real_run(), schematic_svg=svg,
                            stream=recent_stream(link.store, list(ctx.health.windows)))

    def open_bundle_replay(self, path: str = "") -> str:
        """Choisit un paquet d'aide, le rejoue et affiche le rapport. Renvoie le rapport (pour les tests)."""
        from PySide6.QtGui import QFont
        from PySide6.QtWidgets import QDialog, QFileDialog, QPlainTextEdit

        from ..bundle_replay import read_bundle, report

        if not path:
            path, _ = QFileDialog.getOpenFileName(self, "Relire un paquet d'aide", str(config_module.desktop_dir()),
                                                  "Paquet d'aide (aide_banc_*.zip *.zip)")
            if not path:
                return ""
        try:
            text = report(read_bundle(Path(path)))
        except ValueError as exc:
            QMessageBox.warning(self, "Relire un paquet d'aide", str(exc))
            return ""
        dialog = QDialog(self)
        dialog.setWindowTitle(f"Relecture de {Path(path).name}")
        dialog.resize(1100, 720)
        box = QVBoxLayout(dialog)
        view = QPlainTextEdit(text)
        view.setReadOnly(True)
        view.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        view.setFont(QFont("Consolas", 9))
        box.addWidget(view)
        row = QHBoxLayout()
        save = QPushButton("Enregistrer le rapport...")

        def save_report() -> None:
            target, _ = QFileDialog.getSaveFileName(dialog, "Enregistrer le rapport",
                                                    str(Path(path).with_suffix(".relecture.txt")), "Texte (*.txt)")
            if target:
                Path(target).write_text(text, encoding="utf-8")

        save.clicked.connect(save_report)
        close = QPushButton("Fermer")
        close.clicked.connect(dialog.accept)
        row.addStretch(1)
        row.addWidget(save)
        row.addWidget(close)
        box.addLayout(row)
        self.replay_dialog = dialog
        dialog.show()
        return text

    def make_support_bundle(self) -> None:
        try:
            path = self.write_support_bundle()
        except OSError as exc:
            QMessageBox.warning(self, "Paquet d'aide", f"Écriture impossible sur le Bureau :\n{exc}")
            return
        box = QMessageBox(self)
        box.setWindowTitle("Paquet d'aide prêt")
        box.setText(f"Le fichier {path.name} est sur le Bureau.")
        box.setInformativeText("Il contient le plan de montage, les réglages, les trois derniers tirs, les alertes, "
                               "le bilan de la dernière vérification et le journal d'erreurs. Envoyez-le tel quel "
                               "(mail, messagerie) à la personne qui vous aide.")
        show = box.addButton("Montrer le fichier", QMessageBox.ButtonRole.ActionRole)
        box.addButton(QMessageBox.StandardButton.Ok)
        box.exec()
        if box.clickedButton() is show and os.name == "nt":
            subprocess.Popen(["explorer", "/select,", str(path)])

    def tick(self) -> None:
        self.sim_frame.setVisible(self.ctx.link.connected and self.ctx.link.simulated)
        if not self.ctx.health.active:
            self.watch_text.setText(self._watch_idle_text())
        if self.stack.currentIndex() == ALERTS:
            self.alerts_state.setText(self._live_text())
        if self.stack.currentIndex() == WIZARD:
            self.live.setText(self._live_text())
        self._update_hint()
        if not self.measuring:
            return
        if not self.ctx.link.connected:
            self.cancel_measure()
            return
        step = STEPS[self.step_index]
        now = time.monotonic()
        if self._before is None:
            if now < self._settle_until:
                self.progress.setValue(0)
                self.result_title.setText(_rich("Stabilisation...", theme.BRASS, True))
                return
            self._before = Counters.of(self.ctx.link.stats)
            self._start_us = self.ctx.link.store.latest_us
            self._started = now
            self.result_title.setText(_rich("Mesure en cours...", theme.BRASS, True))
        elapsed = now - self._started
        self.progress.setValue(int(min(elapsed / step.duration_s, 1.0) * 1000))
        if elapsed >= step.duration_s or (elapsed > 1.0 and self._scenario_over(step.sim)):
            self.finish_measure()
