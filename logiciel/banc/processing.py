"""Calculs du banc : de la liste des impulsions aux courbes de puissance.

Formules du cahier des charges :
    C_rouleau = J · α          P_rouleau = C_rouleau · ω
    P_ch = P_rouleau / 735,499
    C_moteur = P_rouleau / ω_moteur,  ω_moteur = RPM · 2π / 60
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
from scipy.interpolate import LSQUnivariateSpline, UnivariateSpline
from numpy.lib.stride_tricks import sliding_window_view
from scipy.ndimage import median_filter, uniform_filter1d

from .config import Config
from .follow import CorrectedZone, correct_with_engine

CH_W = 735.499
STOP_GAP_S = 2.5  # au-delà, le rouleau est considéré à l'arrêt ou le signal coupé
RPM_GAP_S = 0.5
SPARK_WINDOW = 12  # intervalles d'étincelles jugés ensemble pour reconnaître un moteur qui tourne


@dataclass
class Anomaly:
    kind: str
    severity: str  # "info", "warn" ou "error"
    t: float
    message: str


@dataclass
class RunResult:
    t: np.ndarray
    rpm: np.ndarray
    speed_kmh: np.ndarray
    omega: np.ndarray
    alpha: np.ndarray
    torque_roller: np.ndarray
    power_w: np.ndarray
    power_ch: np.ndarray
    torque_engine: np.ndarray
    zone: tuple[float, float] = (0.0, 0.0)
    curve_x: np.ndarray = field(default_factory=lambda: np.zeros(0))
    curve_power: np.ndarray = field(default_factory=lambda: np.zeros(0))
    curve_torque: np.ndarray = field(default_factory=lambda: np.zeros(0))
    curve_is_speed: bool = False
    peak_power: float = 0.0
    peak_power_x: float = 0.0
    peak_torque: float = 0.0
    peak_torque_x: float = 0.0
    max_speed: float = 0.0
    max_rpm: float = 0.0
    anomalies: list[Anomaly] = field(default_factory=list)
    pulses_b: int = 0
    pulses_r: int = 0
    inserted: int = 0
    removed: int = 0
    misfires: int = 0
    residual_pct: float = 0.0
    pulses_in_zone: int = 0
    quality: int = 100
    quality_label: str = "Bonne"
    quality_reasons: list[str] = field(default_factory=list)
    loss_torque: tuple[float, float] | None = None
    atmos_factor: float = 1.0
    raw_speed_t: np.ndarray = field(default_factory=lambda: np.zeros(0))
    raw_speed: np.ndarray = field(default_factory=lambda: np.zeros(0))
    raw_rpm_t: np.ndarray = field(default_factory=lambda: np.zeros(0))
    raw_rpm: np.ndarray = field(default_factory=lambda: np.zeros(0))
    repaired_t: np.ndarray = field(default_factory=lambda: np.zeros(0))
    pulse_times: np.ndarray = field(default_factory=lambda: np.zeros(0))
    link_lost: int = 0
    corrected: list[CorrectedZone] = field(default_factory=list)  # vitesse déduite du régime
    has_raw: bool = True
    # Capteurs moteur facultatifs : richesse (temps en s depuis le début du tir, AFR) et température
    lambda_t: np.ndarray = field(default_factory=lambda: np.zeros(0))
    lambda_afr: np.ndarray = field(default_factory=lambda: np.zeros(0))
    engine_temp: tuple[float | None, float | None] | None = None  # (début, fin) en °C


@dataclass
class RollerRepair:
    times: np.ndarray
    inserted_at: list[float]
    inserted_count: int
    removed_at: list[float]


def _period_ratios(d: np.ndarray, side: int = 4) -> np.ndarray:
    """Chaque période rapportée à celle que ses voisines laissent attendre.

    La vitesse attendue est interpolée entre la médiane des périodes de gauche et
    celle des périodes de droite : elle suit une accélération franche et reste juste
    même si une voisine est elle-même fausse. Il faut au moins trois voisines pour
    qu'une médiane résiste à une valeur fausse ; aux extrémités du tir, seul le côté
    intérieur sert. Un rapport proche de k signale k-1 impulsions manquées, un rapport
    nettement sous 1 une impulsion parasite.
    """
    n = len(d)
    centers = np.cumsum(d) - d / 2.0
    rates = 1.0 / d
    expected = np.full(n, np.nan)

    if n > 2 * side:
        # Le cas général est calculé d'un bloc : c'est ce qui garde les longs tirs fluides
        center_medians = np.median(sliding_window_view(centers, side), axis=1)
        rate_medians = np.median(sliding_window_view(rates, side), axis=1)
        middle = np.arange(side, n - side)
        t_left, t_right = center_medians[middle - side], center_medians[middle + 1]
        rate_left, rate_right = rate_medians[middle - side], rate_medians[middle + 1]
        expected[middle] = rate_left + (rate_right - rate_left) * (centers[middle] - t_left) / (t_right - t_left)

    for i in sorted({*range(min(side, n)), *range(max(n - side, 0), n)}):
        left, right = slice(max(i - side, 0), i), slice(i + 1, i + 1 + side)
        has_left, has_right = i >= 3, n - i - 1 >= 3
        if has_left and has_right:
            t_left, t_right = np.median(centers[left]), np.median(centers[right])
            rate_left, rate_right = np.median(rates[left]), np.median(rates[right])
            expected[i] = rate_left + (rate_right - rate_left) * (centers[i] - t_left) / (t_right - t_left)
        elif has_left or has_right:
            expected[i] = np.median(rates[left if has_left else right])

    ratios = np.ones(n)
    valid = expected > 0.0
    ratios[valid] = d[valid] * expected[valid]
    return ratios


def _missed_pulses(d: np.ndarray, ratios: np.ndarray, i: int) -> int:
    """Nombre d'impulsions perdues dans la période i, 0 si elle paraît normale."""
    last = len(d) - 1
    if d[i] > STOP_GAP_S or i == 0:
        return 0
    if i < 3:
        # Tout début du tir : les périodes y raccourcissent très vite sans aucun défaut,
        # la référence est faussée. Seule une période plus longue que ses deux voisines
        # trahit une impulsion perdue.
        if i < last and d[i] >= 1.4 * max(d[i - 1], d[i + 1]):
            return max(int(round(d[i] / np.sqrt(d[i - 1] * d[i + 1]))) - 1, 0)
        return 0
    if ratios[i] < 1.6:
        return 0
    is_peak = d[i] >= d[i - 1] and (i == last or d[i] >= d[i + 1])
    neighbour_ok = ratios[i - 1] < 1.35 or (i < last and ratios[i + 1] < 1.35)
    return max(int(round(ratios[i])) - 1, 0) if is_peak and neighbour_ok else 0


