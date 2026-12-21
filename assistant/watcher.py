#!/usr/bin/env python3
"""
SmartOps - veilleur d'alertes Prometheus (lecture seule).

Surveille les alertes SmartOps en etat "firing" via le proxy Prometheus de l'API
Kubernetes, collecte des preuves du service concerne dans un nouveau dossier
docs/preuves/auto-<service>-<horodatage>, puis lance le diagnostic (diagnostic.py).

Garanties :
  - aucune commande ne modifie le cluster : seules des commandes kubectl en lecture
    (get, describe, logs, rollout history) sont autorisees, via une liste blanche ;
  - un seul diagnostic par incident : un incident = un service, verrouille tant
    qu'une alerte SmartOps le concernant est en firing (etat persiste sur disque) ;
  - les dossiers auto-* sont separes des scenarios et n'ajoutent rien a evaluation.csv.

Usage (depuis la racine du depot) :
  python assistant\\watcher.py
  python assistant\\watcher.py --dry-run --une-fois
  python assistant\\watcher.py --intervalle 30 --modele qwen2.5:3b
  python assistant\\watcher.py --sans-modele
"""
import argparse
import json
import os
import re
import subprocess
import sys
import threading
import time
from collections import deque
from datetime import datetime, timedelta, timezone

import diagnostic

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PREUVES_DEFAUT = os.path.join(BASE, "docs", "preuves")
ETAT_DEFAUT = os.path.join(BASE, "assistant", ".watcher-state.json")
ALERTES_URL = ("/api/v1/namespaces/monitoring/services/"
               "monitoring-kube-prometheus-prometheus:9090/proxy/api/v1/alerts")
ALERTES_SMARTOPS = ("PodNonPret", "DeploymentIndisponible", "ServiceArrete", "RedemarragesRepetes",
                    "MemoireProcheLimite", "CurrencyServiceMemoireElevee")
ALERTES_IGNOREES = ("Watchdog", "InfoInhibitor")

_JOURNAL = deque(maxlen=300)
_JOURNAL_VERROU = threading.Lock()


def journal(message):
    ligne = f"[{datetime.now().strftime('%H:%M:%S')}] {message}"
    with _JOURNAL_VERROU:
        _JOURNAL.append(ligne)
    print(ligne, flush=True)


def derniers_journaux(nombre=30):
    """Dernieres lignes du journal (utilisees par l'interface Streamlit)."""
    with _JOURNAL_VERROU:
        return list(_JOURNAL)[-nombre:]


def kubectl_lecture(args, timeout=60):
    """Execute uniquement une commande kubectl en lecture seule (liste blanche)."""
    if not args:
        raise ValueError("Commande kubectl vide")
    verbe = args[0]
    autorise = verbe in ("get", "describe", "logs") or (
        verbe == "rollout" and len(args) > 1 and args[1] == "history")
    if not autorise:
        raise ValueError(f"Commande kubectl refusee (lecture seule uniquement) : {verbe}")
    try:
        return subprocess.run(["kubectl", *args], capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=timeout)
    except FileNotFoundError:
        raise RuntimeError("kubectl est introuvable dans le PATH.")
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"kubectl {' '.join(args[:2])} a depasse {timeout} s.")


def sortie(proc):
    texte = proc.stdout or ""
    if proc.stderr:
        if texte and not texte.endswith("\n"):
            texte += "\n"
        texte += proc.stderr
    return texte


def ecrire(chemin, texte):
    with open(chemin, "w", encoding="utf-8") as f:
        f.write(texte or "")


