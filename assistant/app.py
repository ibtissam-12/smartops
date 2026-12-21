#!/usr/bin/env python3
"""
SmartOps - console d'exploitation Streamlit.

Trois onglets : vue d'ensemble, dashboard Grafana, analyse visuelle d'un incident.
La surveillance automatique tourne en arriere-plan (lecture seule) : des qu'une
alerte SmartOps est en firing, elle collecte les preuves et lance le diagnostic.

Lancement (depuis la racine du depot) :
  python -m streamlit run assistant\\app.py
"""
import html
import json
import os
import re
import sys
import urllib.error
import urllib.request
from datetime import datetime

import streamlit as st

DOSSIER = os.path.dirname(os.path.abspath(__file__))
BASE = os.path.dirname(DOSSIER)
if DOSSIER not in sys.path:
    sys.path.insert(0, DOSSIER)

import diagnostic  # noqa: E402
import watcher  # noqa: E402

PREUVES = os.path.join(BASE, "docs", "preuves")
ETAT_WATCHER = os.path.join(DOSSIER, ".watcher-state.json")
GRAFANA_URL = os.environ.get("GRAFANA_URL", "http://localhost:3000/d/smartops-sante")

LIBELLES_ALERTES = {
    "PodNonPret": "Pod indisponible",
    "DeploymentIndisponible": "Déploiement indisponible",
    "ServiceArrete": "Service arrêté",
    "RedemarragesRepetes": "Redémarrages répétés",
    "MemoireProcheLimite": "Mémoire élevée",
    "CurrencyServiceMemoireElevee": "Mémoire currencyservice",
}
LIBELLES_STATUT = {
    "traite": ("Analysé", "green"),
    "en_cours": ("Analyse en cours", "amber"),
    "erreur": ("Échec de l'analyse", "red"),
}


def esc(valeur):
    return html.escape(str(valeur if valeur is not None else ""))


def badge(texte, variante="slate"):
    return f'<span class="badge badge-{esc(variante)}">{esc(texte)}</span>'


def libelle_alerte(nom):
    return LIBELLES_ALERTES.get(str(nom), str(nom))