def repair_roller_pulses(t: np.ndarray) -> RollerRepair:
    """Corrige les impulsions fausses et manquantes du capteur de rouleau.

    C'est le défaut analysé dans le cahier des charges : une impulsion perdue
    double (ou plus) une période, la vitesse semble s'effondrer puis remonter
    instantanément, et la dérivée produit des pics de 100 N·m et 36 ch.

    Le rouleau étant une forte inertie, sa vitesse ne peut pas chuter puis revenir
    à sa valeur d'origine en un seul tour. Une période qui dépasse franchement ses
    deux voisines ne peut donc être qu'une impulsion manquée, alors qu'un vrai
    ralentissement fait croître les périodes régulièrement.
    """
    times = np.unique(np.asarray(t, dtype=float))
    removed_at: list[float] = []
    inserted_at: list[float] = []
    inserted_count = 0

    for _ in range(8):
        d = np.diff(times)
        if len(d) < 5:
            break
        # Une impulsion isolée collée au bord ne doit pas déplacer la vraie
        # première/dernière mesure ni créer une dérivée artificielle.
        if d[0] < 0.3 * min(d[1:4]):
            removed_at.append(float(times[0]))
            times = times[1:]
            continue
        if d[-1] < 0.3 * min(d[-4:-1]):
            removed_at.append(float(times[-1]))
            times = times[:-1]
            continue
        last = len(d) - 1
        ratios = _period_ratios(d)

        # Parasite : une période anormalement courte qui, ajoutée à une voisine,
        # redonne la période attendue. On retire l'impulsion qu'elles partagent.
        keep = np.ones(len(times), dtype=bool)
        next_allowed = 0
        for i in np.where(ratios < 0.7)[0]:
            is_dip = (i == 0 or d[i] <= d[i - 1]) and (i == last or d[i] <= d[i + 1])
            if i < next_allowed or not is_dip:
                continue
            if 0 < i < 3 and d[i] < 0.3 * min(d[i - 1], d[i + 1]):
                # Tout début du tir : la référence n'est pas fiable, mais un rouleau ne peut
                # pas tripler sa vitesse le temps d'une impulsion puis la reperdre aussitôt.
                keep[i + 1] = False
                removed_at.append(float(times[i + 1]))
                next_allowed = i + 2
                continue
            expected = ratios[i] / d[i]
            pairs = [j for j in (i - 1, i) if 0 <= j < last]
            error, pair = min((abs((d[j] + d[j + 1]) * expected - 1.0), j) for j in pairs)
            if error < 0.4:
                keep[pair + 1] = False
                removed_at.append(float(times[pair + 1]))
                next_allowed = i + 2
        if not keep.all():
            times = times[keep]
            continue

        # Impulsions manquées, jugées une fois les parasites retirés
        additions: list[float] = []
        candidates = {*np.where(ratios >= 1.6)[0].tolist(), 1, 2}
        for i in sorted(c for c in candidates if c <= last):
            missed = _missed_pulses(d, ratios, i)
            if missed and i == last:
                # Rien à droite pour guider une reconstruction : mieux vaut écarter cette
                # dernière période que dériver une vitesse inventée en bout de tir.
                times = times[:-1]
                inserted_at.append(float(times[-1]))
            elif missed:
                count = missed + 1
                additions.extend(times[i] + d[i] * j / count for j in range(1, count))
                inserted_at.append(float(times[i] + d[i] / 2))
                inserted_count += missed
        if not additions:
            if len(times) == len(d) + 1:
                break
            continue
        times = np.sort(np.concatenate([times, additions]))

    return RollerRepair(times, inserted_at, inserted_count, removed_at)


def omega_from_pulses(t: np.ndarray, pulses_per_rev: int) -> tuple[np.ndarray, np.ndarray]:
    """Vitesse angulaire sur un tour glissant, ce qui gomme l'écart entre aimants."""
    n = max(int(pulses_per_rev), 1)
    if len(t) <= n:
        return np.zeros(0), np.zeros(0)
    dt = t[n:] - t[:-n]
    return (t[n:] + t[:-n]) / 2.0, 2.0 * np.pi / dt


def _knots(x: np.ndarray, spacing: float, min_points: int = 5) -> list[float]:
    knots: list[float] = []
    last_index = 0
    last_time = x[0]
    for i in range(1, len(x) - min_points):
        if x[i] - last_time >= spacing and i - last_index >= min_points:
            knots.append(float(x[i]))
            last_index = i
            last_time = x[i]
    return knots


def _fit_spline(x: np.ndarray, y: np.ndarray, spacing: float, weights: np.ndarray):
    order = min(4, len(x) - 1)
    knots = _knots(x, spacing)
    try:
        return LSQUnivariateSpline(x, y, knots, w=weights, k=order, ext=3)
    except ValueError:
        return UnivariateSpline(x, y, w=weights, k=order, s=len(x) * float(np.var(y)) * 1e-3, ext=3)


def fit_smooth(x: np.ndarray, y: np.ndarray, spacing: float):
    """Spline robuste : deux passes pour écarter les points qui restent aberrants."""
    weights = np.ones(len(x))
    spline = _fit_spline(x, y, spacing, weights)
    for _ in range(2):
        residual = y - spline(x)
        sigma = 1.4826 * float(np.median(np.abs(residual))) + 1e-9
        weights = 1.0 / np.sqrt(1.0 + (residual / (3.0 * sigma)) ** 2)
        spline = _fit_spline(x, y, spacing, weights)
    return spline


