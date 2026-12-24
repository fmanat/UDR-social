#!/usr/bin/env python3
"""Écho : relevé quotidien des performances des réseaux (vues, likes, commentaires, abonnés).

Lecture seule chez Post For Me (aucune publication, aucune modification). À lancer une fois par
jour, vers 8 h 45, là où vivent les variables du service de publication (serveur Contabo).

  python scripts/releve_reseaux.py            relève, enregistre, envoie à la page de statistiques
  python scripts/releve_reseaux.py --essai    interroge les comptes et affiche, n'enregistre ni n'envoie rien

Les réseaux donnent des compteurs cumulés par publication. Les vues d'un jour sont donc la
différence entre deux relevés : le premier jour sert de point de départ, sans chiffre du jour.
Une donnée absente reste absente (null), elle n'est jamais remplacée par zéro.

Variables : celles du service, plus ECHO_STATS_CLE (clé d'envoi des relevés, CLAUDE_USAGE_SECRET
du site), ECHO_STATS_URL (facultatif) et ECHO_DATA_DIR (facultatif, sinon PUBLISH_DATA_DIR).
"""
import json
import os
import sqlite3
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from udr_publish.postforme import PostForMeClient, PostForMeError  # noqa: E402
from udr_publish.settings import load_settings  # noqa: E402

COMPTES = {  # clé : (nom affiché, réseau)
    "facebook": ("Un dernier regard", "Facebook"),
    "instagram": ("Un dernier regard", "Instagram"),
    "tiktok": ("Un dernier regard", "TikTok"),
    "youtube": ("Un dernier regard", "YouTube"),
    "linkedin": ("Un dernier regard", "LinkedIn"),
    "x": ("Un dernier regard", "X"),
    "facebook_repere": ("Repère Funéraire", "Facebook"),
}
DONNEES = "https://raw.githubusercontent.com/fmanat/UDR-social/echo/donnees/"
URL = "https://reperefuneraire.fr/stats/reseaux.json"
AGE_MAX = timedelta(days=100)   # au-delà, une publication ne fait presque plus de vues
PAGES_MAX = 60
MESURES = ("vues", "likes", "commentaires")


def nombre(*valeurs):
    """Première valeur numérique présente ; None si aucune."""
    for v in valeurs:
        if isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0:
            return int(v)
    return None


def mesurer(reseau, m):
    """Métriques d'une publication → (vues, likes, commentaires)."""
    m = m or {}
    g = m.get
    if reseau == "Facebook":
        return (nombre(g("media_views"), g("video_views")), nombre(g("reactions_total"), g("reactions_like")),
                nombre(g("comments")))
    if reseau == "TikTok":
        return (nombre(g("view_count"), g("video_views")), nombre(g("like_count"), g("likes")),
                nombre(g("comment_count"), g("comments")))
    if reseau == "LinkedIn":
        return nombre(g("impressionCount"), g("videoView")), nombre(g("likeCount")), nombre(g("commentCount"))
    if reseau == "X":
        p = g("public_metrics") or g("organic_metrics") or {}
        return nombre(p.get("impression_count")), nombre(p.get("like_count")), nombre(p.get("reply_count"))
    return nombre(g("views")), nombre(g("likes")), nombre(g("comments"))  # YouTube, Instagram


def date_post(reseau, post):
    if post.get("posted_at"):
        try:
            d = datetime.fromisoformat(str(post["posted_at"]).replace("Z", "+00:00"))
            return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
        except ValueError:
            pass
    ident = str(post.get("platform_post_id") or "")
    if reseau == "X" and ident.isdigit():  # l'identifiant X contient l'heure de publication
        return datetime.fromtimestamp(((int(ident) >> 22) + 1288834974657) / 1000, timezone.utc)
    return None


def lire_fil(client, compte, reseau, maintenant, pause=1.5):
    """→ {id: (date, vues, likes, commentaires)}, toutes les pages jusqu'à AGE_MAX."""
    posts, curseur = {}, None
    for _ in range(PAGES_MAX):
        params = {"expand": "metrics", "limit": 50}
        if curseur:
            params["cursor"] = curseur
        for essai in range(6):
            try:
                corps = client._request("GET", f"/v1/social-account-feeds/{compte}", params=params)
                break
            except (PostForMeError, requests.RequestException) as exc:
                if essai == 5 or getattr(exc, "status", 500) not in (429, 500, 502, 503, 504, None):
                    raise
                time.sleep(pause * 10 * (essai + 1))
        lot = corps.get("data") or []
        dates = []
        for p in lot:
            d = date_post(reseau, p)
            dates.append(d)
            if p.get("platform_post_id"):
                posts[str(p["platform_post_id"])] = (d, *mesurer(reseau, p.get("metrics")))
        meta = corps.get("meta") or {}
        suivant = meta.get("cursor")
        connues = [d for d in dates if d]
        if (not lot or not suivant or suivant == curseur or meta.get("has_more") is False
                or (connues and max(connues) < maintenant - AGE_MAX)):
            break
        curseur = suivant
        time.sleep(pause)
    return posts