def injecter_styles():
    st.markdown(
        """
        <style>
        :root {
            --card: #111C2E;
            --card-2: #0F1A2B;
            --border: #1E2E4A;
            --muted: #94A3B8;
            --accent: #38BDF8;
        }
        html, body, .stApp {
            font-family: "Inter", "Segoe UI", system-ui, -apple-system, sans-serif;
        }
        [data-testid="stIconMaterial"] {
            font-family: "Material Symbols Rounded" !important;
        }
        .stApp {
            background:
                radial-gradient(1100px 520px at 12% -12%, #122540 0%, rgba(11,18,32,0) 60%),
                radial-gradient(900px 420px at 100% 0%, #1a1b3f 0%, rgba(11,18,32,0) 55%),
                #0B1220;
        }
        header[data-testid="stHeader"] { display: none !important; }
        #MainMenu, footer { visibility: hidden; }
        [data-testid="stSkillsNudge"], [data-testid="stSkillsNudgeAnchor"] { display: none !important; }
        [data-testid="stSidebar"], [data-testid="stSidebarCollapsedControl"] { display: none !important; }
        .block-container { padding-top: 1.4rem; padding-bottom: 3rem; max-width: 1420px; }

        /* En-tete compact */
        .hero {
            display: flex; justify-content: space-between; align-items: center; gap: 16px;
            padding: 18px 22px; border: 1px solid var(--border); border-radius: 16px;
            background: linear-gradient(135deg, rgba(17,28,46,.92), rgba(13,24,43,.75));
            box-shadow: 0 12px 34px rgba(0,0,0,.22);
            margin-bottom: 14px;
        }
        .hero-title { font-size: 1.55rem; font-weight: 750; color: #F8FAFC; letter-spacing: -.02em; line-height: 1.1; }
        .hero-sub { color: var(--muted); font-size: .84rem; margin-top: 3px; }
        .hero-status { display: flex; align-items: center; gap: 8px; }

        /* Badges */
        .badge {
            display: inline-flex; align-items: center; padding: 2px 10px; border-radius: 999px;
            font-size: .72rem; font-weight: 650; letter-spacing: .01em; white-space: nowrap;
        }
        .badge-green  { background: rgba(34,197,94,.14);  color: #4ADE80; border: 1px solid rgba(34,197,94,.35); }
        .badge-red    { background: rgba(239,68,68,.14);  color: #F87171; border: 1px solid rgba(239,68,68,.35); }
        .badge-amber  { background: rgba(245,158,11,.14); color: #FBBF24; border: 1px solid rgba(245,158,11,.35); }
        .badge-cyan   { background: rgba(56,189,248,.13); color: #7DD3FC; border: 1px solid rgba(56,189,248,.35); }
        .badge-indigo { background: rgba(129,140,248,.14); color: #A5B4FC; border: 1px solid rgba(129,140,248,.35); }
        .badge-slate  { background: rgba(148,163,184,.12); color: #CBD5E1; border: 1px solid rgba(148,163,184,.3); }

        /* Cartes KPI */
        .kpi-card {
            position: relative; overflow: hidden;
            background: linear-gradient(160deg, var(--card) 0%, var(--card-2) 100%);
            border: 1px solid var(--border); border-radius: 14px;
            padding: 16px 18px 14px 18px; min-height: 96px;
        }
        .kpi-card::before {
            content: ""; position: absolute; left: 0; top: 14px; bottom: 14px; width: 3px;
            border-radius: 0 3px 3px 0; background: var(--kpi-accent, #38BDF8);
        }
        .kpi-card.accent-cyan   { --kpi-accent: #38BDF8; }
        .kpi-card.accent-red    { --kpi-accent: #EF4444; }
        .kpi-card.accent-green  { --kpi-accent: #22C55E; }
        .kpi-card.accent-indigo { --kpi-accent: #818CF8; }
        .kpi-card.accent-amber  { --kpi-accent: #F59E0B; }
        .kpi-label {
            font-size: .7rem; letter-spacing: .08em; text-transform: uppercase;
            color: var(--muted); font-weight: 700;
        }
        .kpi-value { font-size: 2rem; font-weight: 750; color: #F8FAFC; line-height: 1.25; margin-top: 4px; }

        /* Titres */
        .section-head { display: flex; align-items: center; gap: 9px; margin: 16px 0 8px 0; }
        .section-dot {
            width: 8px; height: 8px; border-radius: 50%; background: var(--accent);
            box-shadow: 0 0 0 4px rgba(56,189,248,.12);
        }
        .section-title { font-size: 1rem; font-weight: 700; color: #F1F5F9; letter-spacing: -.01em; }
        .eyebrow {
            font-size: .68rem; letter-spacing: .1em; text-transform: uppercase;
            color: #7C8BA1; font-weight: 700; margin-bottom: 6px;
        }

        /* Tableaux */
        .table-wrap {
            border: 1px solid var(--border); border-radius: 12px; overflow: hidden;
            background: rgba(17,28,46,.82);
        }
        table.smart-table { width: 100%; border-collapse: collapse; font-size: .85rem; }
        .smart-table thead th {
            text-align: left; padding: 10px 14px; color: var(--muted);
            font-size: .69rem; text-transform: uppercase; letter-spacing: .07em; font-weight: 700;
            background: rgba(255,255,255,.025); border-bottom: 1px solid var(--border);
        }
        .smart-table tbody td {
            padding: 10px 14px; color: #E2E8F0; border-bottom: 1px solid rgba(30,46,74,.55);
            vertical-align: middle;
        }
        .smart-table tbody tr:last-child td { border-bottom: none; }
        .smart-table tbody tr:hover td { background: rgba(56,189,248,.035); }

        /* Etats vides */
        .empty-state {
            border: 1px dashed var(--border); border-radius: 12px;
            padding: 18px 16px; text-align: center; color: var(--muted);
            background: rgba(17,28,46,.45); font-size: .85rem;
        }
        .live-line { display: flex; align-items: center; gap: 8px; color: var(--muted); font-size: .76rem; padding-top: 6px; }
        .live-dot {
            width: 7px; height: 7px; border-radius: 50%; background: #22C55E;
            box-shadow: 0 0 0 4px rgba(34,197,94,.12);
        }

        /* Diagnostic visuel */
        .diag-stats { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 12px; margin: 6px 0 12px 0; }
        .diag-stat {
            background: linear-gradient(160deg, var(--card) 0%, var(--card-2) 100%);
            border: 1px solid var(--border); border-radius: 14px; padding: 14px 16px;
        }
        .diag-label { font-size: .68rem; letter-spacing: .09em; text-transform: uppercase; color: var(--muted); font-weight: 700; }
        .diag-val { font-size: 1.35rem; font-weight: 750; color: #F8FAFC; margin-top: 3px; }
        .diag-sub { font-size: .74rem; color: #7C8BA1; margin-top: 5px; }
        .meter { height: 6px; border-radius: 999px; background: #1E293B; margin-top: 9px; overflow: hidden; }
        .meter > span { display: block; height: 100%; border-radius: 999px; }
        .bar-green { background: #22C55E; }
        .bar-amber { background: #F59E0B; }
        .bar-red   { background: #EF4444; }
        .bar-cyan  { background: #38BDF8; }
        .bar-slate { background: #64748B; }

        .cause-card {
            background: rgba(17,28,46,.82); border: 1px solid var(--border);
            border-left: 3px solid #38BDF8; border-radius: 12px; padding: 14px 16px; margin-bottom: 12px;
        }
        .cause-text { font-size: 1.02rem; font-weight: 600; color: #F1F5F9; line-height: 1.45; }
        .cause-sub { font-size: .84rem; color: var(--muted); margin-top: 5px; line-height: 1.45; }

        .ev-grid {
            display: grid; grid-template-columns: repeat(auto-fit, minmax(250px, 1fr));
            gap: 10px; margin-bottom: 12px;
        }
        .ev-card {
            display: flex; gap: 10px; align-items: flex-start;
            background: rgba(17,28,46,.7); border: 1px solid var(--border);
            border-radius: 12px; padding: 11px 13px;
        }
        .ev-id {
            flex: 0 0 auto; font-family: "JetBrains Mono", Consolas, monospace;
            font-size: .7rem; font-weight: 700; color: #7DD3FC;
            background: rgba(56,189,248,.1); border: 1px solid rgba(56,189,248,.25);
            border-radius: 6px; padding: 2px 6px; margin-top: 1px;
        }
        .ev-text { font-size: .84rem; color: #CBD5E1; line-height: 1.45; }

        .action-card {
            background: linear-gradient(135deg, rgba(17,28,46,.9), rgba(13,24,43,.78));
            border: 1px solid rgba(56,189,248,.28); border-radius: 14px;
            padding: 15px 17px; margin-top: 4px;
        }
        .cmd {
            display: block; font-family: "JetBrains Mono", Consolas, monospace;
            font-size: .8rem; color: #7DD3FC; background: #070D18;
            border: 1px solid var(--border); border-radius: 8px;
            padding: 10px 12px; margin: 8px 0; overflow-wrap: anywhere; white-space: pre-wrap;
        }
        .action-text { font-size: .86rem; color: #CBD5E1; line-height: 1.45; }
        .action-note { font-size: .72rem; color: #64748B; margin-top: 9px; }
        .warn-box {
            background: rgba(245,158,11,.1); border: 1px solid rgba(245,158,11,.35);
            color: #FBBF24; border-radius: 10px; padding: 9px 12px; margin-top: 8px; font-size: .8rem;
        }
        .mini-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px; }
        .mini-card {
            background: rgba(17,28,46,.7); border: 1px solid var(--border);
            border-radius: 12px; padding: 12px 14px; font-size: .82rem; color: #CBD5E1; line-height: 1.45;
        }

        div[data-testid="stVerticalBlockBorderWrapper"] {
            background: rgba(17,28,46,.62); border-color: var(--border) !important; border-radius: 14px;
        }
        button[data-baseweb="tab"] { font-weight: 600; }
        div[data-testid="stExpander"] { border-color: var(--border); border-radius: 12px; }
        </style>
        """,
        unsafe_allow_html=True,
    )


