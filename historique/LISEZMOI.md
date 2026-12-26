# Historique : les programmes d'avant le logiciel

Ces deux scripts sont ceux qu'utilisait le banc avant le logiciel actuel. Ils sont gardés tels quels, pour mémoire :
le logiciel les remplace entièrement et n'en a pas besoin pour fonctionner.

| Fichier | Rôle | Remplacé dans le logiciel par |
|---|---|---|
| `Progr_V11.py` | Acquisition de 10 s sur le port série, calculs, CSV sur le Bureau, 2 graphiques | Tableau de bord et page Analyse |
| `Comparer_tirs_V10.py` | Comparaison de deux fichiers CSV, 4 graphiques | Page Comparaison, bouton **Ajouter un fichier...** |

## Ce qu'ils ont apporté au logiciel

- **Le diamètre du rouleau, 125 mm**, et 1 aimant : ce sont maintenant les valeurs par défaut.
- **Le format de leurs CSV**, que le logiciel relit : la page Comparaison et le bouton **Relire un fichier** de l'Analyse
  acceptent ces fichiers. C'est vérifié par un test, sur un fichier réellement produit par `Progr_V11.py`
  (`logiciel/tests/donnees/tir_format_V11_simule.csv`, issu d'un tir simulé).

## Ce que l'analyse de ces programmes a montré

**L'origine des pics de 36 ch et 100 N·m de la page 8 du PDF est confirmée.** Le vrai code de `Progr_V11.py` a été exécuté
sans modification de ses calculs sur des impulsions simulées, filtrées par l'anti-rebond du firmware, puis comparé à la
vérité physique et au nouveau logiciel (20 tirs par cas) :

| Impulsions rouleau | `Progr_V11.py` : erreur sur la puissance max | Nouveau logiciel |
|---|---|---|
| Aucune perdue | +1,4 % | +0,1 % |
| 4 % perdues | **+838 % en moyenne, jusqu'à +1 513 %** | +0,1 % |
| 4 % perdues, parasites et ratés | +2 048 % en moyenne | +0,4 % |

Les formules de V11 étaient justes : sans défaut, il retrouve la bonne puissance. Le problème vient de ce qui manquait autour :

1. **Aucune protection contre une impulsion rouleau perdue.** Les périodes sont interpolées telles quelles, puis
   dérivées : une seule impulsion manquée fait chuter puis remonter la vitesse, et la dérivée explose.
2. **Les ratés d'allumage ne sont qu'en partie corrigés.** Le test `diff_rpm < -300` sur la grille interpolée ne retire
   que le point où la chute commence : si elle s'étale sur plusieurs points de la grille, les suivants restent.
3. **Puissance et couple sont tracés contre le régime sur les 10 s entières**, montées et descentes comprises, d'où les
   boucles des graphiques du PDF. Le logiciel ne trace que la phase d'accélération, déplaçable à la souris.
4. **Le rebouclage de `micros()` n'est pas géré** : son compteur repart de zéro toutes les 71,6 minutes. Si cela tombe
   pendant un tir, le tri mélange les horodatages et le tir est faux. C'est rare, mais le logiciel le gère.

Dans `Comparer_tirs_V10.py`, les maximums sont pris sur les points bruts, donc sur les pics aberrants quand il y en a,
et la légende de la puissance affiche « Nm » au lieu de « ch ».

## L'inertie de 4,0 kg·m² est à vérifier

`Progr_V11.py` utilise J = 4,0 kg·m², avec le commentaire « Ajustez selon l'inertie réelle de votre rouleau ».
Pour un rouleau d'acier plein de 125 mm de diamètre, cette inertie demanderait **plus de 20 m de long** (plus de 2 tonnes).
C'est donc probablement une valeur d'attente, sauf si un gros volant d'inertie est monté sur l'axe.
Comme la puissance est proportionnelle à J, les puissances calculées par V11 peuvent être fausses d'un facteur important.
**À mesurer avec l'assistant de masse tombante** (page Réglages) avant tout chiffre définitif.

C'est aussi pour cela qu'un fichier de V11 et un tir du logiciel ne se comparent pas directement : le logiciel le signale.

## Autres différences avec le PDF

- V11 calcule sur une grille de 300 points, le PDF en demande 400 : le logiciel en utilise 400.
- V11 nomme ses fichiers comme `tir_dyno_2026-11-02_19H16M.csv`, le PDF comme `tir_dyno_2026-11-02_1916.csv` : le
  logiciel suit le PDF, et relit les deux.