def parser_date(texte):
    if not texte:
        return None
    try:
        d = datetime.fromisoformat(str(texte).replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def lire_alertes():
    proc = kubectl_lecture(["get", "--raw", ALERTES_URL], timeout=20)
    if proc.returncode != 0:
        raise RuntimeError((proc.stderr or proc.stdout).strip() or "kubectl get --raw a echoue")
    data = json.loads(proc.stdout or "{}")
    return (data.get("data") or {}).get("alerts") or []


def service_de_alerte(alerte, cache_pods):
    labels = alerte.get("labels") or {}
    if labels.get("deployment"):
        return str(labels["deployment"])
    pod = labels.get("pod")
    if not pod:
        return ""
    if pod in cache_pods:
        return cache_pods[pod]
    service = ""
    proc = kubectl_lecture(["get", "pod", pod, "-n", labels.get("namespace", "default"), "-o", "json"],
                           timeout=15)
    if proc.returncode == 0:
        try:
            labels_pod = (json.loads(proc.stdout or "{}").get("metadata") or {}).get("labels") or {}
            service = labels_pod.get("app") or labels_pod.get("k8s-app") or ""
        except ValueError:
            pass
    if not service:
        morceaux = str(pod).split("-")
        if len(morceaux) >= 3:
            service = "-".join(morceaux[:-2])
    cache_pods[pod] = service
    return service


def alertes_firing(courantes, cache_pods):
    """Retourne {service: [alertes firing SmartOps]}."""
    resultat = {}
    for alerte in courantes:
        labels = alerte.get("labels") or {}
        nom = labels.get("alertname", "")
        if nom not in ALERTES_SMARTOPS:
            continue
        if str(alerte.get("state", "")).lower() != "firing":
            continue
        service = service_de_alerte(alerte, cache_pods)
        if not service:
            journal(f"alerte {nom} ignoree : service introuvable (labels : {labels})")
            continue
        resultat.setdefault(service, []).append(alerte)
    return resultat


def charger_etat(chemin):
    try:
        with open(chemin, encoding="utf-8") as f:
            etat = json.load(f)
        if isinstance(etat, dict) and isinstance(etat.get("incidents_actifs"), dict):
            return etat
    except (OSError, ValueError):
        pass
    return {"incidents_actifs": {}}


def sauvegarder_etat(chemin, etat):
    dossier = os.path.dirname(os.path.abspath(chemin))
    os.makedirs(dossier, exist_ok=True)
    tmp = chemin + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(etat, f, ensure_ascii=False, indent=2)
    os.replace(tmp, chemin)


def creer_dossier(dossier_preuves, service, moment):
    base = f"auto-{re.sub(r'[^a-zA-Z0-9_.-]', '-', service)}-{moment}"
    chemin = os.path.join(dossier_preuves, base)
    suffixe = 2
    while os.path.exists(chemin):
        chemin = os.path.join(dossier_preuves, f"{base}-{suffixe}")
        suffixe += 1
    os.makedirs(chemin)
    return chemin


def formater_evenement(evenement):
    ts = (evenement.get("lastTimestamp") or evenement.get("eventTime")
          or (evenement.get("metadata") or {}).get("creationTimestamp"))
    d = parser_date(ts)
    if not d:
        return None
    obj = evenement.get("involvedObject") or {}
    message = re.sub(r"\s+", " ", str(evenement.get("message", ""))).strip()
    texte = "{0} {1} {2} {3}/{4} {5}".format(
        d.astimezone().strftime("%H:%M:%S"), evenement.get("type", ""), evenement.get("reason", ""),
        str(obj.get("kind", "")).lower(), obj.get("name", ""), message)
    return d, texte


def collecter_preuves(dossier, service, alertes_service, toutes_alertes, debut_incident):
    """Collecte en lecture seule les memes familles de preuves que chaos/panne.ps1."""
    os.makedirs(dossier, exist_ok=True)

    p = kubectl_lecture(["get", "pods", "-o", "wide"], timeout=30)
    ecrire(os.path.join(dossier, "pods.txt"), sortie(p))

    # Les alertes ont un "for" (1 a 2 min) : leur activeAt est posterieur au debut
    # reel de l'incident. On garde 5 min de marge pour capter les evenements declencheurs.
    seuil = debut_incident - timedelta(minutes=5)
    lignes = ["HEURE TYPE REASON OBJET MESSAGE"]
    pe = kubectl_lecture(["get", "events", "-o", "json"], timeout=30)
    if pe.returncode == 0:
        try:
            items = json.loads(pe.stdout or "{}").get("items") or []
        except ValueError:
            items = []
        evenements = [r for r in (formater_evenement(e) for e in items) if r and r[0] >= seuil]
        evenements.sort(key=lambda r: r[0])
        lignes += [r[1] for r in evenements]
    else:
        lignes.append(f"# erreur kubectl get events : {(pe.stderr or '').strip()}")
    ecrire(os.path.join(dossier, "events.txt"), "\n".join(lignes) + "\n")

    pt = kubectl_lecture(["get", "events", "--sort-by=.lastTimestamp"], timeout=30)
    ecrire(os.path.join(dossier, "events-complets.txt"), sortie(pt))

    pd = kubectl_lecture(["get", "deployment", service, "-o", "yaml"], timeout=30)
    ecrire(os.path.join(dossier, "deployment.yaml"), sortie(pd))

    pr = kubectl_lecture(["rollout", "history", f"deployment/{service}"], timeout=30)
    ecrire(os.path.join(dossier, "rollout-history.txt"), sortie(pr))

    pl = kubectl_lecture(["logs", "deployment/frontend", "--tail=60"], timeout=30)
    ecrire(os.path.join(dossier, "logs-frontend.txt"), sortie(pl))

    suspects = []
    pp = kubectl_lecture(["get", "pods", "-l", f"app={service}", "-o", "json"], timeout=30)
    if pp.returncode == 0:
        try:
            pods = json.loads(pp.stdout or "{}").get("items") or []
        except ValueError:
            pods = []
        for pod in pods:
            statut = pod.get("status") or {}
            statuts = statut.get("containerStatuses") or []
            pret = all(c.get("ready") for c in statuts) if statuts else False
            if (not pret) or statut.get("phase") != "Running":
                suspects.append(pod)
        if not suspects:
            suspects = pods
    for pod in suspects:
        nom = (pod.get("metadata") or {}).get("name")
        if not nom:
            continue
        ecrire(os.path.join(dossier, f"describe-{nom}.txt"),
               sortie(kubectl_lecture(["describe", "pod", nom], timeout=30)))
        ecrire(os.path.join(dossier, f"logs-{nom}.txt"),
               sortie(kubectl_lecture(["logs", nom, "--tail=80"], timeout=30)))
        ecrire(os.path.join(dossier, f"logs-precedents-{nom}.txt"),
               sortie(kubectl_lecture(["logs", nom, "--previous", "--tail=80"], timeout=30)))

    a_garder = [a for a in toutes_alertes
                if (a.get("labels") or {}).get("alertname") not in ALERTES_IGNOREES]
    with open(os.path.join(dossier, "alertes.json"), "w", encoding="utf-8") as f:
        json.dump(a_garder, f, ensure_ascii=False, indent=2)

    noms = ", ".join(sorted({(a.get("labels") or {}).get("alertname", "?") for a in alertes_service}))
    resume = [
        "# Incident detecte automatiquement", "",
        "| Mesure | Valeur |",
        "| --- | --- |",
        f"| Service cible | {service} |",
        f"| Alertes en firing | {noms} |",
        f"| Debut de l'incident (activeAt) | {debut_incident.astimezone().strftime('%Y-%m-%d %H:%M:%S')} |",
        f"| Collecte | {datetime.now().strftime('%Y-%m-%d %H:%M:%S')} |",
        "| Mode | lecture seule (assistant/watcher.py) |",
        "",
        "Preuves : pods.txt, events.txt (5 min avant le debut de l'incident), events-complets.txt, "
        "describe-*.txt, logs-*.txt, alertes.json",
    ]
    ecrire(os.path.join(dossier, "resume.md"), "\n".join(resume) + "\n")


def lancer_diagnostic(dossier, modele, sans_modele, repli):
    if sans_modele:
        res = diagnostic.diagnostiquer(dossier, modele=modele, avec_modele=False,
                                       enregistrer=True, evaluation=False)
        return res, "regles seules"
    try:
        res = diagnostic.diagnostiquer(dossier, modele=modele, avec_modele=True,
                                       enregistrer=True, evaluation=False)
        return res, modele
    except (SystemExit, ValueError) as e:
        if not repli:
            raise
        message = e.code if isinstance(e, SystemExit) else str(e)
        journal(f"modele indisponible ({message}) : repli sur les regles seules")
        res = diagnostic.diagnostiquer(dossier, modele=modele, avec_modele=False,
                                       enregistrer=True, evaluation=False)
        return res, "regles seules (repli)"


def traiter_cycle(args, cache_pods):
    alertes = lire_alertes()
    courant = alertes_firing(alertes, cache_pods)

    if args.dry_run:
        if not courant:
            journal("aucune alerte SmartOps en firing")
        for service in sorted(courant):
            noms = sorted({(a.get("labels") or {}).get("alertname", "?") for a in courant[service]})
            journal(f"[dry-run] incident detecte : {service} ({', '.join(noms)}) - rien n'est collecte ni ecrit")
        return

    etat = charger_etat(args.etat)
    actifs = etat["incidents_actifs"]
    for service in list(actifs):
        if service not in courant:
            journal(f"fin d'incident pour {service} (plus aucune alerte SmartOps en firing)")
            del actifs[service]
            sauvegarder_etat(args.etat, etat)

    for service in sorted(courant):
        if service in actifs:
            continue
        liste = courant[service]
        noms = sorted({(a.get("labels") or {}).get("alertname", "?") for a in liste})
        dates = [parser_date(a.get("activeAt")) for a in liste]
        dates = [d for d in dates if d]
        debut = min(dates) if dates else datetime.now(timezone.utc)

        record = {"alertes": noms, "debut": debut.isoformat(), "statut": "en_cours", "dossier": ""}
        actifs[service] = record
        sauvegarder_etat(args.etat, etat)   # marque avant collecte : pas de doublon au redemarrage

        moment = datetime.now().strftime("%Y%m%d-%H%M%S")
        dossier = creer_dossier(args.dossier_preuves, service, moment)
        record["dossier"] = os.path.relpath(dossier, BASE)
        journal(f"incident {service} ({', '.join(noms)}) : collecte dans {record['dossier']}")
        try:
            collecter_preuves(dossier, service, liste, alertes, debut)
        except Exception as e:
            record.update(statut="erreur", erreur=f"collecte : {e}")
            sauvegarder_etat(args.etat, etat)
            journal(f"ERREUR collecte pour {service} : {e}")
            continue

        try:
            _, mode = lancer_diagnostic(dossier, args.modele, args.sans_modele, not args.sans_repli)
            record.update(statut="traite", mode=mode)
            journal(f"diagnostic termine pour {service} ({mode}) : "
                    f"{os.path.join(record['dossier'], 'diagnostic.md')}")
        except Exception as e:
            record.update(statut="erreur", erreur=f"diagnostic : {e}")
            journal(f"ERREUR diagnostic pour {service} : {e}")
        sauvegarder_etat(args.etat, etat)


class Surveillance:
    """Boucle de surveillance lancable dans un thread (interface Streamlit ou tests).

    Le CLI (main) et cette classe appellent tous deux traiter_cycle() ; un seul
    processus de surveillance doit tourner a la fois sur un poste donne.
    """

    def __init__(self, intervalle=15, modele=diagnostic.MODELE_DEFAUT, sans_modele=False,
                 sans_repli=False, dossier_preuves=PREUVES_DEFAUT, etat=ETAT_DEFAUT,
                 dry_run=False):
        self.config = {"intervalle": intervalle, "modele": modele,
                       "sans_modele": sans_modele, "sans_repli": sans_repli,
                       "dossier_preuves": dossier_preuves, "etat": etat,
                       "dry_run": dry_run}
        self._stop = threading.Event()
        self._thread = None
        self._verrou = threading.Lock()
        self.derniere_erreur = ""
        self.dernier_cycle = None

    def demarrer(self):
        with self._verrou:
            if self._thread is not None and self._thread.is_alive():
                self._stop.clear()  # annule un arret demande (surveillance pilotee par l'app)
                return False
            self._stop = threading.Event()
            self._thread = threading.Thread(target=self._boucle, name="smartops-watcher", daemon=True)
            self._thread.start()
            return True

    def arreter(self):
        self._stop.set()

    def en_cours(self):
        return bool(self._thread is not None and self._thread.is_alive())

    def actif(self):
        return self.en_cours() and not self._stop.is_set()

    def _boucle(self):
        cache_pods = {}
        journal("surveillance automatique demarree (lecture seule)")
        while not self._stop.is_set():
            c = dict(self.config)
            args = argparse.Namespace(**c)
            try:
                traiter_cycle(args, cache_pods)
                self.derniere_erreur = ""
            except Exception as e:
                self.derniere_erreur = str(e)
                journal(f"erreur pendant le cycle : {e}")
            self.dernier_cycle = datetime.now().strftime("%H:%M:%S")
            self._stop.wait(max(1, int(c["intervalle"])))
        journal("surveillance automatique arretee")


def main():
    try:
        sys.stdout.reconfigure(errors="replace")
    except AttributeError:
        pass
    ap = argparse.ArgumentParser(description="SmartOps - veilleur d'alertes Prometheus (lecture seule)")
    ap.add_argument("--intervalle", type=int, default=15, help="secondes entre deux interrogations (defaut : 15)")
    ap.add_argument("--modele", default=diagnostic.MODELE_DEFAUT)
    ap.add_argument("--sans-modele", action="store_true", help="diagnostic par regles seules")
    ap.add_argument("--sans-repli", action="store_true",
                    help="ne pas se replier sur les regles seules si Ollama est indisponible")
    ap.add_argument("--dossier-preuves", default=PREUVES_DEFAUT)
    ap.add_argument("--etat", default=ETAT_DEFAUT)
    ap.add_argument("--une-fois", action="store_true", help="un seul cycle puis sortie")
    ap.add_argument("--dry-run", action="store_true", help="affiche ce qui serait fait, sans rien ecrire")
    args = ap.parse_args()

    journal(f"surveillance des alertes SmartOps (lecture seule) - intervalle {args.intervalle} s")
    if args.dry_run:
        journal("mode dry-run : aucune collecte, aucune ecriture")
    cache_pods = {}
    try:
        while True:
            try:
                traiter_cycle(args, cache_pods)
            except Exception as e:
                journal(f"erreur pendant le cycle : {e}")
                if args.une_fois:
                    return 1
            if args.une_fois:
                return 0
            time.sleep(max(1, args.intervalle))
    except KeyboardInterrupt:
        journal("arret demande.")
        return 0


if __name__ == "__main__":
    sys.exit(main())