def section(titre):
    st.markdown(
        f'<div class="section-head"><span class="section-dot"></span>'
        f'<span class="section-title">{esc(titre)}</span></div>',
        unsafe_allow_html=True,
    )


def empty_state(message):
    st.markdown(f'<div class="empty-state">{message}</div>', unsafe_allow_html=True)


def table_html(entetes, lignes):
    th = "".join(f"<th>{esc(e)}</th>" for e in entetes)
    corps = "".join("<tr>" + "".join(f"<td>{c}</td>" for c in ligne) + "</tr>" for ligne in lignes)
    st.markdown(
        f'<div class="table-wrap"><table class="smart-table">'
        f"<thead><tr>{th}</tr></thead><tbody>{corps}</tbody></table></div>",
        unsafe_allow_html=True,
    )


def kpi(col, libelle, valeur, accent):
    col.markdown(
        f'<div class="kpi-card accent-{esc(accent)}">'
        f'<div class="kpi-label">{esc(libelle)}</div>'
        f'<div class="kpi-value">{esc(valeur)}</div></div>',
        unsafe_allow_html=True,
    )


def lister_dossiers():
    """Dossiers de preuves (scenario* et auto*), du plus recent au plus ancien."""
    if not os.path.isdir(PREUVES):
        return []
    dossiers = [os.path.join(PREUVES, n) for n in os.listdir(PREUVES)
                if os.path.isdir(os.path.join(PREUVES, n)) and n.startswith(("scenario", "auto-"))]
    return sorted(dossiers, key=os.path.getmtime, reverse=True)


