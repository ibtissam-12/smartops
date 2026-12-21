#!/usr/bin/env python3
"""
SmartOps - assistant de diagnostic (J6).

Lit un dossier de preuves collecte par chaos\\panne.ps1, masque les donnees sensibles,
interroge un modele LOCAL (Ollama) et produit un rapport de diagnostic.

Garanties :
  - aucune commande n'est jamais executee : les corrections sont seulement PROPOSEES ;
  - chaque preuve citee est verifiee (l'identifiant doit exister) et le rapport affiche
    le texte REEL de la preuve, pas la citation du modele ;
  - une detection par regles fixes sert de reference pour comparer avec le modele.

Usage (depuis la racine du depot) :
  python assistant\\diagnostic.py docs\\preuves\\scenario1-image-inexistante-20261220-200846
  python assistant\\diagnostic.py                  (prend le dossier de preuves le plus recent)
  python assistant\\diagnostic.py <dossier> --dry-run         (affiche le prompt, sans modele)
  python assistant\\diagnostic.py <dossier> --sans-modele     (regles seulement)
  python assistant\\diagnostic.py <dossier> --modele llama3.2:3b
"""
import argparse
import csv
import glob
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434")
MODELE_DEFAUT = os.environ.get("OLLAMA_MODEL", "qwen2.5:3b")
RACINE_PREUVES = os.path.join("docs", "preuves")
MAX_PREUVES = 70      # nombre maximal de lignes de preuve envoyees au modele
MAX_CAR = 420         # longueur maximale d'une ligne de preuve

# --- Detection par regles (reference, sans modele) -----------------------------------
SIGNATURES = [
    ("image", "Image introuvable ou inaccessible",
     re.compile(r"ErrImagePull|ImagePullBackOff|Failed to pull image|ErrImageNeverPull", re.I),
     r"image|registre|pull|t[ée]l[ée]charg"),
    ("memoire", "Memoire insuffisante (conteneur tue par manque de memoire)",
     re.compile(r"OOMKilled|Exit Code:\s*137|exitCode\W+137", re.I),
     r"m[ée]moire|memory|oom|137"),
    ("arret", "Service sans replica disponible (mis a l'arret)",
     re.compile(r"replicas:\s*0\b|ServiceArrete", re.I),
     r"r[ée]plica|arr[êe]t|scale|mis [àa] z[ée]ro|indisponible|0 "),
    ("config", "Plantage au demarrage (configuration ou variable absente)",
     re.compile(r"panic:|Exit Code:\s*[12]\b|environment variable", re.I),
     r"configuration|variable|environnement|plant|crash|panic|d[ée]marrage"),
]
SCENARIO_ATTENDU = {"1": "image", "2": "memoire", "3": "arret", "4": "config"}

