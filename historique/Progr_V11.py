import os
import time
from datetime import datetime
import serial
import numpy as np
import pandas as pd
import matplotlib.pyplot as plt
from scipy.signal import savgol_filter

# ==========================================
# CONFIGURATION BANC D'ESSAI & CAPTEURS
# ==========================================
PORT_SERIE       = 'COM4'         # Adaptez à votre port COM (ex: 'COM3' ou '/dev/ttyUSB0')
BAUD_RATE        = 115200
DUREE_TEST       = 10.0           # Durée exacte du tir en secondes (Max 10s)

DENTS_ROULEAU    = 1              # 1 seul aimant sur le rouleau
DIAMETRE_ROULEAU = 0.125          # Diamètre du rouleau en mètres (125 mm)
RAYON_ROULEAU    = DIAMETRE_ROULEAU / 2.0  # 0.0625 m

# INERTIE DU ROULEAU (J) en kg.m²
J_ROULEAU        = 4.0            # Ajustez selon l'inertie réelle de votre rouleau

# PARAMÈTRES DU FILTRE SAVITZKY-GOLAY
WINDOW_LENGTH    = 11             # Taille de la fenêtre (nombre impair)
POLY_ORDER       = 2              # Ordre du polynôme

# ==========================================
# ACQUISITION DES DONNÉES SÉRIE
# ==========================================
print(f"Connexion au port {PORT_SERIE}...")
try:
    ser = serial.Serial(PORT_SERIE, BAUD_RATE, timeout=1)
    time.sleep(2)
    ser.reset_input_buffer()
except Exception as e:
    print(f"Erreur de connexion : {e}")
    exit()

input("\n>>> Appuyez sur [ENTRÉE] puis lancez le tir d'essai (10s max)... <<<")

t_bougie_micros = []
t_rouleau_micros = []

start_time = time.time()
print("Acquisition en cours...")

while (time.time() - start_time) < DUREE_TEST:
    if ser.in_waiting:
        line = ser.readline().decode('utf-8', errors='ignore').strip()
        parts = line.split(',')
        if len(parts) == 2:
            tag, val = parts[0], parts[1]
            try:
                micros_val = float(val)
                if micros_val > 0:
                    if tag == 'B':
                        t_bougie_micros.append(micros_val)
                    elif tag == 'R':
                        t_rouleau_micros.append(micros_val)
            except ValueError:
                pass

ser.close()
print(f"Acquisition terminée : {len(t_bougie_micros)} impulsions Bougie, {len(t_rouleau_micros)} impulsions Rouleau.")

if len(t_bougie_micros) < 10 or len(t_rouleau_micros) < 10:
    print("Erreur : Nombre d'impulsions insuffisant pour calculer le tir.")
    exit()

# ==========================================
# TRAITEMENT DES TIMESTAMPS ET SYNCHRONISATION
# ==========================================
t_b_brut = np.sort(np.array(t_bougie_micros)) * 1e-6
t_r_brut = np.sort(np.array(t_rouleau_micros)) * 1e-6

# Calcul de la vitesse brute du rouleau pour identifier le départ réel de l'essai
dt_r_brut = np.diff(t_r_brut)
vitesse_brute_kmh = ((2.0 * np.pi / DENTS_ROULEAU) / dt_r_brut) * RAYON_ROULEAU * 3.6
t_r_mid_brut = t_r_brut[1:]

# Recherche du moment précis où le rouleau commence à accélérer (> 2 km/h)
indices_depart = np.where(vitesse_brute_kmh > 2.0)[0]
if len(indices_depart) > 0:
    idx_start = indices_depart[0]
    t0 = t_r_mid_brut[idx_start]
else:
    t0 = min(t_b_brut[0], t_r_brut[0])

# Synchronisation et recalage à t = 0 au moment du départ du rouleau
t_b = t_b_brut - t0
t_r = t_r_brut - t0

# Filtrage pour ne garder que les données de l'accélération (0 à 10 secondes)
masque_b = (t_b >= 0) & (t_b <= DUREE_TEST)
masque_r = (t_r >= 0) & (t_r <= DUREE_TEST)

t_b = t_b[masque_b]
t_r = t_r[masque_r]

# Grille temporelle uniforme calée strictement sur les 10 secondes max
t_eval = np.linspace(0, min(DUREE_TEST, max(t_b[-1] if len(t_b)>0 else DUREE_TEST, t_r[-1] if len(t_r)>0 else DUREE_TEST)), 300)

# ==========================================
# CALCULS RPM ET VITESSE
# ==========================================
# 1. Régime Moteur (RPM) & Correction des décrochages
dt_b = np.diff(t_b)
rpm_inst = 60.0 / dt_b
t_b_mid = t_b[1:]

valid_b = (rpm_inst >= 600) & (rpm_inst <= 15000)
rpm_interp = np.interp(t_eval, t_b_mid[valid_b], rpm_inst[valid_b])

# Suppression des chutes isolées de RPM (ratés d'étincelle)
diff_rpm = np.diff(rpm_interp, prepend=rpm_interp[0])
masque_rpm_valide = ~(diff_rpm < -300)
rpm_corrige = np.interp(t_eval, t_eval[masque_rpm_valide], rpm_interp[masque_rpm_valide])