def _segments(x: np.ndarray, gap: float) -> list[tuple[int, int]]:
    breaks = np.where(np.diff(x) > gap)[0]
    starts = np.r_[0, breaks + 1]
    stops = np.r_[breaks + 1, len(x)]
    return list(zip(starts.tolist(), stops.tolist()))


def fit_omega(tm: np.ndarray, omega: np.ndarray, grid: np.ndarray, smoothing_s: float):
    """Vitesse lissée et accélération sur la grille régulière t_eval."""
    w_grid = np.zeros_like(grid)
    a_grid = np.zeros_like(grid)
    residuals: list[np.ndarray] = []
    for start, stop in _segments(tm, STOP_GAP_S):
        if stop - start < 3:
            continue
        x, y = tm[start:stop], omega[start:stop]
        spline = fit_smooth(x, y, smoothing_s)
        inside = (grid >= x[0]) & (grid <= x[-1])
        w_grid[inside] = spline(grid[inside])
        a_grid[inside] = spline.derivative()(grid[inside])
        # Juste avant la première et après la dernière mesure, la vitesse reste connue :
        # on garde la valeur, sans accélération, plutôt qu'une fausse chute à zéro.
        before = (grid < x[0]) & (grid >= x[0] - STOP_GAP_S)
        after = (grid > x[-1]) & (grid <= x[-1] + STOP_GAP_S)
        w_grid[before] = float(spline(x[0]))
        w_grid[after] = float(spline(x[-1]))
        residuals.append((y - spline(x)) / np.maximum(y, 1e-6))
    w_grid = np.maximum(w_grid, 0.0)
    residual_pct = 0.0
    if residuals:
        residual_pct = float(np.sqrt(np.mean(np.concatenate(residuals) ** 2)) * 100.0)
    return w_grid, a_grid, residual_pct


@dataclass
class RpmResult:
    tm: np.ndarray
    instant: np.ndarray
    clean: np.ndarray
    valid: np.ndarray
    misfire_times: list[float]
    out_of_range_times: np.ndarray


def process_rpm(tb: np.ndarray, cfg: Config) -> RpmResult:
    """Régime instantané, plage de validité, puis détection des ratés d'allumage."""
    if len(tb) < 2:
        empty = np.zeros(0)
        return RpmResult(empty, empty, empty, np.zeros(0, dtype=bool), [], empty)
    dt = np.diff(tb)
    tm = (tb[1:] + tb[:-1]) / 2.0
    instant = 60.0 / (dt * max(cfg.sparks_per_rev, 0.1))
    valid = (instant >= cfg.rpm_min) & (instant <= cfg.rpm_max)
    out_of_range = tm[~valid]

    # Raté : chute brutale puis retour rapide au niveau d'avant. Sans retour, c'est
    # une vraie décélération, qu'il ne faut pas effacer.
    misfires: list[float] = []
    index = np.where(valid)[0]
    k = 1
    while k < len(index):
        current, previous = index[k], index[k - 1]
        if instant[current] - instant[previous] < -cfg.misfire_drop_rpm:
            recovered = None
            for j in range(k + 1, min(k + 7, len(index))):
                if instant[index[j]] >= instant[previous] - cfg.misfire_drop_rpm:
                    recovered = j
                    break
            if recovered is not None:
                valid[index[k:recovered]] = False
                misfires.append(float(tm[current]))
                k = recovered + 1
                continue
        k += 1

    clean = np.interp(tm, tm[valid], instant[valid]) if valid.any() else np.zeros_like(tm)
    return RpmResult(tm, instant, clean, valid, misfires, out_of_range)


def engine_stop(result: RpmResult, sparks_per_rev: float) -> float:
    """Instant de la dernière vraie étincelle : au-delà, le moteur est arrêté.

    Moteur coupé, le fil bougie capte encore des parasites, et deux parasites rapprochés donnent un
    régime plausible. Un moteur se reconnaît à ses étincelles qui se suivent sans trou, avec des
    périodes voisines ; des parasites sont espacés au hasard. Le ronflement du secteur, lui, a la
    régularité d'un quartz : il n'est écarté que s'il succède à un moteur, car un régime peut être stable.
    """
    tm, rpm = result.tm[result.valid], result.instant[result.valid]
    if not len(tm):
        return 0.0
    period = 60.0 / (rpm * max(sparks_per_rev, 0.1))
    n = SPARK_WINDOW
    if len(tm) < n:
        return float(tm[-1] + period[-1] / 2.0)
    periods = sliding_window_view(period, n)
    typical = np.median(periods, axis=1)
    dense = tm[n - 1:] - tm[:len(tm) - n + 1] <= 2.0 * periods.sum(axis=1)
    jumps = np.abs(np.diff(np.log(period)))
    engine = dense & (np.median(sliding_window_view(jumps, n - 1), axis=1) < 0.15)
    frequency = 1.0 / typical
    mains = np.min([np.abs(frequency / hz - 1.0) for hz in (50.0, 60.0, 100.0, 120.0)], axis=0) < 0.006
    mains &= np.ptp(periods, axis=1) < 0.01 * typical
    if (engine & ~mains).any():
        engine &= ~mains
    if not engine.any():
        return float(tm[-1] + period[-1] / 2.0)
    start = int(np.flatnonzero(engine)[-1])
    # La fenêtre peut mordre sur les premiers parasites : ils détonnent avec le reste
    last = start + n - 1
    while last > start and (abs(np.log(period[last] / typical[start])) > 0.3
                            or tm[last] - tm[last - 1] > 2.5 * typical[start]):
        last -= 1
    return float(tm[last] + period[last] / 2.0)


