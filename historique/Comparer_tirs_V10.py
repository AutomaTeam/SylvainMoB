import os
import pandas as pd
import numpy as np
import matplotlib.pyplot as plt
from tkinter import Tk, filedialog

# ==========================================
# SELECTION DES FICHIERS CSV (Interface Tkinter)
# ==========================================
def choisir_fichier(titre, bureau_path):
    root = Tk()
    root.withdraw() # Cacher la fenêtre principale Tkinter
    root.attributes('-topmost', True) # Mettre la fenêtre au premier plan
    
    filepath = filedialog.askopenfilename(
        initialdir=bureau_path,
        title=titre,
        filetypes=[("Fichiers CSV", "*.csv"), ("Tous les fichiers", "*.*")]
    )
    root.destroy()
    return filepath

# Chemin du Bureau (compatible Windows / Mac / Linux)
bureau_path = os.path.join(os.path.expanduser('~'), 'Desktop')

print("Sélection du Premier Tir...")
fichier_1 = choisir_fichier("Sélectionnez le 1er fichier CSV (Tir N°1)", bureau_path)

if not fichier_1:
    print("Annulation : Aucun premier fichier sélectionné.")
    exit()

print("Sélection du Second Tir...")
fichier_2 = choisir_fichier("Sélectionnez le 2ème fichier CSV (Tir N°2)", bureau_path)

if not fichier_2:
    print("Annulation : Aucun second fichier sélectionné.")
    exit()

# Nom des fichiers pour les légendes du graphique
nom_tir1 = os.path.basename(fichier_1)
nom_tir2 = os.path.basename(fichier_2)

# ==========================================
# LECTURE ET CHARGEMENT DES DONNÉES
# ==========================================
try:
    df1 = pd.read_csv(fichier_1)
    df2 = pd.read_csv(fichier_2)
except Exception as e:
    print(f"Erreur de lecture des fichiers CSV : {e}")
    exit()

# Vérification des colonnes nécessaires
cols_requises = ['Temps (s)', 'RPM Moteur', 'Vitesse (km/h)', 'Couple Moteur (Nm)', 'Puissance (ch)']
for col in cols_requises:
    if col not in df1.columns or col not in df2.columns:
        print(f"Erreur : La colonne '{col}' est manquante dans l'un des fichiers CSV.")
        exit()

# ==========================================
# CALCUL ET SYNTHÈSE STATISTIQUE
# ==========================================
p_max1, rpm_p_max1 = df1['Puissance (ch)'].max(), df1.loc[df1['Puissance (ch)'].idxmax(), 'RPM Moteur']
c_max1, rpm_c_max1 = df1['Couple Moteur (Nm)'].max(), df1.loc[df1['Couple Moteur (Nm)'].idxmax(), 'RPM Moteur']

p_max2, rpm_p_max2 = df2['Puissance (ch)'].max(), df2.loc[df2['Puissance (ch)'].idxmax(), 'RPM Moteur']
c_max2, rpm_c_max2 = df2['Couple Moteur (Nm)'].max(), df2.loc[df2['Couple Moteur (Nm)'].idxmax(), 'RPM Moteur']

print("\n" + "="*55)
print(" COMPARATIF DES PERFORMANCES ")
print("="*55)
print(f"TIR 1 [{nom_tir1}] :")
print(f"  • Puissance Max : {p_max1:.2f} ch  à  {rpm_p_max1:.0f} tr/min")
print(f"  • Couple Max    : {c_max1:.2f} Nm  à  {rpm_c_max1:.0f} tr/min")
print("-"*55)
print(f"TIR 2 [{nom_tir2}] :")
print(f"  • Puissance Max : {p_max2:.2f} ch  à  {rpm_p_max2:.0f} tr/min")
print(f"  • Couple Max    : {c_max2:.2f} Nm  à  {rpm_c_max2:.0f} tr/min")
print("="*55)

# ==========================================
# AFFICHAGE DES GRAPHIQUES COMPARATIFS
# ==========================================
fig, axes = plt.subplots(2, 2, figsize=(14, 8))
fig.suptitle(f"COMPARATIF DE TIRS DYNO\nTir 1: {nom_tir1}  vs  Tir 2: {nom_tir2}", fontsize=13, fontweight='bold')

# 1. Couple vs RPM
axes[0, 1].plot(df1['RPM Moteur'], df1['Couple Moteur (Nm)'], 'b-', label=f'Tir 1 : {c_max1:.2f} Nm  à  {rpm_c_max1:.0f} tr/min', linewidth=2)
axes[0, 1].plot(df2['RPM Moteur'], df2['Couple Moteur (Nm)'], 'r--', label=f'Tir 2 : {c_max2:.2f} Nm  à  {rpm_c_max2:.0f} tr/min', linewidth=2)
axes[0, 1].set_title('Couple Moteur (Nm) vs Régime Moteur (tr/min)', fontweight='bold')
axes[0, 1].set_xlabel('RPM Moteur')
axes[0, 1].set_ylabel('Couple (Nm)')
axes[0, 1].grid(True, linestyle='--', alpha=0.6)
axes[0, 1].legend(loc='upper left')

# 2. Puissance vs RPM
axes[1, 1].plot(df1['RPM Moteur'], df1['Puissance (ch)'], 'b-', label=f'Tir 1 : {p_max1:.2f} Nm  à  {rpm_p_max1:.0f} tr/min', linewidth=2)
axes[1, 1].plot(df2['RPM Moteur'], df2['Puissance (ch)'], 'r--', label=f'Tir 2 : {p_max2:.2f} Nm  à  {rpm_p_max2:.0f} tr/min', linewidth=2)
axes[1, 1].set_title('Puissance (ch) vs Régime Moteur (tr/min)', fontweight='bold')
axes[1, 1].set_xlabel('RPM Moteur')
axes[1, 1].set_ylabel('Puissance (ch)')
axes[1, 1].grid(True, linestyle='--', alpha=0.6)
axes[1, 1].legend(loc='upper left')

# 3. Vitesse vs Temps
axes[1, 0].plot(df1['Temps (s)'], df1['Vitesse (km/h)'], 'b-', label='Tir 1', linewidth=1.8)
axes[1, 0].plot(df2['Temps (s)'], df2['Vitesse (km/h)'], 'r--', label='Tir 2', linewidth=1.8)
axes[1, 0].set_title('Vitesse (km/h) vs Temps (s)', fontweight='bold')
axes[1, 0].set_xlabel('Temps (s)')
axes[1, 0].set_ylabel('Vitesse (km/h)')
axes[1, 0].grid(True, linestyle='--', alpha=0.6)
axes[1, 0].legend(loc='upper left')

# 2. RPM vs Temps
axes[0, 0].plot(df1['Temps (s)'], df1['RPM Moteur'], 'b-', label=f'Tir 1', linewidth=2)
axes[0, 0].plot(df2['Temps (s)'], df2['RPM Moteur'], 'r--', label=f'Tir 2', linewidth=2)
axes[0, 0].set_title('Régime Moteur (tr/min)vs Temps (s) ', fontweight='bold')
axes[0, 0].set_xlabel('Temps (s)')
axes[0, 0].set_ylabel('RPM Moteur')
axes[0, 0].grid(True, linestyle='--', alpha=0.6)
axes[0, 0].legend(loc='upper left')

plt.tight_layout()
plt.show()