# 2. Vitesse Rouleau (km/h) & Vitesse Angulaire (rad/s)
dt_r = np.diff(t_r)
w_rouleau_inst = (2.0 * np.pi / DENTS_ROULEAU) / dt_r
t_r_mid = t_r[1:]

w_rouleau_interp = np.interp(t_eval, t_r_mid, w_rouleau_inst)
vitesse_kmh = w_rouleau_interp * RAYON_ROULEAU * 3.6

# ==========================================
# LISSAGE SAVITZKY-GOLAY & CALCULS PHYSIQUES
# ==========================================
if len(w_rouleau_interp) >= WINDOW_LENGTH:
    w_rouleau_smooth = savgol_filter(w_rouleau_interp, WINDOW_LENGTH, POLY_ORDER)
else:
    w_rouleau_smooth = w_rouleau_interp

# Accélération angulaire (rad/s²)
alpha_rouleau = np.gradient(w_rouleau_smooth, t_eval)

# Calcul Puissance et Couple au Rouleau
couple_rouleau_brut = J_ROULEAU * alpha_rouleau
puissance_watts_brut = couple_rouleau_brut * w_rouleau_smooth
puissance_ch_brut = puissance_watts_brut / 735.499

# Vitesse moteur en rad/s
w_moteur_interp = rpm_corrige * (2.0 * np.pi / 60.0)
w_moteur_interp[w_moteur_interp < 1.0] = 1.0  # Protection division par zéro

# Couple Moteur brut
couple_moteur_brut = puissance_watts_brut / w_moteur_interp

# Lissage des courbes finales
if len(t_eval) >= WINDOW_LENGTH:
    puissance_ch_lisse = savgol_filter(puissance_ch_brut, WINDOW_LENGTH, POLY_ORDER)
    couple_moteur_lisse = savgol_filter(couple_moteur_brut, WINDOW_LENGTH, POLY_ORDER)
else:
    puissance_ch_lisse = puissance_ch_brut
    couple_moteur_lisse = couple_moteur_brut

# Nettoyage des valeurs négatives
puissance_ch_lisse[puissance_ch_lisse < 0] = 0
couple_moteur_lisse[couple_moteur_lisse < 0] = 0

# ==========================================
# ENREGISTREMENT DU FICHIER CSV SUR LE BUREAU
# ==========================================
df_result = pd.DataFrame({
    'Temps (s)': np.round(t_eval, 4),
    'RPM Moteur': np.round(rpm_corrige, 1),
    'Vitesse (km/h)': np.round(vitesse_kmh, 2),
    'Couple Moteur (Nm)': np.round(couple_moteur_lisse, 2),
    'Puissance (ch)': np.round(puissance_ch_lisse, 2)
})

horodatage = datetime.now().strftime("%Y-%m-%d_%HH%MM")
filename_csv = f"tir_dyno_{horodatage}.csv"

bureau_path = os.path.join(os.path.expanduser('~'), 'Desktop')
chemin_complet = os.path.join(bureau_path, filename_csv)

df_result.to_csv(chemin_complet, index=False)
print(f"Fichier de résultat enregistré : {chemin_complet}")

# ==========================================
# AFFICHAGE DES GRAPHIQUES
# ==========================================
fig, (ax1, ax3) = plt.subplots(2, 1, figsize=(11, 8))

# GRAPH 1 : RPM ET VITESSE EN FONCTION DU TEMPS
ax1.plot(t_eval, rpm_corrige, 'r-', label='Régime Moteur (tr/min)', linewidth=1.8)
ax1.set_xlabel('Temps (s)', fontweight='bold')
ax1.set_ylabel('Régime Moteur (tr/min)', color='r', fontweight='bold')
ax1.grid(True, linestyle='--', alpha=0.6)

ax2 = ax1.twinx()
ax2.plot(t_eval, vitesse_kmh, 'b-', label='Vitesse (km/h)', linewidth=1.8)
ax2.set_ylabel('Vitesse (km/h)', color='b', fontweight='bold')

lines_1, labels_1 = ax1.get_legend_handles_labels()
lines_2, labels_2 = ax2.get_legend_handles_labels()
ax1.legend(lines_1 + lines_2, labels_1 + labels_2, loc='upper left')
ax1.set_title('RÉGIME ET VITESSE EN FONCTION DU TEMPS (10s Max)', fontweight='bold')

# GRAPH 2 : COUPLE ET PUISSANCE EN FONCTION DU RPM
ax3.plot(rpm_corrige, couple_moteur_lisse, color='darkorange', linewidth=2.0, label='Couple Moteur (Nm)')
ax3.set_xlabel('Régime Moteur (tr/min)', fontweight='bold')
ax3.set_ylabel('Couple Moteur (Nm)', color='darkorange', fontweight='bold')
ax3.grid(True, linestyle='--', alpha=0.6)

ax4 = ax3.twinx()
ax4.plot(rpm_corrige, puissance_ch_lisse, color='forestgreen', linewidth=2.0, label='Puissance (ch)')
ax4.set_ylabel('Puissance (ch)', color='forestgreen', fontweight='bold')

lines_3, labels_3 = ax3.get_legend_handles_labels()
lines_4, labels_4 = ax4.get_legend_handles_labels()
ax3.legend(lines_3 + lines_4, labels_3 + labels_4, loc='upper left')
ax3.set_title('COUPLE ET PUISSANCE EN FONCTION DU RÉGIME MOTEUR', fontweight='bold')

plt.tight_layout()
plt.show()