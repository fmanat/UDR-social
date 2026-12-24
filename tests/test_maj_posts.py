import importlib.util
from pathlib import Path

import pytest

from udr_publish.journal import Journal
from udr_publish.postforme import ApiPost, PostForMeError

spec = importlib.util.spec_from_file_location("maj", Path(__file__).parent.parent / "scripts" / "maj_posts.py")
maj = importlib.util.module_from_spec(spec)
spec.loader.exec_module(maj)

E = {"pack": "P1", "network": "youtube", "pfm_post_id": "sp_1", "scheduled_at": "2030-01-01T08:00:00+00:00",
     "media_url": "https://res.cloudinary.com/x/v.mp4", "title": "T", "text": "nouveau", "tags": ["a"],
     "thumbnail_ms": 27000}


class Faux:
    def __init__(self, status="scheduled", mode="ok"):
        self.posts = {"sp_1": {"id": "sp_1", "status": status, "scheduled_at": "2030-01-01T08:00:00Z",
                               "external_id": "P1:youtube", "caption": "ancien"}}
        self.mode, self.puts, self.creations = mode, [], 0

    def _p(self, r):
        return ApiPost(r["id"], r["status"], r["scheduled_at"], r["external_id"], r)

    def get_post(self, i):
        if i not in self.posts:
            raise PostForMeError("absent", 404)
        return self._p(self.posts[i])

    def find_by_external_id(self, ext):
        return [self._p(r) for r in self.posts.values() if r["external_id"] == ext]

    def update_post(self, i, body):
        self.puts.append(body)
        if self.mode == "perdu":
            del self.posts[i]
            raise PostForMeError("coupure", 502)
        if self.mode == "refus":
            raise PostForMeError("refus", 400)
        self.posts[i].update(caption=body["caption"])
        return self._p(self.posts[i])

    def create_post(self, body):
        self.creations += 1
        self.posts["sp_2"] = {"id": "sp_2", "status": "scheduled", "scheduled_at": body["scheduled_at"],
                              "external_id": body["external_id"], "caption": body["caption"]}
        return self._p(self.posts["sp_2"])


@pytest.fixture
def lancer(tmp_path, monkeypatch):
    monkeypatch.setattr(maj, "_LIENS", {"https://ok.fr/": True, "https://absente.fr/": False})
    journal = Journal(tmp_path / "j.jsonl", tmp_path / "l")
    return journal, tmp_path / "s.jsonl", lambda c, modifier=True, e=E: maj.corriger(
        c, journal, tmp_path / "s.jsonl", e, "spc_y", modifier, attente=0)


def test_corrige_puis_saute(lancer):
    journal, sauvegarde, f = lancer
    c = Faux()
    assert f(c, False) == "à corriger" and not c.puts
    assert f(c) == "corrigé" and "ancien" in sauvegarde.read_text()
    b = c.puts[0]
    assert b["media"] == [{"url": E["media_url"], "thumbnail_timestamp_ms": 27000}]
    conf = b["account_configurations"][0]["configuration"]
    assert conf["tags"] == ["a"] and conf["title"] == "T" and conf["privacy_status"] == "public"
    assert b["scheduled_at"] == E["scheduled_at"] and b["isDraft"] is False
    assert f(c) == "déjà fait" and len(c.puts) == 1


def test_post_perdu_est_recree_une_fois_et_journalise(lancer):
    journal, _, f = lancer
    c = Faux(mode="perdu")
    assert f(c) == "corrigé" and c.creations == 1
    assert journal.network_state("P1")["youtube"]["pfm_post_id"] == "sp_2"


def test_refus_laisse_le_post_intact(lancer):
    c = Faux(mode="refus")
    with pytest.raises(RuntimeError):
        lancer[2](c)
    assert c.posts["sp_1"]["caption"] == "ancien" and c.creations == 0


def test_ne_touche_ni_publie_ni_date_changee(lancer):
    f = lancer[2]
    assert f(Faux(status="processed")).startswith("sauté")
    assert f(Faux(), e={**E, "scheduled_at": "2030-02-01T08:00:00+00:00"}).startswith("sauté")


def test_lien_absent_laisse_le_post_intact(lancer):
    c = Faux()
    r = lancer[2](c, e={**E, "text": "voir https://absente.fr/"})
    assert r.startswith("sauté : page pas en ligne") and not c.puts
    assert lancer[2](c, e={**E, "text": "voir https://ok.fr/"}) == "corrigé"


@pytest.mark.parametrize("reseau,attendu", [
    ("facebook", {"placement": "timeline"}), ("facebook_repere", {"placement": "timeline"}),
    ("facebook_repere_reel", {"placement": "reels"}), ("linkedin", None), ("x", None)])
def test_reglages_par_reseau(reseau, attendu):
    b = maj.corps({"pack": "P", "network": reseau, "media_url": "u", "text": "t", "scheduled_at": "d"}, "spc")
    assert b.get("account_configurations") == (
        attendu and [{"social_account_id": "spc", "configuration": attendu}]) and "thumbnail_timestamp_ms" not in b["media"][0]