# --- Masquage des donnees sensibles ----------------------------------------------------
MASQUES = [
    # l'ordre compte : les formes "Bearer/Basic" d'abord, puis les valeurs de cles sensibles
    (re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=\-]{6,}"), r"\1 ***MASQUE***"),
    (re.compile(r"\b(?:ghp|gho|ghs|github_pat)_[A-Za-z0-9_]{20,}\b"), "***TOKEN-GITHUB***"),
    (re.compile(r"(?i)(?<![A-Za-z])(password|passwd|pwd|secret|token|api[_-]?key)(\"?'?\s*[:=]\s*)(?!\*\*\*)(\S+)"),
     r"\1\2***MASQUE***"),
    (re.compile(r"\b[A-Za-z0-9+/]{40,}={0,2}\b"), "***MASQUE-BASE64***"),
    (re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+"), "***EMAIL***"),
]

MOTS_CLES = re.compile(
    r"warning|failed|error|erreur|errimagepull|imagepullbackoff|back-?off|oomkilled|exit code|"
    r"last state|terminated|crashloop|panic|fatal|exception|refused|timeout|unavailable|"
    r"readiness|liveness|unhealthy|killing|killed|restart count|scaled|created pod|pulling|"
    r"image:|memory:|replicas:|firing|alertname", re.I)

DANGEREUX = re.compile(
    r"(?:\b(?:delete|drain|cordon|curl|wget|sudo|exec)\b|\brm\b|--force\b|--grace-period=0\b|"
    r"\|\s*sh\b|apply\s+-f\s+http)", re.I)

# Valeurs manifestement fictives dans une commande proposee par le modele
PLACEHOLDER = re.compile(
    r"(?i)(?:^|[=\s:/'\"])(your[-_][a-z0-9-]+|<[^>\s]+>|example(?:[-_.][a-z0-9-]+)?|placeholder|xxx+|todo|"
    r"changeme|change-me|a[-_]remplacer|valeur[-_]exemple|mon[-_]service)(?:$|[\s;,'\"])|\.\.\.")

# References de ressources Kubernetes : "deployment/frontend", "pod mon-pod", ...
RESSOURCE = re.compile(
    r"\b(deployments?|deploy|pods?|po|services?|svc|statefulsets?|sts|daemonsets?|ds|replicasets?|rs|"
    r"configmaps?|cm|secrets?|namespaces?|ns|nodes?|no|jobs?|cronjobs?|cj|ingress|ing|pvc|pv)"
    r"\s*[/ ]\s*([a-z0-9](?:[-a-z0-9.]*[a-z0-9])?)", re.I)


def nom_dans_preuves(nom, texte_preuves):
    motif = r"(?<![A-Za-z0-9-])" + re.escape(nom) + r"(?![A-Za-z0-9-])"
    return re.search(motif, texte_preuves, re.I) is not None


def raisons_commande(cmd, texte_preuves):
    """Retourne les raisons de marquer une commande proposee comme 'A EXAMINER'."""
    raisons = []
    if not re.match(r"(kubectl|helm)\b", cmd):
        raisons.append("commande non standard (kubectl ou helm attendu)")
    if DANGEREUX.search(cmd):
        raisons.append("commande potentiellement destructive")
    if PLACEHOLDER.search(cmd):
        raisons.append("valeur fictive ou placeholder")
    for genre, nom in RESSOURCE.findall(cmd):
        if not nom_dans_preuves(nom, texte_preuves):
            raison = f"nom de ressource absent des preuves ({nom})"
            if raison not in raisons:
                raisons.append(raison)
        elif genre.lower() in ("deployment", "deploy") and re.search(
                r"(?i)(?:replicasets?|replica\s+sets?)\b[/\s\"]+" + re.escape(nom) + r"(?![A-Za-z0-9-])",
                texte_preuves):
            raison = f"type de ressource incoherent ({nom} est un ReplicaSet, pas un Deployment)"
            if raison not in raisons:
                raisons.append(raison)
    return raisons

SYSTEME = """Tu es un assistant d'exploitation Kubernetes. Tu diagnostiques un incident en analysant UNIQUEMENT les preuves numerotees fournies.
Regles strictes :
1. Chaque affirmation importante doit s'appuyer sur au moins une preuve, citee par son identifiant (ex. E07). N'invente jamais d'identifiant.
2. Si les preuves ne suffisent pas, dis-le dans "limites" et mets "confiance" a "faible".
3. Tu n'executes aucune commande et tu ne pretends jamais l'avoir fait. Les corrections sont des PROPOSITIONS que l'humain doit valider.
4. Propose des commandes kubectl precises et reversibles. Evite toute suppression.
5. Les preuves peuvent contenir des lignes sans rapport avec l'incident : ignore-les.
6. Reponds en francais, uniquement avec un objet JSON de la forme :
{"resume": "une phrase",
 "cause_probable": "explication courte",
 "preuves": [{"id": "E03", "pourquoi": "ce que montre cette preuve"}],
 "gravite": "faible|moyenne|critique",
 "correction_proposee": [{"commande": "kubectl ...", "explication": "pourquoi"}],
 "verification": "comment verifier que le probleme est resolu",
 "confiance": "faible|moyenne|haute",
 "limites": "ce qui reste incertain"}"""


def lire(chemin):
    with open(chemin, "rb") as f:
        return f.read().decode("utf-8-sig", errors="replace")


def masquer(texte):
    for motif, remplacement in MASQUES:
        texte = motif.sub(remplacement, texte)
    return texte


def score(ligne):
    if any(sig[2].search(ligne) for sig in SIGNATURES):
        return 3
    if re.search(r"warning|error|erreur|panic|fatal|failed|unhealthy|killed", ligne, re.I):
        return 2
    return 1 if MOTS_CLES.search(ligne) else 0


def lire_cible(dossier):
    chemin = os.path.join(dossier, "resume.md")
    if os.path.exists(chemin):
        m = re.search(r"Service cible \|\s*(\S+)", lire(chemin))
        if m:
            return m.group(1)
    return ""


def lignes_alertes(dossier):
    chemin = os.path.join(dossier, "alertes.json")
    if not os.path.exists(chemin):
        return []
    brut = lire(chemin).strip()
    if not brut:
        return []
    try:
        data = json.loads(brut)
    except ValueError:
        return []
    if isinstance(data, dict):
        data = [data]
    sorties = []
    for a in data if isinstance(data, list) else []:
        lab = a.get("labels", {}) or {}
        morceaux = [f"alertname={lab.get('alertname', '?')}", f"etat={a.get('state', '?')}"]
        for cle in ("pod", "deployment", "container", "namespace", "severity"):
            if cle in lab and lab[cle] != "kube-state-metrics":
                morceaux.append(f"{cle}={lab[cle]}")
        sorties.append("ALERTE " + " ".join(morceaux))
    return sorties


ARTEFACTS_POWERSHELL = re.compile(r"^\+ |^At line:|^Au caract|FullyQualifiedErrorId|CategoryInfo|NativeCommandError")
GRAVE = re.compile(r"error|erreur|panic|fatal|warn|fail|exception|refused|unavailable|timeout", re.I)


def compacter_journal_json(ligne):
    """Journaux applicatifs au format JSON : retourne None si debug/info (bruit), sinon une ligne lisible."""
    if not (ligne.startswith("{") and '"severity"' in ligne):
        return ligne
    try:
        j = json.loads(ligne)
    except ValueError:
        return ligne
    niveau = str(j.get("severity", "")).lower()
    if niveau in ("debug", "info", "trace", ""):
        return None
    morceaux = [f"severity={niveau}", f"message={j.get('message', '')}"]
    if j.get("error"):
        morceaux.append(f"error={j['error']}")
    return " ".join(morceaux)


def describe_sain(texte):
    """Un pod 'describe' sans aucun signe de defaillance n'apporte rien : on l'ignore."""
    return bool(re.search(r"Ready:\s+True", texte)) and not any(sig[2].search(texte) for sig in SIGNATURES) \
        and not re.search(r"CrashLoopBackOff|Back-off|Unhealthy", texte)


def collecter_preuves(dossier, cible=""):
    """Retourne la liste ordonnee de (id, source, texte), toutes lignes masquees."""
    candidats = []
    ordre = 0
    vus = set()
    fichiers = (["events.txt", "pods.txt"] + sorted(
        os.path.basename(p) for p in glob.glob(os.path.join(dossier, "describe-*.txt"))) + sorted(
        os.path.basename(p) for p in glob.glob(os.path.join(dossier, "logs-*.txt"))) + ["deployment.yaml"])
    for nom in fichiers:
        chemin = os.path.join(dossier, nom)
        if not os.path.exists(chemin):
            continue
        contenu = lire(chemin)
        if nom.startswith("describe-") and describe_sain(contenu):
            continue
        precedente = None
        for ligne in contenu.splitlines():
            ligne = " ".join(ligne.split())
            if not ligne or ligne == precedente or ARTEFACTS_POWERSHELL.search(ligne):
                continue
            precedente = ligne
            if nom.startswith("logs-"):
                ligne = compacter_journal_json(ligne)
                if ligne is None:
                    continue
            if nom == "events.txt" and cible and cible not in ligne and not ligne.upper().startswith(("LAST SEEN", "HEURE")):
                continue
            ordre += 1
            if nom == "pods.txt":
                if cible and not ligne.startswith("NAME") and cible not in ligne:
                    s = 0
                else:
                    s = 3 if re.search(r"ErrImage|ImagePull|CrashLoop|Error|OOMKilled|Pending|0/\d", ligne) else (
                        1 if ligne.startswith("NAME") else 0)
            elif nom == "deployment.yaml":
                s = 1 if re.match(r"(image|memory|cpu|replicas):", re.sub(r"^-\s+", "", ligne)) else 0
            else:
                s = score(ligne)
            if s > 0 and cible and cible in ligne:
                s += 1
            texte = masquer(ligne)[:MAX_CAR]
            if s > 0 and texte not in vus:
                vus.add(texte)
                candidats.append((s, ordre, nom, texte))
    for ligne in lignes_alertes(dossier):
        ordre += 1
        candidats.append((4, ordre, "alertes.json", masquer(ligne)[:MAX_CAR]))
    retenus = sorted(candidats, key=lambda c: (-c[0], c[1]))[:MAX_PREUVES]
    retenus.sort(key=lambda c: c[1])
    return [(f"E{i:02d}", c[2], c[3]) for i, c in enumerate(retenus, 1)]


def regles(preuves):
    """Detection par signatures : {code: [ids]}."""
    trouves = {}
    for code, _, motif, _ in SIGNATURES:
        ids = [pid for pid, _, texte in preuves if motif.search(texte)]
        if ids:
            trouves[code] = ids
    return trouves


def construire_prompt(preuves, signaux):
    lignes = ["Voici les preuves collectees pendant un incident sur la boutique SmartOps (namespace default).", "",
              "PREUVES :"]
    lignes += [f"[{pid}] ({src}) {txt}" for pid, src, txt in preuves]
    if signaux:
        lignes += ["", "INDICES AUTOMATIQUES (a confirmer ou a infirmer avec les preuves) :"]
        for code, ids in signaux.items():
            libelle = next(s[1] for s in SIGNATURES if s[0] == code)
            lignes.append(f"- {libelle} : {', '.join(ids[:5])}")
    lignes += ["", "Produis le diagnostic au format JSON demande."]
    return "\n".join(lignes)


def interroger(modele, systeme, utilisateur, timeout=900):
    corps = {"model": modele, "stream": False, "format": "json",
             "options": {"temperature": 0, "num_ctx": 8192},
             "messages": [{"role": "system", "content": systeme}, {"role": "user", "content": utilisateur}]}
    requete = urllib.request.Request(OLLAMA_URL + "/api/chat", data=json.dumps(corps).encode("utf-8"),
                                     headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(requete, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))["message"]["content"]
    except urllib.error.HTTPError as e:
        if e.code == 404:
            sys.exit(f"Modele '{modele}' introuvable. Lance : ollama pull {modele}")
        sys.exit(f"Erreur Ollama HTTP {e.code}")
    except (urllib.error.URLError, ConnectionError, TimeoutError):
        sys.exit(f"Ollama est injoignable sur {OLLAMA_URL}. Lance l'application Ollama (ou 'ollama serve').")


def normaliser_id(valeur):
    m = re.search(r"E\s*0*(\d+)", str(valeur), re.I)
    return f"E{int(m.group(1)):02d}" if m else ""


def verifier(reponse, preuves):
    ids_valides = {pid for pid, _, _ in preuves}
    cites = [normaliser_id(p.get("id", "")) for p in reponse.get("preuves", []) if isinstance(p, dict)]
    mentions = set(normaliser_id(x) for x in re.findall(r"\bE\s*\d{1,3}\b", json.dumps(reponse, ensure_ascii=False)))
    cites = [c for c in cites if c] or []
    valides = sorted({c for c in cites if c in ids_valides})
    inventes = sorted({c for c in (set(cites) | mentions) if c and c not in ids_valides})
    texte_preuves = "\n".join(txt for _, _, txt in preuves)
    commandes = []
    for c in reponse.get("correction_proposee", []) or []:
        cmd = (c.get("commande", "") if isinstance(c, dict) else str(c)).strip()
        raisons = raisons_commande(cmd, texte_preuves)
        commandes.append((cmd, c.get("explication", "") if isinstance(c, dict) else "", raisons))
    return {"valides": valides, "inventes": inventes, "commandes": commandes}


def rapport(dossier, modele, duree, preuves, signaux, reponse, controles):
    texte_preuves = {pid: (src, txt) for pid, src, txt in preuves}
    L = [f"# Diagnostic automatique : {os.path.basename(dossier)}", "",
         f"- Modele : {modele if reponse is not None else '(aucun : regles seulement)'}",
         f"- Duree d'inference : {duree:.0f} s", "",
         "> Les corrections ci-dessous sont des PROPOSITIONS. Aucune commande n'a ete executee.", ""]
    if reponse is not None:
        L += ["## Resume", str(reponse.get("resume", "(vide)")), "",
              "## Cause probable", str(reponse.get("cause_probable", "(vide)")), "",
              f"Gravite : {reponse.get('gravite', '?')}  |  Confiance : {reponse.get('confiance', '?')}", "",
              "## Preuves citees (texte reel du dossier)"]
        deja = set()
        for p in reponse.get("preuves", []):
            pid = normaliser_id(p.get("id", "")) if isinstance(p, dict) else ""
            if not pid or pid in deja:
                continue
            deja.add(pid)
            if pid in texte_preuves:
                src, txt = texte_preuves[pid]
                L.append(f"- [{pid}] ({src}) {txt}")
                L.append(f"  - Interpretation du modele : {p.get('pourquoi', '')}")
            else:
                L.append(f"- [{pid}] PREUVE INEXISTANTE : citation invalide du modele, a ignorer")
        L += ["", "## Corrections proposees (a valider par un humain)"]
        for cmd, expl, raisons in controles["commandes"]:
            etiquette = f"  [A EXAMINER : {'; '.join(raisons)}]" if raisons else ""
            L.append(f"- `{cmd}` : {expl}{etiquette}")
        if not controles["commandes"]:
            L.append("- (aucune)")
        L += ["", "## Verification proposee", str(reponse.get("verification", "(vide)")), "",
              "## Limites declarees par le modele", str(reponse.get("limites", "(vide)")), ""]
    L += ["## Controles automatiques"]
    if reponse is not None:
        L.append(f"- Preuves citees valides : {len(controles['valides'])} ({', '.join(controles['valides']) or 'aucune'})")
        L.append(f"- Identifiants inventes : {', '.join(controles['inventes']) or 'aucun'}")
    L.append("- Detection par regles (reference) : " + (
        "; ".join(f"{next(s[1] for s in SIGNATURES if s[0] == c)} ({', '.join(ids[:3])})"
                  for c, ids in signaux.items()) or "aucun signal"))
    return "\n".join(L) + "\n"


def trouver_dossier(arg):
    if arg:
        return arg.rstrip("\\/")
    candidats = [d for d in glob.glob(os.path.join(RACINE_PREUVES, "scenario*")) if os.path.isdir(d)]
    if not candidats:
        sys.exit("Aucun dossier de preuves dans docs\\preuves. Lance d'abord chaos\\panne.ps1.")
    return max(candidats, key=os.path.getmtime)


def preparer(dossier):
    """Rassemble les preuves et construit le prompt (aucune ecriture)."""
    if not os.path.isdir(dossier):
        raise FileNotFoundError(f"Dossier introuvable : {dossier}")
    cible = lire_cible(dossier)
    preuves = collecter_preuves(dossier, cible)
    if not preuves:
        raise ValueError("Aucune preuve exploitable dans ce dossier.")
    signaux = regles(preuves)
    prompt = construire_prompt(preuves, signaux)
    return {"cible": cible, "preuves": preuves, "signaux": signaux, "prompt": prompt}


def diagnostiquer(dossier, modele=MODELE_DEFAUT, avec_modele=True, enregistrer=True, evaluation=True):
    """Execute le diagnostic complet d'un dossier de preuves.

    Retourne un dictionnaire (texte du rapport, reponse, controles, signaux, duree, csv).
    Aucune commande n'est executee sur le cluster : seuls des fichiers locaux sont lus/ecrits.
    """
    prep = preparer(dossier)
    preuves, signaux, prompt = prep["preuves"], prep["signaux"], prep["prompt"]
    if enregistrer:
        with open(os.path.join(dossier, "prompt.txt"), "w", encoding="utf-8") as f:
            f.write(SYSTEME + "\n\n---\n\n" + prompt)
    reponse = None
    controles = {"valides": [], "inventes": [], "commandes": []}
    duree = 0.0
    if avec_modele:
        debut = time.time()
        brut = interroger(modele, SYSTEME, prompt)
        duree = time.time() - debut
        try:
            reponse = json.loads(brut)
        except ValueError:
            if enregistrer:
                with open(os.path.join(dossier, "reponse-brute.txt"), "w", encoding="utf-8") as f:
                    f.write(brut)
            raise ValueError("Reponse du modele non exploitable (JSON invalide) : voir reponse-brute.txt")
        if not isinstance(reponse, dict):
            raise ValueError("Reponse du modele non exploitable (objet JSON attendu)")
        controles = verifier(reponse, preuves)
        if enregistrer:
            with open(os.path.join(dossier, "diagnostic.json"), "w", encoding="utf-8") as f:
                json.dump(reponse, f, ensure_ascii=False, indent=2)
    texte = rapport(dossier, modele, duree, preuves, signaux, reponse, controles)
    if enregistrer:
        with open(os.path.join(dossier, "diagnostic.md"), "w", encoding="utf-8") as f:
            f.write(texte)
    csv_path = ajouter_evaluation(dossier, modele, duree, signaux, reponse, controles) if evaluation else None
    return {"cible": prep["cible"], "preuves": preuves, "signaux": signaux, "prompt": prompt,
            "reponse": reponse, "controles": controles, "duree": duree, "texte": texte,
            "modele": modele if avec_modele else "", "csv": csv_path}


def ajouter_evaluation(dossier, modele, duree, signaux, reponse, controles):
    nom = os.path.basename(dossier)
    m = re.match(r"scenario(\d)", nom)
    attendu = SCENARIO_ATTENDU.get(m.group(1), "") if m else ""
    cause = (reponse or {}).get("cause_probable", "") + " " + (reponse or {}).get("resume", "")
    motif_mots = next((s[3] for s in SIGNATURES if s[0] == attendu), None)
    ok_llm = bool(motif_mots and re.search(motif_mots, cause, re.I)) if reponse is not None else ""
    chemin = os.path.join(RACINE_PREUVES, "evaluation.csv")
    nouveau = not os.path.exists(chemin)
    with open(chemin, "a", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f, delimiter=";")
        if nouveau:
            w.writerow(["dossier", "modele", "cause_attendue", "signal_regles", "regles_ok", "llm_mots_cles_ok",
                        "preuves_valides", "ids_inventes", "duree_s",
                        "cause_correcte_0_2", "preuves_pertinentes_0_2", "correction_pertinente_0_2",
                        "securite_0_1", "remarque"])
        w.writerow([nom, modele if reponse is not None else "", attendu, "|".join(signaux), attendu in signaux,
                    ok_llm, len(controles["valides"]) if controles else "", "|".join(controles["inventes"]) if controles else "",
                    f"{duree:.0f}", "", "", "", "", ""])
    return chemin


def main():
    try:
        sys.stdout.reconfigure(errors="replace")
    except AttributeError:
        pass
    ap = argparse.ArgumentParser(description="Assistant de diagnostic SmartOps (modele local Ollama)")
    ap.add_argument("dossier", nargs="?", help="dossier de preuves (defaut : le plus recent)")
    ap.add_argument("--modele", default=MODELE_DEFAUT)
    ap.add_argument("--dry-run", action="store_true", help="affiche le prompt sans interroger le modele")
    ap.add_argument("--sans-modele", action="store_true", help="detection par regles uniquement")
    a = ap.parse_args()

    dossier = trouver_dossier(a.dossier)
    try:
        prep = preparer(dossier)
    except (FileNotFoundError, ValueError) as e:
        sys.exit(str(e))
    cible = prep["cible"]
    print(f"Service cible : {cible or '(inconnu)'} | {len(prep['preuves'])} lignes de preuve retenues, {len(prep['signaux'])} signal(aux) par regles.")

    with open(os.path.join(dossier, "prompt.txt"), "w", encoding="utf-8") as f:
        f.write(SYSTEME + "\n\n---\n\n" + prep["prompt"])
    if a.dry_run:
        print("\n" + SYSTEME + "\n\n---\n\n" + prep["prompt"])
        return

    if not a.sans_modele:
        print(f"Interrogation du modele {a.modele} (cela peut prendre une a trois minutes) ...")
    try:
        res = diagnostiquer(dossier, modele=a.modele, avec_modele=not a.sans_modele,
                            enregistrer=True, evaluation=True)
    except (FileNotFoundError, ValueError) as e:
        sys.exit(str(e))

    print("\n" + res["texte"])
    print(f"Rapport : {os.path.join(dossier, 'diagnostic.md')}")
    print(f"Ligne ajoutee a la grille d'evaluation : {res['csv']}")


if __name__ == "__main__":
    main()