def rpm_on_grid(result: RpmResult, grid: np.ndarray, smoothing_s: float, stop: float | None = None) -> np.ndarray:
    rpm = np.zeros_like(grid)
    if not result.valid.any():
        return rpm
    kept = result.valid if stop is None else result.valid & (result.tm <= stop)
    tm = result.tm[kept]
    if not len(tm):
        return rpm
    values = median_filter(result.instant[kept], size=5, mode="nearest")
    step = grid[1] - grid[0] if len(grid) > 1 else 0.05
    edges = np.r_[grid - step / 2, grid[-1] + step / 2]
    counts, _ = np.histogram(tm, bins=edges)
    totals, _ = np.histogram(tm, bins=edges, weights=values)
    has_data = counts > 0
    if not has_data.any():
        return rpm
    binned = np.interp(grid, grid[has_data], totals[has_data] / counts[has_data])
    size = max(int(round(0.2 * smoothing_s / step)), 1)
    rpm = uniform_filter1d(binned, size=size, mode="nearest") if size > 1 else binned
    # Pas d'étincelle à proximité : moteur coupé ou capteur muet
    nearest = np.searchsorted(tm, grid)
    left = np.abs(grid - tm[np.clip(nearest - 1, 0, len(tm) - 1)])
    right = np.abs(tm[np.clip(nearest, 0, len(tm) - 1)] - grid)
    rpm[np.minimum(left, right) > RPM_GAP_S] = 0.0
    if stop is not None:
        rpm[grid > stop] = 0.0
    return rpm


def detect_zone(t: np.ndarray, omega: np.ndarray, alpha: np.ndarray) -> tuple[float, float]:
    """Repère la phase d'accélération franche, celle qui fait la courbe de puissance."""
    full = (float(t[0]), float(t[-1])) if len(t) else (0.0, 0.0)
    positive = alpha[alpha > 0]
    if len(positive) < 5:
        return full
    threshold = 0.2 * float(np.percentile(positive, 90))
    mask = alpha > threshold
    step = t[1] - t[0]
    # Fusionne les trous courts (micro-relâchement de la poignée)
    max_gap = int(0.4 / step)
    last_true = None
    for i, value in enumerate(mask):
        if value:
            if last_true is not None and 0 < i - last_true - 1 <= max_gap:
                mask[last_true + 1 : i] = True
            last_true = i
    edges = np.diff(np.r_[0, mask.astype(int), 0])
    starts = np.where(edges == 1)[0]
    stops = np.where(edges == -1)[0] - 1
    best = None
    best_gain = 0.0
    for start, stop in zip(starts, stops):
        gain = float(omega[stop] ** 2 - omega[start] ** 2)
        if gain > best_gain and t[stop] - t[start] >= 0.3:
            best_gain = gain
            best = (float(t[start]), float(t[stop]))
    return best or full


def estimate_losses(t, omega, alpha, zone, inertia) -> tuple[float, float] | None:
    """Couple de frottement a + b·ω, d'après la décélération en roue libre après le tir."""
    after = (t > zone[1]) & (alpha < 0) & (omega > 0.1 * max(float(omega.max()), 1e-6))
    if not after.any():
        return None
    # La première seconde est exclue : le lissage y étale encore la coupure des gaz
    after &= (t > t[np.argmax(after)] + 1.0) & (t < t[-1] - 0.3)
    if after.sum() < 20:
        return None
    w = omega[after]
    if np.ptp(w) < 1e-6:
        return None  # à vitesse constante, aucune décélération à ajuster
    loss = -inertia * alpha[after]
    b, a = np.polyfit(w, loss, 1)
    if b < 0.0:
        a, b = float(np.mean(loss)), 0.0
    elif a < 0.0:
        a, b = 0.0, float(np.sum(w * loss) / np.sum(w * w))
    if a <= 0.0 and b <= 0.0:
        return None
    return float(a), float(b)


def din_factor(temp_c: float, pressure_hpa: float) -> float:
    """Correction atmosphérique DIN 70020 : ramène la mesure à 20 °C et 1013 hPa."""
    return (1013.0 / max(pressure_hpa, 1.0)) * np.sqrt((273.0 + temp_c) / 293.0)


def build_curve(rpm, speed, power_ch, torque_engine, t, zone, bin_size: float):
    """Courbes en fonction du régime : une seule valeur par tranche, triées."""
    inside = (t >= zone[0]) & (t <= zone[1])
    use_rpm = bool((rpm[inside] > 0).sum() >= 5)
    if use_rpm:
        x, step = rpm, max(bin_size, 10.0)
        inside &= rpm > 0
    else:
        x, step = speed, 1.0
    if inside.sum() < 3:
        empty = np.zeros(0)
        return empty, empty, empty, not use_rpm
    bins = np.round(x[inside] / step).astype(int)
    p, c = power_ch[inside], torque_engine[inside]
    ids = np.unique(bins)
    curve_x = ids * step
    curve_p = np.array([np.median(p[bins == i]) for i in ids])
    curve_c = np.array([np.median(c[bins == i]) for i in ids])
    if len(ids) >= 5:
        curve_p = uniform_filter1d(curve_p, size=3, mode="nearest")
        curve_c = uniform_filter1d(curve_c, size=3, mode="nearest")
    return curve_x.astype(float), curve_p, curve_c, not use_rpm


def _group_times(times, gap: float = 0.5) -> list[tuple[float, int]]:
    groups: list[tuple[float, int]] = []
    for value in sorted(float(x) for x in times):
        if groups and value - groups[-1][0] < gap:
            groups[-1] = (groups[-1][0], groups[-1][1] + 1)
        else:
            groups.append((value, 1))
    return groups


def _long_holes(measured: np.ndarray, repaired: np.ndarray) -> list[tuple[float, float]]:
    """Coupures où la réparation a inventé au moins trois impulsions d'affilée."""
    if len(measured) < 2:
        return []
    inside = np.searchsorted(repaired, measured[1:], side="left") - np.searchsorted(repaired, measured[:-1], side="right")
    wide = np.flatnonzero((inside >= 3) & (np.diff(measured) > 0.25))
    return [(float(measured[i]), float(measured[i + 1])) for i in wide]


def _seconds(value: float) -> str:
    return f"{value:.2f}".replace(".", ",")


def _join_spans(spans: list[tuple[float, float]], corrected: list[CorrectedZone]) -> list[tuple[float, float]]:
    """Blocs de mesures du rouleau, réunis quand la coupure qui les sépare a été corrigée."""
    joined: list[tuple[float, float]] = []
    for low, high in spans:
        if joined and any(zone.start <= joined[-1][1] and zone.end >= low for zone in corrected):
            joined[-1] = (joined[-1][0], high)
        else:
            joined.append((low, high))
    return joined


