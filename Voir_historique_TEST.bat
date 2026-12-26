@echo off
rem Ouvre le logiciel sur un FAUX historique de test (19 tirs simules, 2 seances).
rem Le vrai historique et les vrais reglages ne sont pas touches.
rem Pour repartir de zero : ajouter --refaire a la fin de la ligne ci-dessous.
cd /d "%~dp0logiciel"
".venv\Scripts\python.exe" tests\faux_historique.py %*
