"""Mise en service du banc : les étapes dans l'ordre, et celle qui vient ensuite."""
from __future__ import annotations

from dataclasses import dataclass

from . import FIRMWARE_VERSION
from .config import Config
from .installation import Installation, check_plan
from .plan_history import changes_since_check


@dataclass
class Milestone:
    key: str
    title: str
    detail: str  # ce qu'il reste à faire, ou ce qui est acquis
    done: bool
    target: str  # page où le faire
    action: str  # texte du bouton
    level: str = ""  # "error" quand une étape faite est à reprendre


def milestones(cfg: Config, has_real_run: bool) -> list[Milestone]:
    inst = Installation.from_dict(cfg.installation)
    errors = [f for f in check_plan(inst, cfg) if f.level == "error"]
    steps: list[Milestone] = []

    if not cfg.plan_reviewed:
        steps.append(Milestone("plan", "Décrire votre montage",
                               "Page Câblage : capteurs, résistances, alimentations et masses tels qu'ils sont "
                               "vraiment câblés. Tout l'assistant s'y réfère.", False, "wiring", "Décrire le montage"))
    elif errors:
        steps.append(Milestone("plan", "Corriger le plan de montage",
                               f"{len(errors)} erreur(s) sur le plan : « {errors[0].title} ».", False, "wiring",
                               "Voir le plan", "error"))
    else:
        steps.append(Milestone("plan", "Montage décrit", "Le plan ne montre aucune erreur.", True, "wiring",
                               "Voir le plan"))

    seen = cfg.firmware_seen
    if seen == FIRMWARE_VERSION:
        steps.append(Milestone("firmware", "Firmware à jour", f"L'UNO a répondu en version {seen}.", True,
                               "wiring", "Page Câblage"))
    elif seen:
        steps.append(Milestone("firmware", "Mettre à jour le firmware",
                               f"L'UNO contient la version {seen}, ce logiciel fournit la {FIRMWARE_VERSION} : "
                               "page Câblage pour une R3, Arduino IDE pour une R4.", False, "wiring", "Téléverser", "error"))
    else:
        steps.append(Milestone("firmware", "Téléverser le firmware et connecter l'UNO",
                               "Brancher l'UNO en USB, « Téléverser » (page Câblage ; Arduino IDE pour une R4), puis Connecter "
                               "depuis le Tableau de bord.", False, "wiring", "Téléverser le firmware"))

    check = cfg.last_check or {}
    changed = changes_since_check(cfg) if check.get("passed") and not check.get("simulated") else None
    if changed:
        more = f" et {len(changed) - 2} autre(s)" if len(changed) > 2 else ""
        steps.append(Milestone("check", "Revérifier le montage modifié",
                               f"Le plan a changé depuis la vérification du {check.get('date', '?')} : "
                               f"{' ; '.join(changed[:2])}{more}. Refaites la vérification guidée pour confirmer le "
                               "nouveau montage en vrai.", False, "troubleshoot", "Lancer la vérification"))
    elif check.get("passed") and not check.get("simulated"):
        steps.append(Milestone("check", "Montage vérifié", f"Vérification guidée réussie le {check.get('date', '?')}.",
                               True, "troubleshoot", "Revoir"))
    elif check and not check.get("simulated"):
        steps.append(Milestone("check", "Reprendre la vérification guidée",
                               f"Dernière vérification ({check.get('date', '?')}) : {check.get('summary', 'incomplète')}.",
                               False, "troubleshoot", "Reprendre", "error"))
    else:
        detail = ("Faite seulement sur le simulateur : à refaire avec le vrai banc. " if check else "")
        steps.append(Milestone("check", "Vérifier le montage avec l'assistant",
                               detail + "Page Dépannage, « Commencer la vérification » : sept étapes, environ cinq "
                               "minutes, chaque mesure comparée au plan.", False, "troubleshoot",
                               "Lancer la vérification"))

    steps.append(Milestone("roller", "Rouleau renseigné" if cfg.roller_confirmed else "Renseigner le rouleau",
                           "Dimensions confirmées." if cfg.roller_confirmed else
                           "Les dimensions du rouleau sont encore des valeurs d'exemple : la puissance affichée "
                           "n'est pas fiable tant qu'elles ne sont pas renseignées (page Réglages).",
                           cfg.roller_confirmed, "settings", "Renseigner le rouleau"))

    steps.append(Milestone("inertia", "Inertie mesurée" if cfg.inertia_measured else "Mesurer l'inertie du rouleau",
                           "Mesurée par masse tombante." if cfg.inertia_measured else
                           "Une erreur de 10 % sur l'inertie donne 10 % d'erreur sur la puissance : « Mesurer "
                           "l'inertie par masse tombante » (page Réglages), un quart d'heure.", cfg.inertia_measured,
                           "settings", "Mesurer l'inertie"))

    steps.append(Milestone("first_run", "Premier tir fait" if has_real_run else "Faire un premier tir",
                           "Un tir réel est dans l'historique." if has_real_run else
                           "Tableau de bord : « Armer le départ automatique », puis gaz en grand jusqu'à ce que la "
                           "vitesse ne monte plus.", has_real_run, "dashboard", "Tableau de bord"))
    return steps


def next_milestone(steps: list[Milestone]) -> Milestone | None:
    return next((s for s in steps if not s.done), None)


def check_record(results: dict, simulated: bool, date: str, step_keys: list[str], titles: dict[str, str],
                 plan: dict | None = None) -> dict:
    """Ce que l'on garde du bilan d'une vérification guidée : results associe une étape à son StepResult.

    plan est l'instantané du plan vérifié (banc.plan_history.snapshot) : s'il change ensuite, la mise en
    service redemande une vérification."""
    failed = [k for k in step_keys if k in results and results[k].level == "error"]
    missing = [k for k in step_keys if k not in results]
    if failed:
        summary = "à corriger : " + ", ".join(titles[k] for k in failed)
    elif missing:
        summary = "non faites : " + ", ".join(titles[k] for k in missing)
    else:
        summary = "montage validé"
    return {"date": date, "simulated": simulated, "passed": not failed and not missing, "summary": summary,
            "steps": {k: results[k].level for k in step_keys if k in results},
            "issues": {k: [i.title for i in results[k].issues] for k in step_keys if k in results},
            "plan": dict(plan or {})}