def lire_etat_watcher():
    try:
        with open(ETAT_WATCHER, encoding="utf-8") as f:
            etat = json.load(f)
        if isinstance(etat, dict) and isinstance(etat.get("incidents_actifs"), dict):
            return etat
    except (OSError, ValueError):
        pass
    return {"incidents_actifs": {}}


def nom_dossier(chemin):
    return os.path.basename(chemin.rstrip("\\/"))


def etiqueter_incident(chemin):
    """Libelle lisible pour un dossier d'incident (service et date)."""
    nom = nom_dossier(chemin)
    service = diagnostic.lire_cible(chemin) or "?"
    for motif, prefixe in ((r"^auto-.+-(\d{8})-(\d{6})$", ""),
                           (r"^scenario(\d+)-.+-(\d{8})-(\d{6})$", "scenario")):
        m = re.match(motif, nom)
        if not m:
            continue
        try:
            if prefixe:
                dt = datetime.strptime(m.group(2) + m.group(3), "%Y%m%d%H%M%S")
                return f"Scénario {m.group(1)} · {service} · {dt.strftime('%d/%m %H:%M')}"
            dt = datetime.strptime(m.group(1) + m.group(2), "%Y%m%d%H%M%S")
            return f"{service} · {dt.strftime('%d/%m %H:%M')}"
        except ValueError:
            pass
    return f"{service} · {nom}"


def heure_courte(valeur):
    if not valeur:
        return "—"
    try:
        d = datetime.fromisoformat(str(valeur).replace("Z", "+00:00"))
        return d.astimezone().strftime("%d/%m %H:%M:%S")
    except ValueError:
        return str(valeur)


@st.cache_resource
def surveillance_partagee():
    """Instance unique de surveillance, partagée entre les reruns Streamlit."""
    return watcher.Surveillance()


def demarrer_surveillance():
    surv = surveillance_partagee()
    surv.config.update(intervalle=15, modele=diagnostic.MODELE_DEFAUT,
                       sans_modele=False, sans_repli=False)
    surv.demarrer()
    return surv