def corrected_share(result: RunResult) -> float:
    """Part de la zone de tir (0 à 1) dont la vitesse vient du régime."""
    low, high = result.zone
    covered = sum(max(min(zone.end, high) - max(zone.start, low), 0.0) for zone in result.corrected)
    return covered / max(high - low, 1e-6)


def _finalize_zone(result: RunResult, cfg: Config, tr: np.ndarray) -> None:
    """Courbes, valeurs maximales et note de qualité pour la zone choisie."""
    curve = build_curve(result.rpm, result.speed_kmh, result.power_ch, result.torque_engine,
                        result.t, result.zone, cfg.rpm_bin)
    result.curve_x, result.curve_power, result.curve_torque, result.curve_is_speed = curve

    result.peak_power = result.peak_power_x = result.peak_torque = result.peak_torque_x = 0.0
    if len(result.curve_x):
        i = int(np.argmax(result.curve_power))
        result.peak_power, result.peak_power_x = float(result.curve_power[i]), float(result.curve_x[i])
        i = int(np.argmax(result.curve_torque))
        result.peak_torque, result.peak_torque_x = float(result.curve_torque[i]), float(result.curve_x[i])

    result.pulses_in_zone = int(((tr >= result.zone[0]) & (tr <= result.zone[1])).sum())
    _score_quality(result, cfg)


def _score_quality(result: RunResult, cfg: Config) -> None:
    score = 100
    reasons: list[str] = []
    if result.pulses_r:
        repaired = (result.inserted + result.removed) / max(result.pulses_r, 1) * 100.0
        if repaired > 5.0:
            score -= 25
            reasons.append(f"{repaired:.0f} % des impulsions rouleau ont dû être réparées")
        elif repaired > 1.0:
            score -= 10
            reasons.append(f"{repaired:.1f} % des impulsions rouleau ont dû être réparées")
    if result.pulses_in_zone < 15:
        score -= 35
        reasons.append(f"seulement {result.pulses_in_zone} impulsions rouleau pendant le tir")
    elif result.pulses_in_zone < 30:
        score -= 15
        reasons.append(f"{result.pulses_in_zone} impulsions rouleau pendant le tir, c'est juste")
    share = corrected_share(result)
    if share > 0.0:
        score -= 30 if share > 0.2 else 10
        reasons.append(f"vitesse déduite du régime sur {max(share * 100.0, 1.0):.0f} % du tir")
    if result.residual_pct > 1.5:
        score -= 15
        reasons.append(f"vitesse rouleau irrégulière (écart de {result.residual_pct:.1f} %)")
    if result.pulses_b < 2 or result.curve_is_speed:
        score -= 20
        reasons.append("pas de signal bougie exploitable")
    if result.peak_power > cfg.max_plausible_power_ch or result.peak_torque > cfg.max_plausible_torque_nm:
        score -= 40
        reasons.append("valeurs physiquement invraisemblables")
    if result.misfires > 10:
        score -= 10
        reasons.append(f"{result.misfires} ratés d'allumage")
    if result.link_lost:
        score -= 20
        reasons.append(f"{result.link_lost} lignes perdues sur la liaison série")
    result.quality = max(score, 0)
    result.quality_label = "Bonne" if score >= 80 else "Moyenne" if score >= 50 else "Faible"
    result.quality_reasons = reasons


