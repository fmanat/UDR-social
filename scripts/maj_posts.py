#!/usr/bin/env python3
"""Corrige des posts DÉJÀ PROGRAMMÉS chez Post For Me, tous réseaux (texte ; YouTube : mots-clés, miniature).

Même vidéo, même titre, même date, même compte. Un texte dont le lien ne répond pas (page pas encore
en ligne) n'est pas posé : le post garde son texte d'origine. À lancer là où vivent les variables du
service de publication (serveur Contabo), avec le même PUBLISH_DATA_DIR.

  python scripts/maj_posts.py <fichier.json>            contrôle seul, rien n'est modifié
  python scripts/maj_posts.py <fichier.json> --un       corrige UN post : le plus lointain
  python scripts/maj_posts.py <fichier.json> --tout     corrige tous les autres

Relançable : un post déjà corrigé est sauté. Avant chaque modification, l'état d'origine est
sauvegardé dans PUBLISH_DATA_DIR/maj-posts-sauvegarde.jsonl. Arrêt après 3 erreurs de suite.
"""
import json
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from udr_publish.journal import Journal  # noqa: E402
from udr_publish.networks import BY_KEY, account_configuration  # noqa: E402
from udr_publish.postforme import PostForMeClient, PostForMeError  # noqa: E402
from udr_publish.settings import load_settings  # noqa: E402

PAUSE = 4.0


def appel(fn, *args, attente=30.0):
    """Lecture : réessaie si Post For Me limite le débit ou ne répond pas."""
    for essai in range(6):
        try:
            return fn(*args)
        except PostForMeError as exc:
            if exc.status not in (429, 500, 502, 503, 504) or essai == 5:
                raise
        except requests.RequestException:
            if essai == 5:
                raise
        time.sleep(attente * (essai + 1))


def meme_date(a, b):
    lire = lambda v: datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    return lire(a) == lire(b)


_LIENS = {}


def lien_mort(texte, session=requests):
    """Premier lien https du texte qui ne répond pas 200 (réponse gardée en mémoire), sinon None."""
    for url in re.findall(r"https://\S+", texte):
        if url not in _LIENS:
            try:
                _LIENS[url] = session.get(url, timeout=30, allow_redirects=False).status_code == 200
            except requests.RequestException:
                return url
        if not _LIENS[url]:
            return url
    return None


def corps(entree, compte):
    media = {"url": entree["media_url"]}
    if entree.get("thumbnail_ms") is not None:
        media["thumbnail_timestamp_ms"] = entree["thumbnail_ms"]
    reglages = account_configuration(BY_KEY[entree["network"]], entree)
    payload = {
        "caption": entree["text"], "social_accounts": [compte], "media": [media],
        "external_id": f"{entree['pack']}:{entree['network']}", "isDraft": False,
        "scheduled_at": entree["scheduled_at"],
    }
    if reglages:
        payload["account_configurations"] = [{"social_account_id": compte, "configuration": reglages}]
    return payload


