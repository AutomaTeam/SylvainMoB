@echo off
rem DEMO : ouvre le logiciel sur un faux historique (19 tirs simules, 2 seances de reglage).
rem Tout se passe dans un dossier a part : aucun vrai tir ni reglage n'est touche.
rem Pour repartir de la demo d'origine : ajouter --refaire apres --demo.
cd /d "%~dp0"
start "" "BancPuissance\BancPuissance.exe" --demo