def analyse_run(t_b_us, t_r_us, cfg: Config, zone=None, link_lost: int = 0, resets_us=()) -> RunResult:
    """Chaîne complète de traitement d'un tir à partir des horodatages bruts."""
    # Triés et sans doublon : un parasite sur la liaison ne doit pas pouvoir tout bloquer
    tb_abs = np.unique(np.asarray(t_b_us, dtype=np.int64))
    tr_abs = np.unique(np.asarray(t_r_us, dtype=np.int64))
    first = [a[0] for a in (tb_abs, tr_abs) if len(a)]
    if not first:
        raise ValueError("Aucune impulsion enregistrée.")
    t0 = min(first)
    tb = (tb_abs - t0) / 1e6
    tr = (tr_abs - t0) / 1e6
    end = max(a[-1] for a in (tb, tr) if len(a))
    grid = np.linspace(0.0, max(end, 0.05), max(int(cfg.n_eval), 10))
    anomalies: list[Anomaly] = []

    # Rouleau
    # Un tour et sa dérivée doivent appartenir au même bloc de mesures.
    # Aux bords, ne prolonger la vitesse que jusqu’aux impulsions observées.
    omega, alpha = np.zeros_like(grid), np.zeros_like(grid)
    blocks, centers, rates = [], [], []
    repair = RollerRepair(tr, [], 0, [])
    residual_pct = 0.0
    cuts: list[float] = []
    spans: list[tuple[float, float]] = []
    for start, stop in _segments(tr, STOP_GAP_S):
        if stop <= start:
            continue
        if start:
            cuts.append(float(tr[start]))
        part = repair_roller_pulses(tr[start:stop])
        blocks.append(part.times)
        repair.inserted_at.extend(part.inserted_at)
        repair.inserted_count += part.inserted_count
        repair.removed_at.extend(part.removed_at)
        x, y = omega_from_pulses(part.times, cfg.pulses_per_rev)
        centers.append(x)
        rates.append(y)
        spans.append((float(part.times[0]), float(part.times[-1])))
    repair.times = np.concatenate(blocks) if blocks else tr
    tm = np.concatenate(centers) if centers else tr
    omega_raw = np.concatenate(rates) if rates else tr

    # Le régime sert de témoin : là où le capteur du rouleau décroche, il donne la vitesse
    rpm_result = process_rpm(tb, cfg)
    engine_end = engine_stop(rpm_result, cfg.sparks_per_rev)
    corrected: list[CorrectedZone] = []
    fit_t, fit_omega_values = tm, omega_raw
    if cfg.follow_engine and len(centers):
        sparks = rpm_result.valid & (rpm_result.tm <= engine_end)
        fit_t, fit_omega_values, corrected = correct_with_engine(
            tm, omega_raw, rpm_result.tm[sparks], rpm_result.instant[sparks], cfg.transmission != "fixe",
            _long_holes(tr, repair.times))
    for low, high in _join_spans(spans, corrected):
        inside = (fit_t >= low) & (fit_t <= high)
        mask = (grid >= low) & (grid <= high)
        omega[mask], alpha[mask], residual = fit_omega(fit_t[inside], fit_omega_values[inside], grid[mask],
                                                       cfg.smoothing_s)
        residual_pct = max(residual_pct, residual)
    radius = cfg.roller_radius_m
    speed = omega * radius * 3.6

    def explained(t_value: float) -> bool:
        return any(zone.start <= t_value <= zone.end for zone in corrected)

    for found in corrected:
        measured = ("plus de signal du rouleau" if found.measured <= 0.0 else
                    f"rouleau mesuré à {found.measured * radius * 3.6:.0f} km/h")
        anomalies.append(Anomaly("rouleau_corrige", "warn", found.start,
                                 f"Vitesse corrigée par le régime de {_seconds(found.start)} à {_seconds(found.end)} s : {measured}, "
                                 f"environ {found.expected * radius * 3.6:.0f} km/h attendus."))
    for t_value in cuts:
        if not explained(t_value - 1e-3):
            anomalies.append(Anomaly("rouleau_coupure", "warn", t_value,
                                     "Pause ou coupure du signal rouleau. Vérifiez la zone retenue."))
    for t_value in filter(lambda value: not explained(value), repair.inserted_at):
        anomalies.append(Anomaly("rouleau_manquant", "warn", t_value,
                                 "Impulsion rouleau manquée : période réparée, plus de pic de puissance."))
    for t_value in filter(lambda value: not explained(value), repair.removed_at):
        anomalies.append(Anomaly("rouleau_parasite", "warn", t_value,
                                 "Impulsion rouleau parasite supprimée."))
    if not any(len(x) >= 3 for x in centers):
        anomalies.append(Anomaly("rouleau_absent", "error", 0.0,
                                 "Pas assez d'impulsions rouleau : couple et puissance incalculables."))

    # Moteur
    rpm = rpm_on_grid(rpm_result, grid, cfg.smoothing_s, engine_end)
    for t_value, count in _group_times(rpm_result.misfire_times):
        text = "Raté d'allumage corrigé par interpolation." if count == 1 else \
            f"{count} ratés d'allumage corrigés par interpolation."
        anomalies.append(Anomaly("rate", "info", t_value, text))
    for t_value, count in _group_times(rpm_result.out_of_range_times):
        anomalies.append(Anomaly("rpm_plage", "warn", t_value,
                                 f"{count} mesure(s) de régime hors de la plage "
                                 f"{cfg.rpm_min:.0f}-{cfg.rpm_max:.0f} tr/min écartée(s)."))
    if len(tb) < 3:
        anomalies.append(Anomaly("bougie_absente", "error", 0.0,
                                 "Pas de signal bougie : couple moteur non calculé, "
                                 "courbes tracées en fonction de la vitesse."))

    # Physique
    inertia = cfg.total_inertia
    torque_roller = inertia * alpha
    zone_auto = detect_zone(grid, omega, alpha)
    loss = estimate_losses(grid, omega, alpha, zone_auto, inertia)
    if cfg.losses_enabled and loss is not None:
        torque_roller = torque_roller + (loss[0] + loss[1] * omega) * (alpha > 0)
    atmos = din_factor(cfg.atmos_temp_c, cfg.atmos_pressure_hpa) if cfg.atmos_enabled else 1.0
    torque_roller = torque_roller * atmos

    power_w = np.maximum(torque_roller * omega, 0.0)
    power_ch = power_w / CH_W
    omega_engine = rpm * 2.0 * np.pi / 60.0
    torque_engine = np.divide(power_w, omega_engine, out=np.zeros_like(power_w), where=omega_engine > 1.0)

    for reset_us in resets_us:
        anomalies.append(Anomaly("reset", "error", (reset_us - t0) / 1e6,
                                 "L'Arduino a redémarré pendant le tir : parasite d'allumage ou "
                                 "alimentation à vérifier."))
    if link_lost:
        anomalies.append(Anomaly("liaison", "error", 0.0,
                                 f"{link_lost} lignes perdues sur la liaison série pendant le tir."))

    result = RunResult(
        t=grid, rpm=rpm, speed_kmh=speed, omega=omega, alpha=alpha, torque_roller=torque_roller,
        power_w=power_w, power_ch=power_ch, torque_engine=torque_engine,
        zone=tuple(zone) if zone else zone_auto, anomalies=anomalies,
        max_speed=float(speed.max()), max_rpm=float(rpm.max()),
        pulses_b=len(tb), pulses_r=len(tr), inserted=repair.inserted_count,
        removed=len(repair.removed_at), misfires=len(rpm_result.misfire_times),
        residual_pct=residual_pct, loss_torque=loss, atmos_factor=atmos,
        raw_speed_t=tm, raw_speed=omega_raw * radius * 3.6,
        raw_rpm_t=rpm_result.tm, raw_rpm=rpm_result.instant,
        repaired_t=np.asarray(repair.inserted_at + repair.removed_at),
        pulse_times=repair.times, link_lost=link_lost, corrected=corrected,
    )
    _finalize_zone(result, cfg, repair.times)

    if result.peak_power > cfg.max_plausible_power_ch:
        anomalies.append(Anomaly("invraisemblable", "error", result.zone[0],
                                 f"Puissance de {result.peak_power:.1f} ch invraisemblable pour ce moteur : "
                                 "vérifier l'inertie et le diamètre du rouleau."))
    if result.peak_torque > cfg.max_plausible_torque_nm:
        anomalies.append(Anomaly("invraisemblable", "error", result.zone[0],
                                 f"Couple de {result.peak_torque:.1f} N·m invraisemblable pour ce moteur."))
    anomalies.sort(key=lambda a: a.t)
    return result


def change_zone(result: RunResult, zone: tuple[float, float], cfg: Config) -> None:
    """Recalcule courbes et maximums quand l'utilisateur déplace la zone de tir."""
    result.zone = (float(min(zone)), float(max(zone)))
    _finalize_zone(result, cfg, result.pulse_times)
    if not result.has_raw:
        _mark_table_quality(result)