def ouvrir(chemin):
    db = sqlite3.connect(chemin)
    db.executescript("""
      CREATE TABLE IF NOT EXISTS posts (compte TEXT, post TEXT, vues INT, likes INT, commentaires INT, PRIMARY KEY (compte, post));
      CREATE TABLE IF NOT EXISTS comptes (compte TEXT PRIMARY KEY, debut TEXT, dernier TEXT);
      CREATE TABLE IF NOT EXISTS jours (compte TEXT, jour TEXT, vues INT, likes INT, commentaires INT, PRIMARY KEY (compte, jour));
      CREATE TABLE IF NOT EXISTS abonnes (compte TEXT, jour TEXT, n INT, PRIMARY KEY (compte, jour));
    """)
    return db


def jour_de(instant):
    """Le relevé de 8 h 45 raconte la veille."""
    return (instant - timedelta(hours=12)).date()


def enregistrer(db, compte, posts, maintenant):
    """Ajoute les gains depuis le relevé précédent. → True si des chiffres du jour existent."""
    ligne = db.execute("SELECT debut, dernier FROM comptes WHERE compte=?", (compte,)).fetchone()
    avant = {r[0]: r[1:] for r in db.execute("SELECT post, vues, likes, commentaires FROM posts WHERE compte=?", (compte,))}
    if ligne:
        debut, dernier = (datetime.fromisoformat(x) for x in ligne)
        gains = []
        for i in range(3):
            total, vu = 0, False
            for ident, p in posts.items():
                if p[1 + i] is None:
                    continue
                vu = True
                ancien = avant.get(ident)
                if ancien is not None and ancien[i] is not None:
                    total += max(0, p[1 + i] - ancien[i])
                elif ancien is None and p[0] and p[0] >= debut:
                    total += p[1 + i]  # publication parue depuis le début du suivi
            gains.append(total if vu else None)
        # Relevés manqués : le gain est réparti également sur les jours écoulés.
        fin = jour_de(maintenant)
        n = max(1, min((fin - jour_de(dernier)).days, 31))
        for k in range(n):
            part = [None if g is None else g // n + (1 if k < g % n else 0) for g in gains]
            db.execute("""INSERT INTO jours VALUES (?,?,?,?,?) ON CONFLICT(compte, jour) DO UPDATE SET
                vues = CASE WHEN excluded.vues IS NULL THEN vues ELSE COALESCE(vues,0)+excluded.vues END,
                likes = CASE WHEN excluded.likes IS NULL THEN likes ELSE COALESCE(likes,0)+excluded.likes END,
                commentaires = CASE WHEN excluded.commentaires IS NULL THEN commentaires
                               ELSE COALESCE(commentaires,0)+excluded.commentaires END""",
                       (compte, str(fin - timedelta(days=k)), *part))
    for ident, p in posts.items():
        db.execute("""INSERT INTO posts VALUES (?,?,?,?,?) ON CONFLICT(compte, post) DO UPDATE SET
            vues=COALESCE(excluded.vues, vues), likes=COALESCE(excluded.likes, likes),
            commentaires=COALESCE(excluded.commentaires, commentaires)""", (compte, ident, *p[1:]))
    t = maintenant.isoformat()
    db.execute("INSERT INTO comptes VALUES (?,?,?) ON CONFLICT(compte) DO UPDATE SET dernier=excluded.dernier", (compte, t, t))
    return bool(ligne)


def fenetre(valeurs, fin, n, i):
    """[somme des n jours finissant à `fin`, somme des n jours d'avant] ; None si un jour manque."""
    def somme(depart):
        v = [valeurs.get(str(depart - timedelta(days=k)), (None,) * 3)[i] for k in range(n)]
        return None if any(x is None for x in v) else sum(v)
    return [somme(fin), somme(fin - timedelta(days=n))]


def bilan(db, compte, fin, historique=()):
    """Résumé d'un compte. `historique` : jours connus d'une autre source, avant le début du suivi."""
    valeurs = {h["jour"]: (h.get("vues"), h.get("likes"), h.get("commentaires")) for h in historique}
    valeurs.update({r[0]: r[1:] for r in db.execute("SELECT jour, vues, likes, commentaires FROM jours WHERE compte=?", (compte,))})
    s = {m: {c: fenetre(valeurs, fin, n, i) for c, n in (("h24", 1), ("j7", 7), ("j30", 30))} for i, m in enumerate(MESURES)}
    s["courbe"] = [valeurs.get(str(fin - timedelta(days=k)), (None,) * 3)[0] for k in range(29, -1, -1)]
    ab = db.execute("SELECT jour, n FROM abonnes WHERE compte=? ORDER BY jour DESC", (compte,)).fetchall()
    s["abonnes"] = ab[0][1] if ab else None
    s["abonnesLe"] = ab[0][0] if ab else None
    s["abonnes7"] = None
    if ab:
        cible = str(date.fromisoformat(ab[0][0]) - timedelta(days=7))
        anciens = [n for j, n in ab if j <= cible]
        s["abonnes7"] = ab[0][1] - anciens[0] if anciens else None
    return s


def lire_json(url, defaut):
    try:
        r = requests.get(url, timeout=30, headers={"User-Agent": "Echo-UDR/1.0"})
        return r.json() if r.status_code == 200 else defaut
    except (requests.RequestException, ValueError):
        return defaut


def main(argv):
    if argv not in ([], ["--essai"]):
        sys.exit(__doc__)
    essai = bool(argv)
    s = load_settings()
    client = PostForMeClient(requests.Session(), s.pfm_base_url, s.pfm_api_key, s.pfm_auth_via_proxy)
    maintenant = datetime.now(timezone.utc)
    dossier = Path(os.environ.get("ECHO_DATA_DIR") or s.data_dir)
    if not essai:
        dossier.mkdir(parents=True, exist_ok=True)
    db = ouvrir(":memory:" if essai else dossier / "reseaux.sqlite")
    fin, erreurs = jour_de(maintenant), {}
    for cle, (nom, reseau) in COMPTES.items():
        ident = s.pfm_accounts.get(cle)
        try:
            if not ident:
                raise RuntimeError("compte absent des variables du service")
            posts = lire_fil(client, ident, reseau, maintenant)
            if posts and all(p[1] is None and p[2] is None for p in posts.values()):
                raise RuntimeError("le réseau ne transmet aucun chiffre")
            if not posts:
                raise RuntimeError("fil vide")
            with db:
                enregistrer(db, cle, posts, maintenant)
            totaux = [sum(p[i] or 0 for p in posts.values()) for i in (1, 2, 3)]
            print(f"{reseau} {nom} : {len(posts)} publications, cumul {totaux[0]} vues, {totaux[1]} likes, {totaux[2]} commentaires")
        except Exception as exc:  # un compte en panne n'arrête pas les autres
            erreurs[cle] = s.redact(str(exc))[:120]
            print(f"{reseau} {nom} : ERREUR {erreurs[cle]}")
    x = lire_json("https://api.fxtwitter.com/undernierre", {}).get("user", {}).get("followers")
    releves = lire_json(DONNEES + "abonnes.json", [])
    if isinstance(x, int):
        releves = [*releves, {"compte": "x", "jour": str(maintenant.date()), "n": x}]
    with db:
        for a in releves:
            db.execute("INSERT OR REPLACE INTO abonnes VALUES (?,?,?)", (a["compte"], a["jour"], a["n"]))
    historique = lire_json(DONNEES + "youtube-historique.json", [])
    corps = {"jour": str(fin), "comptes": [
        {"cle": c, "nom": n, "reseau": r, "erreur": erreurs.get(c), **bilan(db, c, fin, historique if c == "youtube" else ())}
        for c, (n, r) in COMPTES.items()]}
    if essai:
        print("ESSAI : rien n'est enregistré ni envoyé.")
        return 0
    cle_envoi = os.environ.get("ECHO_STATS_CLE", "").strip()
    if not cle_envoi:
        print("ECHO_STATS_CLE absente : relevé enregistré, pas envoyé.")
        return 1
    r = requests.post(os.environ.get("ECHO_STATS_URL") or URL, json=corps, timeout=60,
                      headers={"Authorization": f"Bearer {cle_envoi}", "User-Agent": "Echo-UDR/1.0"})
    print("Envoi à la page :", r.status_code, "" if r.ok else r.text[:200])
    return 0 if r.ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
