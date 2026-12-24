#!/usr/bin/env python3
"""Écho : contrôle des publications et renvoi à l'identique de celles qui ont échoué.

À lancer depuis un clone (accès push) de la branche « envoi ».

  python3 .github/scripts/echo.py controle [--heures 26]
      Trouve les packs dont l'heure de publication est passée depuis moins de N heures,
      demande leur suivi au service et écrit le bilan (JSON) dans /tmp/echo-bilan.json.
  python3 .github/scripts/echo.py renvoi <id du pack> [--essai]
      Renvoie seulement les réseaux classés « echec » dans ce bilan, même texte et même vidéo,
      sous l'id « <id>_relance », programmé 12 minutes plus tard. --essai : ne pousse rien.

Garde-fous : un seul renvoi par pack ; jamais de renvoi si le contrôle date de plus d'une heure,
si le compte est à reconnecter, si l'échec est incertain (TikTok « à vérifier », délai dépassé,
suivi impossible), si le quota YouTube est atteint, ou si le pack a plus de 26 heures.
"""
import argparse, glob, json, os, re, shutil, subprocess, sys, time
from datetime import datetime, timedelta, timezone

BILAN = "/tmp/echo-bilan.json"
CLES = {"Facebook": "facebook", "Instagram": "instagram", "YouTube": "youtube",
        "YouTube Shorts": "youtube_shorts", "TikTok": "tiktok", "LinkedIn": "linkedin", "X": "x",
        "Repère Funéraire (fil)": "facebook_repere", "Repère Funéraire (Reel)": "facebook_repere_reel"}
utc = lambda: datetime.now(timezone.utc)


def git(*a, check=True, texte=True):
    r = subprocess.run(["git", *a], capture_output=True, text=texte)
    if check and r.returncode:
        sys.exit(f"git {' '.join(a[:2])} : {r.stderr if texte else r.stderr.decode()}")
    return r.stdout


def synchroniser():
    git("fetch", "-q", "origin", "envoi")
    git("checkout", "-q", "-f", "-B", "envoi", "origin/envoi")


def deposer(message):
    """Pousse pack/ et renvoie le texte du rapport déposé en retour."""
    git("add", "-A", "pack")
    git("commit", "-qm", message)
    tete = git("rev-parse", "HEAD").strip()
    git("push", "-q", "origin", "HEAD:envoi")
    for _ in range(75):
        time.sleep(8)
        git("fetch", "-q", "origin", "envoi")
        neufs = git("diff", "--name-only", "--diff-filter=A", tete, "origin/envoi", "--", "rapports").split()
        if neufs:
            synchroniser()
            return open(sorted(neufs)[0], encoding="utf-8").read()
    return ""


def lire(texte):
    """Rapport → {clé réseau: (statut, message, date, lien)}"""
    texte = texte.split("RESULTAT_JSON_DEBUT")[0]
    sortie = {}
    for bloc in re.split(r"^■ ", texte, flags=re.M)[1:]:
        tete, _, reste = bloc.partition("\n")
        nom, _, statut = tete.rpartition(" : ")
        if nom not in CLES:
            continue
        date = re.search(r"^    date : (\S+)", reste, re.M)
        lien = re.search(r"^    post : (\S+)", reste, re.M)
        message = reste.strip().split("\n")[0].strip()
        api = re.search(r"réponse de l'API : (.*)", reste)
        sortie[CLES[nom]] = (statut.strip(), message + (" " + api.group(1) if api else ""),
                             date and date.group(1), lien and lien.group(1))
    return sortie


def classer(statut, message):
    m = message.lower()
    if statut == "PUBLIÉ":
        return "publie"
    if statut in ("PROGRAMMÉ", "EN COURS"):
        return "en_attente"
    if statut != "EN ERREUR":
        return "a_verifier"
    if "reconnect" in m or "access token" in m or "session has been invalidated" in m:
        return "compte_a_reconnecter"
    if "suivi impossible" in m:
        return "suivi_impossible"
    if "quota" in m:
        return "quota"
    if "timeout" in m or "timed out" in m or "processing" in m or "duplicate" in m:
        return "a_verifier"
    return "echec"


def programmes():
    """{pack: {réseau: date}} d'après les rapports de dépôt."""
    packs = {}
    for f in sorted(glob.glob("rapports/*.txt")):
        t = open(f, encoding="utf-8").read()
        m = re.search(r"^\[UDR publication\] (\S+) — live — dépôt", t, re.M)
        if not m:
            continue
        for cle, (statut, _, date, _) in lire(t).items():
            if statut in ("PROGRAMMÉ", "DÉJÀ ENVOYÉ") and date:
                packs.setdefault(m.group(1), {})[cle] = date
    return packs


