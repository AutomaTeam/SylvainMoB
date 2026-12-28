# Banc de puissance pour mobylette, sur Arduino UNO

Le logiciel complet décrit dans `Trans_sylvain_261031_131119.pdf`, adapté du Yún à l'UNO :
le firmware horodate les impulsions, le PC calcule et affiche tout.

## Démarrer

**Version 3.1.1** · [Guide de mise en service R4 et de nettoyage des tirs](GUIDE_V3.txt).

Sur **UNO R4 Minima**, ouvrir le croquis `firmware/BancPuissance_UNO/BancPuissance_UNO.ino`
dans Arduino IDE et choisir la carte UNO R4 Minima. Le téléversement intégré est réservé à la R3.
Le bouton USB peut envoyer **Entrée**, **F8** ou Espace. La R4 accepte aussi un poussoir entre D4 et GND.
La **carte ardyno** (2STROKESTUFFING), enfichée sur la R3 ou la R4, est reconnue par le firmware 2.4 : voir
[Carte ardyno](#carte-ardyno).
Dans Analyse, délimitez la montée en vitesse puis choisissez **Garder la zone en copie**.
Les tirs affichés peuvent être renommés et recherchés par qualité dans l’historique.

Le **Guide rapide** (F1) permet de rejoindre directement une étape.
**Alt + Début** revient au tableau de bord. **F11** bascule le plein écran.

Dans **Historique**, choisissez les tirs réels ou simulés, puis cherchez une date, une note
ou un réglage. Double-cliquez sur un tir pour l’analyser. Pour comparer plusieurs tirs,
maintenez Ctrl en cliquant sur les lignes puis choisissez **Comparer la sélection**.
Changer de filtre efface la sélection. Après une copie manuelle de fichiers dans le dossier,
cliquez sur **Actualiser**.

Dans le ZIP Windows publié, double-cliquer sur **`BancPuissance.exe`** en gardant `_internal` à côté : rien à installer.
Depuis les sources, **`Lancer_BancPuissance.bat`**.

Pour le découvrir sans matériel : **Tableau de bord**, puis **Simulateur**, puis **Jouer un tir complet**.
Tout ce qui vient du simulateur est marqué « simulé », y compris dans les rapports.

Pour voir à quoi ressemble le logiciel après deux séances de réglage : **`Lancer_DEMO.bat`**. Il ouvre un faux
historique de 19 tirs (galets, puis gicleur) rangé dans un dossier à part, `%TEMP%\BancPuissance_DEMO` :
le vrai historique et les vrais réglages ne sont jamais touchés. Les notes de ces tirs commencent par « DÉMO ».

## Jour du premier essai

**À préparer** : la mobylette et le banc câblés, l'UNO et son câble USB, l'alimentation 12 V du capteur de rouleau,
deux fils Dupont mâle-mâle, une ficelle solide d'environ 2 m, une masse de 5 à 10 kg pesée précisément
(sac de sable, haltère), un mètre ou un pied à coulisse. Facultatif : un module BME280 ou BMP280 pour la
température et la pression (environ 5 €), un thermocouple K à rondelle de bougie avec un module MAX6675 (environ
10 €), une sonde lambda large bande avec son contrôleur à sortie 0-5 V (voir **Capteurs moteur**).

Inutile d'apprendre cette liste : tant que la mise en service n'est pas finie, le **Tableau de bord** affiche en
haut la prochaine étape, avec un bouton qui y mène. La page **Dépannage** donne la liste complète.

0. **Plan de montage.** Page **Câblage**, décrire le montage tel qu'il est réellement câblé (capteurs, résistances,
   alimentations, masses, nombre d'aimants). Le schéma se redessine et les erreurs apparaissent en rouge, numérotées
   sur le schéma. Le corriger avant d'aller plus loin : tout l'assistant s'y réfère.
1. **Firmware.** Brancher l'UNO en USB. Pour la R3, page **Câblage**, **Téléverser · UNO R3**. Pour la R4, utilisez Arduino IDE comme indiqué plus haut. Si cela échoue, le code
   source est dans `firmware/BancPuissance_UNO/`, à ouvrir dans l'[IDE Arduino](https://www.arduino.cc/en/software).
2. **Connexion.** **Tableau de bord**, choisir le port, **Connecter**.
3. **Vérification guidée.** Page **Dépannage**, **Commencer la vérification**. Sept étapes, environ cinq minutes :
   plan, liaison, autotest (fils D5-D2 et D6-D3), capteurs au repos, 5 tours de rouleau à la main, ralenti, coups de
   gaz. Chaque mesure est comparée au plan ; en cas d'écart, les causes probables s'affichent, classées d'après le
   montage décrit. Ne passer aux tirs qu'avec le **bilan** « Montage validé ».
4. **Rouleau.** **Réglages** : mesurer et saisir le diamètre du rouleau, puis **Mesurer l'inertie par masse
   tombante**, mobylette retirée, avec trois lâchers. Cocher la confirmation. Les tirs faits avant gardent l'ancienne
   inertie : le logiciel propose alors de les recalculer (aussi depuis l'**Historique**, **Tout recalculer**).
5. **Tirs.** Remettre la mobylette, **Armer le départ automatique**, puis gaz à fond. Faire au moins trois tirs
   identiques et les comparer : la page **Comparaison** indique la répétabilité, donc le plus petit gain mesurable.

## Montage et dépannage

**Page Câblage : le plan de montage.** Quatre onglets décrivent ce qui est réellement câblé : *Bougie* (pince,
PC817, R1 à R4, Zener, alimentation de l'étage), *Rouleau* (modèle de capteur, alimentation, résistance de rappel,
pont diviseur, aimants, distance), *Masses* (masses communes, en étoile, câble blindé, bougie antiparasite, PC sur
secteur, ferrite) et *Moteur* (deux-temps ou quatre-temps, ralenti, régime et vitesse maximaux, capteur d'air,
température moteur, sonde lambda).
**Partir d'un modèle...** propose le montage conseillé, le schéma du PDF tel quel, un montage isolé, ou un montage
simple sans 12 V (A3144 et 4 aimants).

À chaque modification :
- le **schéma** se redessine avec vos valeurs, et un repère numéroté marque chaque composant en cause ;
  **Surligner les masses** colore la masse de l'UNO et la masse isolée de l'étage bougie ;
- les **tensions sur D3** sont calculées (résistance de rappel interne de l'UNO comprise) et comparées aux seuils
  de l'ATmega328P : 3,0 V minimum à l'état haut, 1,5 V maximum à l'état bas, jamais plus de 5,5 V ;
- le **contrôle du montage** signale par exemple une masse de capteur non reliée, une alimentation isolée dont la
  masse est quand même reliée à l'UNO, un capteur sous-alimenté, un PNP câblé comme un NPN, 12 V sans pont
  diviseur, un aimant hors de portée, un PC817 trop faiblement chargé ;
- **les réglages suivent** : passer à 4 aimants raccourcit tout seul l'anti-rebond du rouleau (sinon la vitesse
  plafonnerait à 44 km/h) ; choisir un quatre-temps règle les étincelles par tour ;
- **Où relier les masses** dit, pour ce montage, ce qui doit arriver au GND de l'UNO et ce qui doit en rester séparé ;
- **Annuler** et **Rétablir** (Ctrl+Z, Ctrl+Y) reviennent sur n'importe quelle modification, modèle appliqué compris ;
- après une vérification guidée réussie, toute modification du plan est listée sous le plan (« Modifié depuis la
  vérification du… : R4 330 Ω → 2,2 kΩ »). **Revenir au plan vérifié** l'annule d'un clic ; sinon la mise en
  service redemande une vérification. Changer un anti-rebond ne la redemande pas.

**Page Dépannage.**
- **Vérification guidée** : sept étapes avec mesures réelles. Elle reconnaît notamment un fil d'autotest oublié, une
  entrée en l'air qui recopie le 50 Hz du secteur, des fils D2 et D3 échangés, des passages d'aimant manqués ou
  comptés en double, des étincelles doublées ou manquées, un ralenti doublé (mauvais réglage d'étincelles par tour),
  des parasites d'allumage sur le rouleau (impulsions tombant au même instant qu'une étincelle), des redémarrages de
  l'UNO, et la vitesse ou le régime qui touche le plafond de l'anti-rebond (correction en un clic).
- **J'ai un problème** : huit pannes (pas de régime, régime faux, pas de vitesse, vitesse qui saute, redémarrages,
  Arduino introuvable, puissance fausse, capteur d'air), traitées par quelques questions. Les valeurs à lire au
  multimètre sont calculées pour votre montage (« entre D3 et GND, vous devez lire environ 4,1 V »).
- **Surveillance en direct** : pendant toute l'utilisation, pas seulement pendant la vérification, le logiciel
  analyse les signaux toutes les quatre secondes. Il devine l'état du banc (moteur arrêté, au ralenti, en charge) et
  cherche les signatures d'un défaut de montage :
  - parasites d'allumage sur le rouleau ;
  - entrée en l'air qui recopie le secteur ;
  - étincelles doublées ;
  - passages d'aimant manqués ;
  - redémarrages de l'UNO ;
  - coupures USB ;
  - vitesse ou régime au plafond de l'anti-rebond, y compris au-delà, quand une impulsion sur deux est coupée et que
    la vitesse affichée tombe de moitié.

  Une alerte doit se confirmer deux fois avant d'apparaître. Elle s'affiche en rouge sur le **Tableau de bord**
  (bouton **Que faire ?**), dans le **Diagnostic** et en bas de la barre latérale, avec ses causes probables classées
  d'après le plan. **Ignorer** la masque jusqu'à la prochaine connexion. **Ne plus signaler** la désactive sur ce
  banc, même après reconnexion, pour une alerte qui revient alors que le montage est bon ; **Tout réactiver**, en bas
  de la page des alertes, les fait revenir.
- **Apprendre le bruit normal de mon banc** (page des alertes) : une fois le montage validé, faire tourner le moteur
  au ralenti puis entraîner le rouleau pendant une minute. Le logiciel relève les seuils d'alerte trop sévères pour
  ce banc (jamais au-delà d'un plafond, jamais à la baisse) et dit lesquels ; **Revenir aux seuils d'origine** les
  oublie. Un bruit trop fort pour être normal est signalé au lieu d'être appris.
- **Paquet pour demander de l'aide** : un zip sur le Bureau, à envoyer tel quel. Il contient le plan de montage et
  son schéma, les réglages, les alertes, le bilan de la dernière vérification, les échanges avec l'Arduino, le
  journal d'erreurs, les trois derniers tirs et les deux dernières minutes d'impulsions brutes (et de sonde lambda).
- **Relire un paquet d'aide...** rejoue ce flux fenêtre par fenêtre avec les réglages du banc d'origine : quelle
  mesure a déclenché quelle alerte, à quel point chaque grandeur approche son seuil, ce qu'un apprentissage
  donnerait, et les tirs recalculés. Aussi en ligne de commande : `BancPuissance.exe --paquet aide.zip rapport.txt`.
- **Mise en service** : six étapes, du plan de montage au premier vrai tir, cochées d'elles-mêmes au fil de l'eau.
- Avec le simulateur, **Panne simulée** reproduit huit défauts pour voir l'assistant les trouver.

**Chaque tir est aussi contrôlé.** L'onglet **Analyse > Conseils de réglage** commence par ce que ses impulsions
brutes disent du montage : parasites, aimant manqué, plafond de l'anti-rebond, redémarrages, lignes perdues. La cause
la plus probable d'après le plan est indiquée.

**Coupure USB** : si les parasites d'allumage font décrocher l'USB de l'UNO, le logiciel se reconnecte tout seul dès
que le port réapparaît (pendant trois minutes). Il signale la coupure comme un défaut de montage.

Après un redémarrage de l'UNO, son firmware reprend ses anti-rebonds par défaut : le logiciel les renvoie
tout seul, sinon la vitesse ou le régime pourrait plafonner sans prévenir.

## Régler la mobylette

1. **Réglages > Moteur > Transmission** : indiquer *Variateur* ou *Rapport fixe*. La détection automatique se trompe
   quand l'embrayage et le variateur tiennent le même régime.
2. **Tableau de bord > Fiche réglage...** : noter ce qui est monté (gicleur, aiguille, galets, ressort de poussée,
   embrayage, pot, bougie, pression du pneu...). Chaque tir garde cette fiche. Le tableau de bord compte les tirs faits
   avec : 3 par réglage.
3. **Feu vert avant chaque tir** : sous les boutons de tir, le tableau de bord dit ce qui rendrait le tir douteux.
   Il vérifie la liaison, les alertes de montage et le moteur en marche, décompte 90 secondes de repos depuis le
   tir précédent, et signale une puissance seulement indicative tant que le rouleau et l'inertie ne sont pas
   mesurés. Avec un thermocouple, la température remplace le décompte : moteur froid sous 80 °C, trop chaud
   au-delà de 230 °C, ou à plus de 10 °C des tirs précédents de la séance. Rien n'est bloquant.
   Un bip marque l'armement, le départ et la fin du tir, la fin du repos et une alerte de montage (à couper dans
   **Réglages**). **Grand affichage** ouvre les chiffres en très gros, lisibles depuis la selle (Espace ou Entrée démarre ou
   arrête le tir, F11 plein écran).
4. **Analyse > Conseils de réglage** : pistes tirées du tir.
   - **Embrayage** : régime de décollage, à comparer au couple et à la puissance maximaux. Il est jugé trop tôt, bien
     placé ou trop tard, et le patinage anormalement long est signalé.
   - **Variateur** : régime tenu pendant son passage, comparé au régime de puissance maxi. Le logiciel conseille
     des galets plus légers ou plus lourds, ou un ressort de poussée plus dur ou plus souple, et signale le bout de
     course.
   - **Ratés gaz ouverts** : en haut du régime ou répartis sur le tir, avec les causes possibles.
   - **Courbe** (rapport fixe) : trou de puissance, puissance qui monte encore en fin de tir, chute après le pic.
   - **Carburation**, avec une sonde lambda : mélange pauvre à pleine charge (au-delà de 13,8 AFR, risque de serrage :
     gicleur plus gros), un peu pauvre (13,3 à 13,8), plutôt riche ou trop riche (sous 11,5 AFR : gicleur plus petit),
     ou correct (12,5 à 13,3 AFR). L'onglet **Richesse** trace l'AFR en fonction du régime pendant la zone de mesure.
5. **Journal de réglage** : la séance du jour, réglage par réglage, dans l'ordre où ils ont été essayés.
   - Chaque réglage est comparé à celui d'où l'on vient, même après un retour en arrière.
   - **Meilleur réglage** : jugé sur le temps d'accélération (sinon sur la puissance), parmi les réglages qui ont
     au moins 2 tirs ; le journal dit si son avance est démontrée ou reste dans la dispersion.
   - **Prochain essai** : combien de tirs restent à faire, s'il faut garder le changement ou revenir en arrière,
     puis la piste suivante tirée du dernier tir. Il prévient aussi si la fiche préparée change plusieurs choses.
   - **Moteur qui chauffe** : si la puissance baisse à chaque tir d'un même réglage (2 % ou plus, de façon
     régulière), le journal le signale. Le réglage essayé en dernier paraîtrait sinon moins bon qu'il n'est. Si elle
     monte, c'est que le moteur n'était pas encore chaud au début. Avec un thermocouple, il cite les températures.
   - **Rapport PDF** : la séance en un PDF sur le Bureau (meilleur réglage, réglages essayés, courbes de chaque tir
     colorées par réglage, liste des tirs avec température et richesse).
   - Tirs réels et simulés ne se mélangent pas ; **Comparer ces tirs** ouvre la séance dans la page Comparaison.
6. **Changer une seule chose**, mettre la fiche à jour, refaire 3 tirs.
7. **Comparaison** : cocher les tirs des deux réglages. Le tableau **Avant / après** compare chaque fiche à la
   première cochée.
   - Il donne la puissance maxi et le temps d'accélération entre deux vitesses (la meilleure mesure pour
     l'embrayage et le variateur).
   - Le verdict est *meilleur*, *moins bon*, *pas de différence démontrée* ou *pas assez de tirs*. Un écart n'est déclaré
     réel que s'il dépasse nettement la dispersion des tirs d'un même réglage (test de Welch à 5 %).
   - Le tableau prévient si deux réglages ont changé à la fois.
   - Il prévient aussi si les tirs viennent de jours différents sans correction de l'air : 10 °C d'écart font
     1,7 % de puissance, 25 hPa en font 2,5 %, autant qu'un réglage. Comparer de préférence des tirs du même jour,
     ou refaire un tir de référence au début de chaque séance.

**Sans sonde lambda, le banc ne mesure pas la richesse du mélange**, et même avec elle les conseils sont des pistes à
vérifier, pas des certitudes. En carburation, partir du plus riche, appauvrir par petits pas et lire la bougie après
chaque essai : un deux-temps trop pauvre peut serrer. Une fiche oubliée se corrige après coup depuis l'**Historique** (**Fiche réglage et notes...**).

**À me renvoyer** s'il y a un souci, ou pour ajuster les réglages sur de vraies mesures :
- les fichiers `.json` des tirs, dans `Documents\BancPuissance\tirs` (ils contiennent les impulsions brutes) ;
- le journal `%APPDATA%\BancPuissance\erreurs.log` ;
- une capture de la page **Diagnostic**, et une photo du montage bougie.

## Carte ardyno

Enfichée sur l'UNO, elle remplace l'étage bougie (2N2222, PC817) et le pont diviseur du rouleau.

| Bornier | Broche | Signal |
|---|---|---|
| Roller RPM (+, S, −) | **D2** | Capteur Hall NPN, rappel de 1 kΩ au 5 V sur la carte : front descendant au passage de l'aimant |
| Cap Engine RPM (S, −) ou Hall Engine RPM (S, +, −) | **D3** | Sortie d'un 555 : 0 V au repos, créneau d'environ 2 ms à chaque étincelle, daté au front montant |

Les entrées sont **inversées par rapport au câblage classique** : il faut le **firmware 2.4**. À la connexion, il lit
D3, que la carte tient à 0 V, choisit les entrées et annonce la carte (`#HW,R4M,ARDYNO,AUTO,1`). Le plan, le schéma,
le diagnostic et le dépannage suivent. Page **Câblage**, onglet *Carte*, on peut imposer le choix.

- Un aimant arrêté devant le capteur d'un câblage classique ressemble à une ardyno : le firmware se corrige dès que
  D3 reste haute plus de 50 ms.
- Un capteur Hall moteur arrêté sur son aimant peut masquer l'ardyno : dans ce cas, imposer *Carte ardyno*.
- Brochage relevé sur le [schéma publié de la carte](https://ardyno.weebly.com/uploads/1/1/6/1/116179897/ardyno3-schematic-schem_orig.jpg).
  Une autre révision peut différer : contrôler avec la vérification guidée.

## Capteurs moteur (facultatifs, firmware 2.3 et suivants)

À déclarer page **Câblage**, onglet *Moteur* : le schéma montre alors leurs broches, et le logiciel active la
mesure tout seul. Ils s'affichent sur le **Tableau de bord** (lignes *Moteur* et *Richesse*) et le grand affichage,
et chaque tir garde leurs mesures. Il faut le firmware 2.3 : **retéléverser le firmware** (page Câblage) si l'UNO a
encore une version antérieure.

| Capteur | Broches de l'UNO | Remarques |
|---|---|---|
| Module MAX6675 et thermocouple K | VCC au 5 V, GND au GND, **CS sur D8**, **SCK sur D9**, **SO sur D10** | Thermocouple à rondelle sous la bougie (température de culasse). Câble éloigné du fil de bougie. Module absent ou thermocouple débranché : le logiciel le dit |
| Sonde lambda large bande | **Sortie analogique du contrôleur sur A0**, **masse signal du contrôleur au GND** | La sonde se branche sur son contrôleur, jamais sur l'UNO. Sortie réglée en 0-5 V. Sonde à 50 cm au plus de la sortie du cylindre |

Droites tension -> AFR proposées (réglages d'usine, **à vérifier dans la notice de votre contrôleur**) :
14Point7 Spartan 2 (0-5 V = 10-20 AFR), AEM X-Series (0,5-4,5 V = 8,5-18 AFR), Innovate LC-2 (0-5 V = 7,35-22,39 AFR),
ou *Autre*, avec deux points à saisir. Les mesures brutes de A0 sont gardées dans chaque tir : corriger la droite
puis recalculer le tir corrige ses richesses. Une tension hors de la droite (sonde en chauffe, fil débranché) est
écartée.

## Corrections à apporter au montage du PDF (câblage classique, sans ardyno)

| Point | Dans le PDF | À faire | Pourquoi |
|---|---|---|---|
| Entrée bougie | Schéma : pin 3. Texte : D2 | **D2** | Sur D3, l'anti-rebond de 8 ms plafonne le régime mesuré à 7 500 tr/min |
| PC817 | Broche 3 au collecteur, 4 à l'émetteur | **4 = collecteur, 3 = émetteur** | Brochage réel du composant : à l'envers, le signal est faible ou absent |
| R4 | 330 Ω | **2,2 kΩ** | Avec un PC817 de gain minimal, 330 Ω ne laissent pas la sortie descendre franchement à l'état bas |
| R1 | Schéma : 100 kΩ. Texte : 10 kΩ | Commencer par 10 kΩ | 100 kΩ si le diagnostic montre beaucoup de fronts rejetés sur D2 ; à régler à l'essai |
| Isolation | PC817 présenté comme isolant | Alimentation séparée si l'UNO redémarre ou capte des parasites | Sur le schéma, les deux côtés partagent le +5 V et la masse : il n'y a pas d'isolation |
| Capteur NJK-5002C | +12 V | Alimentation 12 V séparée, masse commune | L'USB de l'UNO ne fournit que 5 V |
| Aimants | 1 | 4 de préférence, à déclarer dans les réglages | Quatre fois plus de points de mesure ; sur 60 tirs simulés à défauts, erreur maximale de 0,4 % contre 5,4 % |

Passer du Yún à l'UNO change aussi deux choses, déjà prises en charge : l'UNO redémarre à chaque ouverture du port
(le logiciel attend son signal de départ), et D2/D3 correspondent bien à INT0/INT1 comme l'indique le PDF.
La liaison à 115 200 bauds laisse de la marge : environ 960 lignes par seconde, pour 375 au maximum (15 000 tr/min).

## Ce que fait le logiciel

- **Tableau de bord** : cadrans en direct, historique des 30 dernières secondes, tir manuel ou automatique, bips,
  grand affichage. À l'arrêt, le régime revient à zéro tout seul malgré les parasites ; **Réinitialiser** (F9) remet tout à zéro.
- **Analyse** : les 2 graphiques et les 4 graphiques du PDF, zone de tir déplaçable à la souris, lissage réglable,
  anomalies datées, note de qualité de la mesure. Menu déroulant pour ouvrir un tir enregistré, favoris (★) en tête.
- **Comparaison** : superpose plusieurs tirs, en puissance et couple ou sur les 4 graphiques en fonction du temps, avec
  points bruts, lissage commun et découpe de tous les tirs cochés. Chiffre les gains, trace la courbe moyenne et mesure la répétabilité.
  Regroupe les tirs par fiche réglage et dit si un changement a vraiment payé. Prévient si les tirs n'ont pas le même
  rouleau.
- **Journal de réglage** : les réglages d'une séance dans l'ordre, le meilleur, et l'essai suivant à faire.
- **Conseils de réglage** : embrayage, variateur, ratés et forme de la courbe, à partir du régime et de la vitesse.
  Repris dans le rapport PDF et dans le classeur Excel.
- **Étalonnage** : mesure l'inertie réelle du rouleau par masse tombante, frottements déduits, sur plusieurs lâchers.
- **Historique** : tous les tirs avec leurs impulsions brutes, donc recalculables après une correction du rouleau.
- **Diagnostic** : compteurs du firmware, bilan de santé, autotest avec verdict, périodes brutes, terminal série.
- **Capteur d'air** facultatif (BME280 ou BMP280 sur A4/A5) : température et pression enregistrées avec chaque tir
  et utilisées par la correction DIN. Sans capteur, rien ne change.
- **Capteurs moteur** facultatifs : température de culasse et richesse (voir plus haut).
- **Sauvegarde** (Réglages) : réglages, plan de montage et tous les tirs dans un seul zip, pour changer de PC ou se
  protéger d'une panne. La restauration rend les réglages et ajoute les tirs absents, sans jamais écraser un tir.
- **Câblage** : plan de montage modifiable, schéma qui s'y adapte, contrôle du montage et des masses,
  téléversement du firmware.
- **Dépannage** : surveillance du montage en direct, mise en service, vérification guidée avec mesures, recherche
  de panne par questions, paquet d'aide à envoyer.
- **Exports** : Excel avec graphiques, rapport PDF, CSV, images. Relecture des CSV et Excel, y compris un CSV
  réenregistré par un Excel français.

Chaque tir produit sur le Bureau `tir_dyno_AAAA-MM-JJ_HHMM.csv`, avec les colonnes du PDF, et un classeur `.xlsx` du même nom.
Le classeur est là parce qu'un Excel français ouvre ce CSV à virgules sur une seule colonne (vérifié dans Excel) ;
il se désactive dans les réglages. Les tirs complets sont dans `Documents\BancPuissance\tirs`.

Les formules sont celles du PDF : C = J·α, P = C·ω, P(ch) = P / 735,499, C moteur = P / ω moteur, sur une grille de 400 points.
La plage de 600 à 15 000 tr/min et la détection des ratés à −300 tr/min sont reprises aussi.
Les corrections DIN 70020 et de pertes en roue libre sont des options, désactivées par défaut.

En cas d'erreur inattendue, le logiciel continue de fonctionner et écrit les détails dans
`%APPDATA%\BancPuissance\erreurs.log`. Si le logiciel se ferme brutalement, `plantage.log`, dans le même dossier, dit où. Un tir en cours est conservé même si la fenêtre est fermée ou le câble débranché.

## Les pics de 36 ch et 100 N·m de la page 8

Une impulsion rouleau perdue allonge une période : la vitesse semble s'effondrer puis remonter d'un coup, et la dérivée
produit un pic énorme. Un rouleau de cette inertie ne peut physiquement pas faire cela : le logiciel reconstitue
donc les impulsions manquées et retire les parasites, en le signalant dans les anomalies.

Quand plusieurs impulsions de suite manquent, les voisines ne suffisent plus : le logiciel se sert alors du régime.
Embrayage collé, le rapport entre régime et vitesse du rouleau est constant (ou change doucement avec un variateur).
Si la vitesse saute, que le régime reste régulier et que le même rapport revient ensuite, la vitesse est recalculée
d'après le régime. La zone corrigée apparaît en **violet** dans Analyse, Comparaison et le rapport PDF, avec ses instants
dans les anomalies, et la note de qualité baisse. Les points bruts montrent toujours la mesure d'origine.
Ne sont pas corrigés : un patinage, un freinage, un défaut du signal bougie, une coupure de plus de 5 s ou qui dure
jusqu'à la fin du tir. Option dans Réglages > Corrections.

La vraie solution reste de trouver la cause au banc. Le diagnostic indique si la perte vient du capteur (trous dans les
périodes), du tampon ou de la liaison USB (compteurs), ou d'un redémarrage de l'UNO.

Ce diagnostic est confirmé par l'ancien programme du banc : exécuté sur les mêmes impulsions simulées, `Progr_V11.py`
surestime la puissance maximale de 838 % en moyenne dès que 4 % des impulsions rouleau sont perdues, alors que le
logiciel reste à 0,1 %.

## Historique

Le dossier `historique/` contient les deux programmes utilisés avant le logiciel, `Progr_V11.py` et
`Comparer_tirs_V10.py`, gardés pour mémoire. Leur fichier `LISEZMOI.md` détaille ce qu'ils ont apporté (le rouleau de
125 mm, le format de leurs CSV, que le logiciel relit) et ce que leur analyse a montré. En particulier, **l'inertie de
4,0 kg·m² de V11 est à vérifier** : pour un rouleau d'acier plein de 125 mm, elle demanderait plus de 20 m de long.

## Vérifications de la version 3.1.1

Fermeture brutale signalée à la connexion de l'Arduino sous Windows 10, **non reproduite**. Points fragiles corrigés :
le port n'est plus fermé pendant une lecture ou un envoi, son ouverture ne fige plus la fenêtre, et chaque étape est
notée dans `plantage.log`. 379 tests Python réussis, connexions rejouées avec une fausse carte R4, bouton USB en Entrée simulé. Aucun essai sur une
vraie carte ni sous Windows 10.

## Vérifications de la version 3.1

376 tests Python, quatre parcours d'interface et l'autotest du programme Windows réussis. La correction de la vitesse par
le régime est essayée sur des tirs simulés (rapport fixe et variateur, 1, 2 et 4 aimants) avec coupures, impulsions
perdues et parasites ; patinage, freinage et défaut de bougie simulés ne sont pas corrigés. Environ 1 500 actions au
hasard dans l'interface, capteurs simulés en défaut, sans erreur. Aucun essai sur la vraie carte ou sur le vrai banc.

## Vérifications de la version 3.0

Compilation Arduino CLI sur UNO R4 Minima et UNO R3. Les 300 tests Python, le parcours
de simulation, le parcours ciblé `tests/ui_tirs_v3.py` et l’autotest du programme Windows
ont réussi. La vitesse est vérifiée sur des fréquences connues avec un, deux et quatre aimants,
y compris aux bords du signal. Aucun essai physique sur la R4 ou sur le banc.

Ajout de la carte ardyno (firmware 2.4) : compilé avec PlatformIO pour R4 Minima et R3, 45 contrôles réussis dans
l'émulateur simavr de la R3, ardyno simulée comprise, 340 tests Python et le parcours `tests/ui_ardyno.py`. La R4 est
seulement compilée ; la vraie carte reste à essayer.

## Vérifications historiques de la version 2.8

| Vérifié | Comment |
|---|---|
| Firmware | Version 2.3, compilée sans avertissement avec l'outil officiel `arduino-cli` (RAM 67 %, Flash 19 %), puis exécutée dans l'émulateur ATmega328P simavr : 33 contrôles sur de vrais fronts D2/D3, un faux module MAX6675 (lecture de 85,25 °C, absence, débranchement) et la sonde lambda (activation, 20 mesures par seconde, arrêt). Sa sortie réelle passe aussi dans le décodeur du logiciel, sans ligne perdue |
| Calculs | 291 tests automatiques, dont près de 300 cas de données hostiles. Erreur sur la puissance maximale : 0,1 % sans défaut, 5,4 % au pire sur 60 tirs avec défauts |
| Conseils de réglage | Sur le simulateur, qui sait reproduire un variateur et un embrayage réglables : rapport fixe ou variateur reconnu, embrayage trop tôt ou trop tard, variateur trop bas, bien calé ou trop haut, ratés. Aucun seuil n'a encore été confronté à une vraie mobylette |
| Interface | Parcours complet automatisé et contrôle visuel, de 980 x 500 à 1920 x 1080 |
| Dépannage | Tensions calculées vérifiées à la main sur le montage du PDF (4,1 V et 0,26 V sur D3). Chaque panne simulée est reconnue par la bonne étape, sur 8 tirages aléatoires, sans fausse alerte sur un montage sain. Surveillance en direct jouée sur des séances complètes (repos, rouleau à la main, ralenti, tir, coups de gaz) : aucune alerte sur un montage sain, chaque panne simulée reconnue, un moteur stable à 3000 tr/min n'est pas pris pour le secteur. Reconnexion USB vérifiée sur un port de test |
| Étalonnage | Sur simulateur, inertie retrouvée à mieux que 3 %, frottements compris, y compris quand le rouleau tourne encore au moment de démarrer le lâcher ; 0,2 % lors du parcours de l'interface |
| Capteur d'air | Conversion vérifiée sur l'exemple chiffré de la fiche technique Bosch (25,08 °C, 1006,53 hPa) |
| Capteurs moteur | Décodage du mot du MAX6675 selon sa fiche technique ; droites des contrôleurs lambda ; tirs, conseils de carburation, feu vert et paquet d'aide joués sur le simulateur, qui a un moteur à richesse et température variables |
| Fichiers | Classeur ouvert et graphiques contrôlés dans le vrai Excel |
| Exécutable | Autotest intégré (`BancPuissance.exe --autotest <dossier>`) et lancement réel |

**Pas encore vérifié : rien n'a tourné sur un vrai UNO ni sur le vrai banc.**

- Le signal réel, les parasites d'allumage et les seuils de réparation restent à confronter à la réalité : ces seuils ont
  été réglés sur des défauts simulés.
- Le capteur d'air n'a été testé ni sur un vrai module ni dans l'émulateur, qui ne simule pas de capteur I2C :
  seuls l'absence de capteur (sans blocage du firmware) et la conversion des mesures sont vérifiées.
- Le thermocouple et la sonde lambda n'ont été testés que dans l'émulateur et sur le simulateur. Les droites
  tension -> AFR viennent des réglages d'usine publiés : à vérifier dans la notice de votre contrôleur. Les repères de
  richesse (12,5 à 13,3 AFR visés, 13,8 pauvre, 11,5 riche) et de température (80 °C, 230 °C, ± 10 °C) sont des
  valeurs courantes pour un deux-temps, à ajuster sur votre moteur.
- Les seuils appris par **Apprendre le bruit normal** ne valent que si le montage est sain au moment de l'apprentissage.
- Le téléversement a été testé contre un chargeur simulé octet par octet, pas contre une vraie carte. Le chargeur de
  l'UNO étant protégé, un échec ne l'abîme pas : l'IDE Arduino reste une solution de repli.
- La puissance absolue dépend de l'inertie réelle du rouleau. Les comparaisons entre deux réglages restent valables
  avant l'étalonnage, puisque l'erreur est la même pour les deux tirs.
- Les seuils de la vérification guidée et de la surveillance en direct (5 % de périodes anormales, coïncidence avec
  les étincelles, régularité du secteur à 0,4 %, ralenti à ± 60 %) n'ont été réglés que sur des pannes simulées. Sur
  le vrai banc, une alerte injustifiée se masque avec **Ignorer** ; le **paquet d'aide** permet de régler ces seuils
  sur de vraies mesures.
- Les seuils des conseils de réglage (palier à ± 3 %, variateur bien calé à ± 7 % du régime de puissance maxi) sont
  des points de départ à ajuster sur les premiers tirs réels. De même pour les 90 secondes de repos entre deux tirs
  et le seuil de 2 % du moteur qui chauffe.

## Pour modifier le logiciel

```bash
cd logiciel
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt pytest pyinstaller
.venv\Scripts\python main.py
.venv\Scripts\python -m pytest tests
.venv\Scripts\python tests\ui_walkthrough.py captures
.venv\Scripts\python construire_exe.py
```

Après toute modification du croquis, recompiler `firmware/BancPuissance_UNO.hex` : un test échoue si ce fichier est plus
ancien que le croquis ou si les versions divergent. Le test du firmware dans l'émulateur est décrit dans
`firmware/test_simavr/platformio.ini`.