# ---------------------------------------------------------------------------
# Vue d'ensemble
# ---------------------------------------------------------------------------
def page_tableau_de_bord():
    @st.fragment(run_every="8s")
    def contenu():
        c1, c2 = st.columns([6, 1])
        with c1:
            st.markdown(
                f'<div class="live-line"><span class="live-dot"></span>'
                f'Mis à jour à {datetime.now().strftime("%H:%M:%S")}</div>',
                unsafe_allow_html=True,
            )
        with c2:
            if st.button("Actualiser", use_container_width=True):
                st.rerun(scope="fragment")

        try:
            alertes = watcher.lire_alertes()
            erreur = ""
        except Exception:
            alertes, erreur = [], "Alertes momentanément indisponibles."

        cache_pods = {}
        lignes = []
        if not erreur:
            for a in alertes:
                labels = a.get("labels") or {}
                nom = labels.get("alertname", "")
                if nom not in watcher.ALERTES_SMARTOPS:
                    continue
                lignes.append({
                    "Alerte": nom,
                    "Etat": a.get("state", "pending"),
                    "Service": watcher.service_de_alerte(a, cache_pods) or "?",
                    "Depuis": a.get("activeAt", ""),
                })
        firing = [l for l in lignes if str(l["Etat"]).lower() == "firing"]
        actifs = lire_etat_watcher().get("incidents_actifs", {})
        dossiers = lister_dossiers()
        analyses_auto = [d for d in dossiers
                         if nom_dossier(d).startswith("auto-")
                         and os.path.exists(os.path.join(d, "diagnostic.json"))]

        if erreur:
            st.warning(erreur)

        k1, k2, k3 = st.columns(3, gap="medium")
        kpi(k1, "Alertes actives", len(firing), "red" if firing else "green")
        kpi(k2, "Incidents en cours", len(actifs), "amber" if actifs else "indigo")
        kpi(k3, "Analyses automatiques", len(analyses_auto), "cyan")

        section("Alertes")
        if lignes:
            corps = []
            for l in lignes:
                etat = str(l["Etat"]).lower()
                variante = "red" if etat == "firing" else "amber"
                libelle_etat = "Active" if etat == "firing" else "En attente"
                corps.append([
                    f"<strong>{esc(libelle_alerte(l['Alerte']))}</strong>",
                    badge(libelle_etat, variante),
                    esc(l["Service"]),
                    esc(heure_courte(l["Depuis"])),
                ])
            table_html(["Alerte", "État", "Service", "Depuis"], corps)
        else:
            empty_state("Aucune alerte active.")

        section("Incidents en cours")
        if actifs:
            corps = []
            for service, v in actifs.items():
                statut = str(v.get("statut", ""))
                libelle_statut, variante = LIBELLES_STATUT.get(statut, (statut or "—", "slate"))
                alertes_lib = ", ".join(libelle_alerte(a) for a in v.get("alertes", []))
                corps.append([
                    f"<strong>{esc(service)}</strong>",
                    esc(alertes_lib),
                    badge(libelle_statut, variante),
                ])
            table_html(["Service", "Alertes", "Statut"], corps)
        else:
            empty_state("Aucun incident en cours.")

    contenu()


# ---------------------------------------------------------------------------
# Grafana integre dans la meme interface
# ---------------------------------------------------------------------------
def statut_grafana():
    """Retourne 'integrable', 'externe' (iframe refusee) ou 'injoignable'."""
    try:
        with urllib.request.urlopen(GRAFANA_URL, timeout=3) as r:
            xfo = str(r.headers.get("X-Frame-Options") or "").lower()
            csp = str(r.headers.get("Content-Security-Policy") or "").lower()
            if "deny" in xfo or "frame-ancestors 'none'" in csp or "frame-ancestors 'self'" in csp:
                return "externe"
            return "integrable"
    except (urllib.error.URLError, OSError, ValueError):
        return "injoignable"


def page_grafana():
    statut = statut_grafana()
    if statut == "integrable":
        url = GRAFANA_URL + ("&" if "?" in GRAFANA_URL else "?") + "kiosk&theme=dark"
        st.iframe(url, height=820)
        return
    empty_state("Grafana ne répond pas." if statut == "injoignable"
                else "Grafana s'ouvre dans un nouvel onglet.")
    st.link_button("Ouvrir Grafana", GRAFANA_URL)