def controle(heures):
    synchroniser()
    fin, debut = utc() - timedelta(minutes=4), utc() - timedelta(hours=heures)
    packs = {p: d for p, d in programmes().items()
             if any(debut <= datetime.fromisoformat(x) <= fin for x in d.values())}
    bilan = {"controle_le": utc().isoformat(), "packs": {}}
    for i, (pack, dates) in enumerate(sorted(packs.items(), key=lambda x: min(x[1].values()))):
        vus = {}
        for essai in range(4):
            if i or essai:
                time.sleep(150)  # Post For Me limite le nombre de lectures par minute
            shutil.rmtree("pack", ignore_errors=True); os.makedirs("pack")
            # Le rapport revient sans pack/ : chaque suivi est un nouveau commit.
            open("pack/suivi.txt", "w").write(pack + "\n")
            for cle, (statut, message, _, lien) in lire(deposer(f"Suivi {pack} (Écho)")).items():
                etat = classer(statut, message)
                if vus.get(cle, {}).get("etat") != "publie":
                    vus[cle] = {"etat": etat, "message": message[:300], "lien": lien}
            if vus and not any(v["etat"] in ("suivi_impossible", "en_attente") for v in vus.values()):
                break
        for cle in dates:
            vus.setdefault(cle, {"etat": "suivi_impossible", "message": "aucune réponse", "lien": None})
        bilan["packs"][pack] = {"publication": min(dates.values()), "reseaux": vus}
        json.dump(bilan, open(BILAN, "w"), ensure_ascii=False, indent=1)
    json.dump(bilan, open(BILAN, "w"), ensure_ascii=False, indent=1)
    print(json.dumps(bilan, ensure_ascii=False, indent=1))


def renvoi(pack, essai):
    if not essai:
        synchroniser()
    bilan = json.load(open(BILAN))
    if utc() - datetime.fromisoformat(bilan["controle_le"]) > timedelta(hours=1):
        sys.exit("Refusé : contrôle trop ancien, relancer « controle ».")
    info = bilan["packs"].get(pack) or sys.exit("Refusé : pack absent du bilan.")
    if utc() - datetime.fromisoformat(info["publication"]) > timedelta(hours=26):
        sys.exit("Refusé : publication de plus de 26 heures.")
    if pack.endswith("_relance") or f"{pack}_relance" in "".join(
            git("log", "origin/envoi", "--format=%s")):
        sys.exit("Refusé : ce pack a déjà été renvoyé une fois.")
    cibles = [c for c, v in info["reseaux"].items() if v["etat"] == "echec"]
    if not cibles:
        sys.exit("Rien à renvoyer : aucun échec certain.")
    # Contenu d'origine : dernier commit d'envoi de ce pack qui contient les réseaux visés.
    source = None
    for h in git("log", "origin/envoi", "--format=%H", "--", "pack/posts.json").split():
        brut = git("show", f"{h}:pack/posts.json", check=False)
        if f'"{pack}"' not in brut:
            continue
        d = json.loads(brut)
        if d["id"] == pack and all(c in d["posts"] for c in cibles):
            source = (h, d)
            break
    if not source:
        sys.exit("Refusé : contenu d'origine introuvable.")
    h, d = source
    quand = (utc() + timedelta(minutes=12)).replace(microsecond=0).isoformat()
    d.update(id=f"{pack}_relance", notes="Renvoi à l'identique par Écho après un échec.")
    d["publish"] = {"mode": "live", "schedule": quand, "linkedin_schedule": quand}
    d["posts"] = {c: d["posts"][c] for c in cibles}
    dossier = "/tmp/echo-essai/pack" if essai else "pack"
    shutil.rmtree(dossier, ignore_errors=True); os.makedirs(dossier)
    for nom in sorted({d["media"][p["media"]] for p in d["posts"].values()}):
        open(f"{dossier}/{nom}", "wb").write(git("show", f"{h}:pack/{nom}", texte=False))
    json.dump(d, open(f"{dossier}/posts.json", "w"), ensure_ascii=False, indent=2)
    if essai:
        print("Essai, rien n'est envoyé :", cibles, os.listdir(dossier)); return
    r = lire(deposer(f"Pack {d['id']} — renvoi à l'identique par Écho"))
    print(json.dumps({c: r.get(c, ("AUCUNE RÉPONSE", "", None, None))[:3] for c in cibles},
                     ensure_ascii=False, indent=1))


if __name__ == "__main__":
    a = argparse.ArgumentParser(); s = a.add_subparsers(dest="c", required=True)
    x = s.add_parser("controle"); x.add_argument("--heures", type=int, default=26)
    y = s.add_parser("renvoi"); y.add_argument("pack"); y.add_argument("--essai", action="store_true")
    o = a.parse_args()
    controle(o.heures) if o.c == "controle" else renvoi(o.pack, o.essai)
