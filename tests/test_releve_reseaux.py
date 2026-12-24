import importlib.util
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location("releve", Path(__file__).parent.parent / "scripts" / "releve_reseaux.py")
r = importlib.util.module_from_spec(spec)
spec.loader.exec_module(r)
T = datetime(2026, 12, 25, 7, 45, tzinfo=timezone.utc)
VIEUX = T - timedelta(days=5)


@pytest.mark.parametrize("reseau,m,attendu", [
    ("Facebook", {"media_views": 9, "video_views": 4, "reactions_total": 2, "comments": 1}, (9, 2, 1)),
    ("TikTok", {"view_count": 7, "like_count": 0, "comment_count": 3}, (7, 0, 3)),
    ("X", {"public_metrics": {"impression_count": 5, "like_count": 1, "reply_count": 0}}, (5, 1, 0)),
    ("LinkedIn", {"impressionCount": 8, "likeCount": 1}, (8, 1, None)),
    ("YouTube", {"views": 6, "likes": 2, "comments": 0}, (6, 2, 0)),
    ("Instagram", None, (None, None, None))])
def test_mesurer(reseau, m, attendu):
    assert r.mesurer(reseau, m) == attendu


def test_date_x_depuis_identifiant():
    assert r.date_post("X", {"platform_post_id": "1212092628029698048"}).year == 2019


def test_gains_nouveau_post_vieux_post_et_baisse():
    db = r.ouvrir(":memory:")
    assert r.enregistrer(db, "c", {"a": (VIEUX, 100, 5, 0), "b": (VIEUX, 50, 1, 0)}, T) is False
    j2 = T + timedelta(days=1)
    r.enregistrer(db, "c", {"a": (VIEUX, 130, 6, 2), "b": (VIEUX, 40, 1, 0), "neuf": (T + timedelta(hours=1), 20, 3, 1),
                            "ancien_jamais_vu": (VIEUX, 999, 9, 9)}, j2)
    assert db.execute("SELECT * FROM jours").fetchall() == [("c", "2026-12-25", 50, 4, 3)]


def test_deux_passages_le_meme_jour_et_jours_manques():
    db = r.ouvrir(":memory:")
    r.enregistrer(db, "c", {"a": (VIEUX, 0, 0, None)}, T)
    r.enregistrer(db, "c", {"a": (VIEUX, 10, 0, None)}, T + timedelta(days=1))
    r.enregistrer(db, "c", {"a": (VIEUX, 13, 0, None)}, T + timedelta(days=1, minutes=5))
    r.enregistrer(db, "c", {"a": (VIEUX, 20, 0, None)}, T + timedelta(days=4))
    assert dict(db.execute("SELECT jour, vues FROM jours")) == {
        "2026-12-25": 13, "2026-12-26": 2, "2026-12-27": 2, "2026-12-28": 3}
    assert db.execute("SELECT max(commentaires) FROM jours").fetchone() == (None,)


def test_bilan_jour_manquant_reste_absent():
    db = r.ouvrir(":memory:")
    fin = date(2026, 12, 28)
    h = [{"jour": str(fin - timedelta(days=k)), "vues": 10, "likes": 1, "commentaires": 0} for k in range(14)]
    b = r.bilan(db, "youtube", fin, h)
    assert b["vues"] == {"h24": [10, 10], "j7": [70, 70], "j30": [None, None]}
    assert r.bilan(db, "youtube", fin, h[:3] + h[4:])["vues"]["j7"] == [None, 70]
    db.executemany("INSERT INTO abonnes VALUES ('youtube',?,?)", [("2026-12-20", 100), ("2026-12-28", 130)])
    b = r.bilan(db, "youtube", fin, h)
    assert (b["abonnes"], b["abonnes7"]) == (130, 30) and len(b["courbe"]) == 30


def test_pagination_s_arrete_aux_vieux_posts():
    class C:
        n = 0

        def _request(self, *a, params=None, **k):
            C.n += 1
            d = (T - timedelta(days=60 * C.n)).isoformat()
            return {"data": [{"platform_post_id": str(C.n), "posted_at": d, "metrics": {"views": 1}}],
                    "meta": {"cursor": str(C.n), "has_more": True}}
    assert len(r.lire_fil(C(), "spc", "YouTube", T, pause=0)) == 2