def result_from_table(t, rpm, speed, torque, power, cfg: Config) -> RunResult:
    """Tir relu depuis un fichier CSV ou Excel : seules les colonnes traitées existent."""
    t, unique = np.unique(np.asarray(t, dtype=float), return_index=True)
    rpm = np.asarray(rpm, dtype=float)[unique]
    speed = np.asarray(speed, dtype=float)[unique]
    torque = np.asarray(torque, dtype=float)[unique]
    power = np.asarray(power, dtype=float)[unique]
    radius = cfg.roller_radius_m
    omega = speed / 3.6 / max(radius, 1e-6)
    result = RunResult(
        t=t, rpm=rpm, speed_kmh=speed, omega=omega, alpha=np.gradient(omega, t) if len(t) > 1 else np.zeros_like(t),
        torque_roller=np.zeros_like(t), power_w=power * CH_W, power_ch=power, torque_engine=torque,
        max_speed=float(speed.max()) if len(speed) else 0.0, max_rpm=float(rpm.max()) if len(rpm) else 0.0,
        has_raw=False,
    )
    result.zone = detect_zone(t, omega, result.alpha) if len(t) > 5 else (float(t[0]), float(t[-1]))
    _finalize_zone(result, cfg, np.zeros(0))
    _mark_table_quality(result)
    return result


def _mark_table_quality(result: RunResult) -> None:
    result.quality_reasons = ["tir relu depuis un fichier : impulsions brutes non disponibles"]
    result.quality_label = "n/d"


@dataclass
class LiveValues:
    rpm: float = 0.0
    speed_kmh: float = 0.0
    omega: float = 0.0
    alpha: float = 0.0
    power_ch: float = 0.0
    torque_nm: float = 0.0


def _engine_is_turning(sparks: np.ndarray, roller_stopped: bool) -> bool:
    """Distingue un moteur qui tourne de parasites isolés ou du ronflement du secteur (µs)."""
    if len(sparks) < 4:
        return False
    periods = np.diff(sparks).astype(float)
    if not roller_stopped or len(periods) < 8:
        return True  # rouleau lancé : dans le doute, on montre ce qui est mesuré
    logs = np.log(np.maximum(periods, 1.0))
    # Des parasites sont espacés au hasard ; même avec des étincelles doublées ou manquées,
    # un moteur garde une bonne part de périodes voisines d'un coup ou de deux coups sur l'autre
    if min(np.percentile(np.abs(logs[k:] - logs[:-k]), 40) for k in (1, 2)) > 0.3:
        return False
    typical = float(np.median(periods))
    mains = any(abs(1e6 / typical / hz - 1.0) < 0.006 for hz in (50.0, 60.0, 100.0, 120.0))
    return not (mains and len(periods) >= 20 and np.ptp(periods) < 0.01 * typical)


def live_values(tb_us: np.ndarray, tr_us: np.ndarray, now_us: int, cfg: Config) -> LiveValues:
    """Valeurs instantanées pour les cadrans, à partir des dernières impulsions."""
    values = LiveValues()
    # Seulement les étincelles qui se suivent : sans cela, un parasite de temps en temps après
    # l'arrêt suffit à garder à l'écran le régime des dernières vraies étincelles.
    slowest_us = 60e6 / (max(cfg.rpm_min, 1.0) * max(cfg.sparks_per_rev, 0.1))
    pauses = np.flatnonzero(np.diff(tb_us) > 3.0 * slowest_us)
    sparks = tb_us[pauses[-1] + 1:] if pauses.size else tb_us
    roller_stopped = len(tr_us) < 2 or now_us - tr_us[-2] > STOP_GAP_S * 1e6
    if (len(sparks) and now_us - sparks[-1] < RPM_GAP_S * 1e6
            and _engine_is_turning(sparks[-40:], roller_stopped)):
        recent = sparks[-12:]
        inst = 60e6 / (np.diff(recent) * max(cfg.sparks_per_rev, 0.1))
        inst = inst[(inst >= cfg.rpm_min) & (inst <= cfg.rpm_max)]
        if len(inst):
            values.rpm = float(np.median(inst))

    n = max(cfg.pulses_per_rev, 1)
    if len(tr_us) > n and now_us - tr_us[-1] < STOP_GAP_S * 1e6:
        # Même réparation que pour l'analyse : pas de saut d'aiguille sur une impulsion perdue
        tail = tr_us[-max(48, n + 1):]
        gaps = np.flatnonzero(np.diff(tail) > STOP_GAP_S * 1e6)
        if gaps.size:
            tail = tail[gaps[-1] + 1:]
        recent = repair_roller_pulses((tail - tr_us[-1]) / 1e6).times
        if len(recent) <= n:
            return values
        tm, omega = omega_from_pulses(recent, n)
        current = float(np.median(omega[-3:]))
        # Plus aucune impulsion depuis longtemps : le rouleau tourne forcément moins vite
        waited = (now_us - tr_us[-1]) / 1e6 - recent[-1]
        if waited * n > 2.0 * np.pi / max(current, 1e-6):
            current = min(current, 2.0 * np.pi / (waited * n))
        values.omega = current
        values.speed_kmh = current * cfg.roller_radius_m * 3.6

        mask = tm >= tm[-1] - 0.8
        if mask.sum() >= 4 and tm[mask][-1] > tm[mask][0]:
            smooth = median_filter(omega[mask], size=3, mode="nearest")
            slope = float(np.polyfit(tm[mask], smooth, 1)[0])
            values.alpha = slope
            power_w = max(cfg.total_inertia * slope * current, 0.0)
            values.power_ch = power_w / CH_W
            if values.rpm > 0:
                values.torque_nm = power_w / (values.rpm * 2.0 * np.pi / 60.0)
    return values


G = 9.81


@dataclass
class DropResult:
    inertia: float
    alpha_up: float
    alpha_down: float
    friction_nm: float
    points_up: int
    points_down: int
    warning: str = ""