def corriger(client, journal, sauvegarde, entree, compte, modifier, attente=30.0):
    """→ 'corrigé', 'déjà fait', 'à corriger' ou 'sauté : raison'. Lève en cas d'échec."""
    ext = f"{entree['pack']}:{entree['network']}"
    try:
        post = appel(client.get_post, entree["pfm_post_id"], attente=attente)
    except PostForMeError as exc:
        if exc.status == 404:
            return "sauté : post introuvable"
        raise
    if post.external_id != ext:
        return "sauté : ce n'est pas le post attendu"
    if post.raw.get("caption") == entree["text"]:
        return "déjà fait"
    if post.status != "scheduled":
        return f"sauté : statut {post.status}"
    if not meme_date(post.scheduled_at, entree["scheduled_at"]):
        return "sauté : date changée depuis la préparation"
    quand = datetime.fromisoformat(entree["scheduled_at"])
    if quand < datetime.now(timezone.utc) + timedelta(hours=1):
        return "sauté : publication dans moins d'une heure"
    mort = lien_mort(entree["text"])
    if mort:
        return f"sauté : page pas en ligne ({mort})"
    if not modifier:
        return "à corriger"

    with sauvegarde.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"ext": ext, "post": post.raw}, ensure_ascii=False) + "\n")
    payload = corps(entree, compte)
    try:
        client.update_post(post.id, payload)
    except (PostForMeError, requests.RequestException):
        pass  # issue inconnue : c'est la relecture ci-dessous qui tranche
    # Post For Me supprime puis recrée le post : on vérifie qu'il existe encore, une seule fois.
    time.sleep(min(attente, 3))
    trouves = appel(client.find_by_external_id, ext, attente=attente)
    if not trouves:
        nouveau = client.create_post(payload)
    elif len(trouves) > 1:
        raise RuntimeError(f"{ext} : {len(trouves)} posts trouvés, à vérifier à la main")
    else:
        nouveau = trouves[0]
    nouveau = appel(client.get_post, nouveau.id, attente=attente)
    if (nouveau.raw.get("caption") != entree["text"] or nouveau.status != "scheduled"
            or not meme_date(nouveau.scheduled_at, entree["scheduled_at"])):
        raise RuntimeError(f"{ext} : modification non confirmée (statut {nouveau.status})")
    journal.append(entree["pack"], "post", network=entree["network"], action="maj_texte", mode="live",
                   pfm_post_id=nouveau.id, status=nouveau.status, scheduled_at=nouveau.scheduled_at,
                   external_id=ext, payload_hash=None, media_url=entree["media_url"])
    return "corrigé"


def main(argv):
    if not argv or len(argv) > 2 or (len(argv) == 2 and argv[1] not in ("--un", "--tout")):
        sys.exit(__doc__)
    entrees = json.loads(Path(argv[0]).read_text(encoding="utf-8"))
    mode = argv[1] if len(argv) == 2 else ""
    s = load_settings()
    if mode and not s.allow_live:
        sys.exit("Refusé : ce serveur n'autorise pas la publication réelle (PUBLISH_ALLOW_LIVE).")
    comptes = {n: s.pfm_accounts.get(BY_KEY[n].account_key) for n in {e["network"] for e in entrees}}
    if not all(comptes.values()):
        sys.exit("Compte absent des variables du service : " + ", ".join(n for n, c in comptes.items() if not c))
    client = PostForMeClient(requests.Session(), s.pfm_base_url, s.pfm_api_key, s.pfm_auth_via_proxy)
    journal = Journal(s.journal_path, s.locks_dir)
    if mode == "--un":
        entrees = [max(entrees, key=lambda e: (e["scheduled_at"], e["network"] == "youtube"))]
    entrees = sorted(entrees, key=lambda e: e["scheduled_at"])  # les plus proches d'abord
    bilan, erreurs_suite = {}, 0
    for i, e in enumerate(entrees, 1):
        try:
            r, erreurs_suite = corriger(client, journal, s.data_dir / "maj-posts-sauvegarde.jsonl",
                                        e, comptes[e["network"]], bool(mode)), 0
        except Exception as exc:  # un post en échec n'empêche pas les suivants
            r, erreurs_suite = "ERREUR : " + s.redact(str(exc))[:300], erreurs_suite + 1
        bilan[r.split(" :")[0]] = bilan.get(r.split(" :")[0], 0) + 1
        print(f"{i}/{len(entrees)} {e['scheduled_at'][:10]} {e['pack']}:{e['network']} → {r}", flush=True)
        if erreurs_suite == 3:
            print("ARRÊT : 3 erreurs de suite.")
            break
        time.sleep(PAUSE)
    print("BILAN", json.dumps(bilan, ensure_ascii=False))
    return 1 if "ERREUR" in bilan else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