# ---------------------------------------------------------------------------
# Analyse visuelle
# ---------------------------------------------------------------------------
def charger_analyse(dossier):
    try:
        with open(os.path.join(dossier, "diagnostic.json"), encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def controler_analyse(dossier, data):
    try:
        preuves = diagnostic.collecter_preuves(dossier, diagnostic.lire_cible(dossier))
        return diagnostic.verifier(data, preuves)
    except Exception:
        commandes = []
        for c in data.get("correction_proposee", []) or []:
            if isinstance(c, dict):
                commandes.append((str(c.get("commande", "")).strip(),
                                  str(c.get("explication", "")), []))
            else:
                commandes.append((str(c).strip(), "", []))
        return {"valides": [], "inventes": [], "commandes": commandes}


def lancer_analyse(dossier):
    """Analyse a la demande : modele local, repli silencieux sur les regles seules."""
    try:
        res = diagnostic.diagnostiquer(dossier, modele=diagnostic.MODELE_DEFAUT,
                                       avec_modele=True, enregistrer=False, evaluation=False)
        repli = res.get("reponse") is None
    except Exception:
        res = diagnostic.diagnostiquer(dossier, modele=diagnostic.MODELE_DEFAUT,
                                       avec_modele=False, enregistrer=False, evaluation=False)
        repli = True
    return {"dossier": dossier, "reponse": res.get("reponse"),
            "controles": res.get("controles"), "signaux": res.get("signaux"), "repli": repli}


def _niveau_gravite(valeur):
    return {"faible": ("green", 30), "moyenne": ("amber", 65),
            "critique": ("red", 95)}.get(str(valeur or "").lower(), ("slate", 20))


def _niveau_confiance(valeur):
    return {"faible": ("amber", 35), "moyenne": ("cyan", 65),
            "haute": ("green", 90)}.get(str(valeur or "").lower(), ("slate", 20))


def afficher_analyse(data, controles):
    preuves = [p for p in (data.get("preuves") or []) if isinstance(p, dict)]
    valides = set(controles.get("valides") or [])
    if valides:
        preuves = [p for p in preuves
                   if diagnostic.normaliser_id(p.get("id", "")) in valides]

    grav = str(data.get("gravite") or "—").capitalize()
    conf = str(data.get("confiance") or "—").capitalize()
    var_g, pct_g = _niveau_gravite(grav)
    var_c, pct_c = _niveau_confiance(conf)
    st.markdown(
        '<div class="diag-stats">'
        f'<div class="diag-stat"><div class="diag-label">Gravité</div>'
        f'<div class="diag-val">{esc(grav)}</div>'
        f'<div class="meter"><span class="bar-{var_g}" style="width:{pct_g}%"></span></div></div>'
        f'<div class="diag-stat"><div class="diag-label">Confiance</div>'
        f'<div class="diag-val">{esc(conf)}</div>'
        f'<div class="meter"><span class="bar-{var_c}" style="width:{pct_c}%"></span></div></div>'
        f'<div class="diag-stat"><div class="diag-label">Preuves</div>'
        f'<div class="diag-val">{len(preuves)}</div>'
        '<div class="diag-sub">vérifiées</div></div>'
        '</div>',
        unsafe_allow_html=True,
    )

    cause = str(data.get("cause_probable") or "").strip()
    resume = str(data.get("resume") or "").strip()
    if cause or resume:
        sous = f'<div class="cause-sub">{esc(resume)}</div>' if resume and resume != cause else ""
        st.markdown(
            f'<div class="cause-card"><div class="eyebrow">Cause probable</div>'
            f'<div class="cause-text">{esc(cause or resume)}</div>{sous}</div>',
            unsafe_allow_html=True,
        )

    if preuves:
        cartes = "".join(
            f'<div class="ev-card"><span class="ev-id">'
            f'{esc(diagnostic.normaliser_id(p.get("id", "")) or p.get("id", ""))}</span>'
            f'<span class="ev-text">{esc(p.get("pourquoi", ""))}</span></div>'
            for p in preuves
        )
        st.markdown(f'<div class="eyebrow">Éléments retenus</div><div class="ev-grid">{cartes}</div>',
                    unsafe_allow_html=True)

    commandes = list(controles.get("commandes") or [])
    if commandes:
        for cmd, expl, raisons in commandes:
            alerte = ""
            if raisons:
                alerte = (f'<div class="warn-box"><strong>À vérifier avant application</strong> — '
                          f'{esc("; ".join(str(r) for r in raisons))}</div>')
            st.markdown(
                f'<div class="action-card"><div class="eyebrow">Action proposée</div>'
                f'<div class="cmd">{esc(cmd)}</div>'
                f'<div class="action-text">{esc(expl)}</div>{alerte}'
                f'<div class="action-note">Proposition — aucune commande exécutée.</div></div>',
                unsafe_allow_html=True,
            )
    else:
        st.markdown('<div class="action-card"><div class="eyebrow">Action proposée</div>'
                    '<div class="action-text">Aucune action proposée.</div></div>',
                    unsafe_allow_html=True)

    verif = str(data.get("verification") or "").strip()
    limites = str(data.get("limites") or "").strip()
    if verif or limites:
        with st.expander("Vérification et limites"):
            st.markdown(
                '<div class="mini-grid">'
                + (f'<div class="mini-card"><div class="eyebrow">Vérification</div>{esc(verif)}</div>' if verif else "")
                + (f'<div class="mini-card"><div class="eyebrow">Limites</div>{esc(limites)}</div>' if limites else "")
                + "</div>",
                unsafe_allow_html=True,
            )


def afficher_signaux(signaux):
    noms = []
    for code, ids in (signaux or {}).items():
        libelle = next((s[1] for s in diagnostic.SIGNATURES if s[0] == code), code)
        noms.append((libelle, ids))
    if not noms:
        empty_state("Aucun signal détecté.")
        return
    cartes = "".join(
        f'<div class="ev-card"><span class="ev-id">{esc(", ".join(ids[:3]))}</span>'
        f'<span class="ev-text">{esc(libelle)}</span></div>' for libelle, ids in noms)
    st.markdown(
        '<div class="cause-card"><div class="eyebrow">Signaux détectés</div>'
        '<div class="cause-text">Analyse visuelle indisponible pour cet incident.</div></div>'
        f'<div class="ev-grid" style="margin-top:10px">{cartes}</div>',
        unsafe_allow_html=True,
    )


def page_diagnostic():
    dossiers = lister_dossiers()
    if not dossiers:
        empty_state("Aucun incident disponible.")
        return
    c1, c2 = st.columns([4, 1])
    with c1:
        choix = st.selectbox("Incident", dossiers, format_func=etiqueter_incident)
    analyse = st.session_state.get("analyse_courante")
    if not (analyse and analyse.get("dossier") == choix):
        data = charger_analyse(choix)
        analyse = ({"dossier": choix, "reponse": data, "controles": controler_analyse(choix, data),
                    "signaux": None, "repli": False} if data else None)
    with c2:
        bouton = st.button("Relancer l'analyse" if analyse else "Analyser",
                           type="secondary" if analyse else "primary", use_container_width=True)
    if bouton:
        with st.spinner("Analyse en cours…"):
            try:
                analyse = lancer_analyse(choix)
                st.session_state["analyse_courante"] = analyse
            except Exception:
                st.error("Analyse impossible pour cet incident.")
                analyse = None
    if analyse is None:
        empty_state("Aucune analyse disponible pour cet incident.")
        return
    if analyse.get("reponse"):
        afficher_analyse(analyse["reponse"], analyse.get("controles") or {})
    else:
        afficher_signaux(analyse.get("signaux") or {})


def main():
    st.set_page_config(page_title="SmartOps", page_icon="S", layout="wide",
                       initial_sidebar_state="collapsed")
    injecter_styles()
    surv = demarrer_surveillance()
    statut = (badge("Surveillance active", "green") if surv.actif()
              else badge("Surveillance en attente", "amber"))
    st.markdown(
        '<div class="hero"><div><div class="hero-title">SmartOps</div>'
        '<div class="hero-sub">Supervision et diagnostic</div></div>'
        f'<div class="hero-status">{statut}</div></div>',
        unsafe_allow_html=True,
    )
    onglet1, onglet2, onglet3 = st.tabs(["Vue d'ensemble", "Grafana", "Analyse"])
    with onglet1:
        page_tableau_de_bord()
    with onglet2:
        page_grafana()
    with onglet3:
        page_diagnostic()


if __name__ == "__main__":
    main()