def inertia_from_drop(t_r_us, pulses_per_rev: int, mass_kg: float, winding_diameter_mm: float) -> DropResult:
    """Inertie du rouleau, mesurée avec une masse qui tombe en déroulant une ficelle.

    Pendant la chute : J·α↑ + C_f = m·r·(g − α↑·r). Puis en roue libre : J·α↓ = −C_f.
    D'où J = m·r·(g − α↑·r) / (α↑ − α↓) : les frottements sont déduits de la roue libre.
    """
    if mass_kg <= 0 or winding_diameter_mm <= 0:
        raise ValueError("Indiquez la masse et le diamètre d'enroulement de la ficelle.")
    times = repair_roller_pulses(np.unique(np.asarray(t_r_us, dtype=np.int64)) / 1e6).times
    tm, omega = omega_from_pulses(times, pulses_per_rev)
    if len(tm) < 6:
        raise ValueError("Trop peu d'impulsions reçues : enroulez la ficelle sur l'axe plutôt que sur le rouleau, "
                         "ou faites tomber la masse de plus haut.")
    # La chute est la plus longue montée de vitesse : si le rouleau tournait encore au départ,
    # son ralentissement précède la chute et ne doit pas être pris pour elle.
    rising = np.diff(median_filter(omega, size=3, mode="nearest")) > 1e-6 * float(np.max(omega))
    start, peak, run_start = 0, 0, 0
    for i, up in enumerate(rising):
        if not up:
            run_start = i + 1
        elif i + 1 - run_start > peak - start:
            start, peak = run_start, i + 1
    # Une première période qui commence avant le lâcher (rouleau encore en train de s'arrêter)
    # donne une vitesse fausse : elle sort de la droite tracée par les suivantes.
    while peak - start > 4:
        slope, intercept = np.polyfit(tm[start + 1:peak], omega[start + 1:peak], 1)
        if abs(omega[start] - (slope * tm[start] + intercept)) <= 0.03 * omega[peak]:
            break
        start += 1
    if peak - start < 3:
        raise ValueError(f"Trop peu de mesures pendant la chute ({peak - start}) : enroulez la ficelle sur l'axe "
                         "plutôt que sur le rouleau, et cliquez sur Démarrer avant de lâcher la masse.")
    alpha_up = float(np.polyfit(tm[start:peak], omega[start:peak], 1)[0])
    if alpha_up <= 0:
        raise ValueError("Aucune accélération mesurée : la masse a-t-elle bien entraîné le rouleau ?")

    warnings = []
    points_down = len(tm) - peak - 2
    if points_down >= 4:
        alpha_down = min(float(np.polyfit(tm[peak + 2:], omega[peak + 2:], 1)[0]), 0.0)
    else:
        alpha_down = 0.0
        warnings.append("Trop peu de roue libre après la chute : les frottements ne sont pas déduits et l'inertie "
                        "est un peu surestimée. Laissez le rouleau ralentir une dizaine de secondes.")
    if peak - start < 8:
        warnings.append(f"Seulement {peak - start} mesures pendant la chute : plus de tours (ficelle sur l'axe, chute plus "
                        "haute, plusieurs aimants) donneraient un résultat plus sûr.")
    radius = winding_diameter_mm / 2000.0
    inertia = mass_kg * radius * (G - alpha_up * radius) / (alpha_up - alpha_down)
    return DropResult(inertia, alpha_up, alpha_down, -inertia * alpha_down, peak - start, max(points_down, 0),
                      " ".join(warnings))


def pulse_rate(times: np.ndarray, now_us: int, window_s: float = 2.0) -> float:
    """Impulsions par seconde sur les dernières secondes, 0 si le signal s'est tu."""
    if len(times) < 2 or now_us - times[-1] > window_s * 1e6:
        return 0.0
    recent = times[times >= now_us - window_s * 1e6]
    if len(recent) < 2:
        return 0.0
    return (len(recent) - 1) / ((recent[-1] - recent[0]) / 1e6)


class RunRecorder:
    """Démarrage et arrêt d'un tir, manuels ou automatiques."""

    IDLE, ARMED, RECORDING = "idle", "armed", "recording"

    def __init__(self) -> None:
        self.state = self.IDLE
        self.start_us = 0
        self.peak_speed = 0.0
        self.auto = False
        self._slowing_since_us: int | None = None
        self._still_since_us: int | None = None

    def arm(self) -> None:
        self.state = self.ARMED

    def cancel(self) -> None:
        self.state = self.IDLE
        self.auto = False

    def start(self, now_us: int, cfg: Config) -> None:
        self.state = self.RECORDING
        self.start_us = now_us - int(cfg.preroll_s * 1e6)
        self.peak_speed = 0.0
        self._slowing_since_us = None
        self._still_since_us = None

    def update(self, live: LiveValues, now_us: int, cfg: Config) -> str | None:
        """Retourne "start" ou "stop" quand le tir automatique change d'état."""
        if self.state == self.ARMED:
            if live.speed_kmh >= cfg.auto_start_kmh and live.alpha > 0:
                self.start(now_us, cfg)
                self.auto = True
                return "start"
        elif self.state == self.RECORDING:
            self.peak_speed = max(self.peak_speed, live.speed_kmh)
            if now_us - self.start_us > cfg.max_run_s * 1e6:
                return "stop"
            # Le rouleau met très longtemps à perdre sa vitesse en roue libre : la fin
            # du tir se juge à la durée de la décélération, pas à la vitesse perdue.
            if self.auto:
                if live.alpha < 0.0:
                    if self._slowing_since_us is None:
                        self._slowing_since_us = now_us
                    elif now_us - self._slowing_since_us >= cfg.auto_stop_coast_s * 1e6:
                        return "stop"
                else:
                    self._slowing_since_us = None
                # Rouleau freiné ou presque arrêté : plus rien ne « ralentit », le tir est pourtant fini
                if live.speed_kmh < 0.5 * cfg.auto_start_kmh:
                    if self._still_since_us is None:
                        self._still_since_us = now_us
                    elif now_us - self._still_since_us >= min(cfg.auto_stop_coast_s, 1.0) * 1e6:
                        return "stop"
                else:
                    self._still_since_us = None
        return None

    def finish(self) -> None:
        self.state = self.IDLE
        self.auto = False
