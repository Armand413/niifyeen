"""Connexion des opérateurs, journal d'audit et encadrement des cibles (motif, durée, validation à deux)."""
import io
import time
import unittest
from unittest import mock

import numpy as np
try:
    from fastapi.testclient import TestClient
except (ImportError, RuntimeError) as exc:
    raise unittest.SkipTest(f"client de test indisponible ({exc})")

import tests  # noqa: F401
from tests.fakes import FakeCamera
from backend.app import auth, config, main
from backend.app.db import (AuditEntry, Camera, Detection, EmbeddingRef, Event, Operator, Participant, SessionLocal,
                            Setting, TargetMove, init_db)
from backend.app.targets import TargetRegistry, ExpiryWorker

MOTIF = "Recherche d'un enfant perdu signalé par sa mère"
PASSWORD = "Ouaga-2026-sur"


def png_bytes(value=0):
    import cv2
    ok, buf = cv2.imencode(".png", np.full((8, 8, 3), value, dtype=np.uint8))
    return buf.tobytes()


def embedding_from_pixel(img):
    v = np.zeros(512, dtype=np.float32)
    v[int(img[0, 0, 0])] = 1.0
    return v


class PasswordTests(unittest.TestCase):
    def test_hash_is_salted_and_verifiable(self):
        a, b = auth.hash_password("motdepasse-long"), auth.hash_password("motdepasse-long")
        self.assertNotEqual(a, b)
        self.assertNotIn("motdepasse-long", a)
        self.assertTrue(auth.verify_password("motdepasse-long", a))
        self.assertFalse(auth.verify_password("motdepasse-lonG", a))
        self.assertFalse(auth.verify_password("x", "n'importe quoi"))

    def test_weak_passwords_and_bad_usernames_are_refused(self):
        with self.assertRaises(auth.AuthError):
            auth.check_password_strength("court")
        with self.assertRaises(auth.AuthError):
            auth.check_password_strength("faisal-2026-secret", "faisal")
        for bad in ("ab", "Avec espace", "é" * 5, "x" * 40):
            with self.subTest(bad=bad), self.assertRaises(auth.AuthError):
                auth.normalize_username(bad)


class RegistryGovernanceTests(unittest.TestCase):
    def test_pending_target_is_not_sent_to_cameras_until_validated_by_someone_else(self):
        reg = TargetRegistry()
        t = reg.add(np.ones(4, dtype=np.float32), created_by="faisal", motif=MOTIF, pending=True)
        self.assertEqual(reg.for_cameras(), [])
        with self.assertRaises(Exception):
            reg.validate(t.id, "faisal")
        reg.validate(t.id, "awa")
        self.assertEqual([c["id"] for c in reg.for_cameras()], [t.id])
        self.assertEqual(t.validated_by, "awa")

    def test_expired_targets_are_removed_and_reported(self):
        reg = TargetRegistry()
        reg.add(np.array([1, 0], dtype=np.float32), expires_at=100.0)
        keep = reg.add(np.array([0, 1], dtype=np.float32), expires_at=10_000.0)
        seen = []
        worker = ExpiryWorker(reg, seen.extend)
        self.assertEqual([t.label for t in worker.step(now=200.0)], ["Cible 1"])
        self.assertEqual([t.id for t in reg.items()], [keep.id])
        self.assertEqual(len(seen), 1)
        self.assertEqual(worker.step(now=300.0), [])


class AuthApiTests(unittest.TestCase):
    def setUp(self):
        init_db()
        s = SessionLocal()
        for model in (Detection, TargetMove, Event, EmbeddingRef, Participant, Camera, Setting, Operator, AuditEntry):
            s.query(model).delete()
        s.commit()
        s.close()
        auth.SESSIONS.clear()
        auth.LIMITER.clear()
        cams = [{"id": "entre", "source": 0}]
        patches = [mock.patch.object(main, "PersonPipeline", FakeCamera),
                   mock.patch.object(config, "load_cameras", return_value=cams),
                   mock.patch.object(main, "_face_embedding", embedding_from_pixel),
                   mock.patch.object(config, "AUTH_ENABLED", True)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.client = TestClient(main.app)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)

    # ---- outils -----------------------------------------------------------------
    def setup_admin(self, username="faisal"):
        r = self.client.post("/api/auth/setup", json={"username": username, "password": PASSWORD})
        self.assertEqual(r.status_code, 201, r.text)
        return r

    def make_operator(self, username, role="operateur"):
        r = self.client.post("/api/operators", json={"username": username, "password": PASSWORD, "role": role})
        self.assertEqual(r.status_code, 201, r.text)
        return r.json()

    def login(self, username, password=PASSWORD):
        self.client.cookies.clear()
        return self.client.post("/api/auth/login", json={"username": username, "password": password})

    def photo_target(self, value=0, motif=MOTIF, **extra):
        files = [("photos", ("t.png", io.BytesIO(png_bytes(value)), "image/png"))]
        return self.client.post("/search/by-image", files=files, data={"motif": motif, **extra})

    def audit_actions(self):
        s = SessionLocal()
        try:
            return [(e.operator, e.action) for e in s.query(AuditEntry).order_by(AuditEntry.id).all()]
        finally:
            s.close()

    # ---- accès sans connexion -------------------------------------------------------
    def test_everything_requires_a_session(self):
        page = self.client.get("/supervision", headers={"accept": "text/html"}, follow_redirects=False)
        self.assertEqual(page.status_code, 303)
        self.assertTrue(page.headers["location"].startswith("/login"))
        for method, path in (("GET", "/targets"), ("GET", "/api/people"), ("POST", "/target/clear"),
                             ("GET", "/api/audit"), ("GET", "/video/entre")):
            with self.subTest(path=path):
                self.assertEqual(self.client.request(method, path).status_code, 401)
        self.assertEqual(self.client.get("/login").status_code, 200)
        self.assertEqual(self.client.get("/static/app.css").status_code, 200)
        with self.assertRaises(Exception):
            with self.client.websocket_connect("/ws/live") as ws:
                ws.receive_json()

    def test_status_reports_first_setup(self):
        self.assertTrue(self.client.get("/api/auth/status").json()["needs_setup"])
        self.setup_admin()
        status = self.client.get("/api/auth/status").json()
        self.assertFalse(status["needs_setup"])
        self.assertEqual(status["operator"], {"username": "faisal", "role": "admin"})

    def test_setup_only_works_once(self):
        self.setup_admin()
        r = self.client.post("/api/auth/setup", json={"username": "intrus", "password": PASSWORD})
        self.assertEqual(r.status_code, 409)

    def test_login_logout_and_cookie_flags(self):
        self.setup_admin()
        r = self.login("faisal")
        self.assertEqual(r.status_code, 200)
        cookie = r.headers["set-cookie"].lower()
        self.assertIn("httponly", cookie)
        self.assertIn("samesite=strict", cookie)
        self.assertEqual(self.client.get("/targets").status_code, 200)
        with self.client.websocket_connect("/ws/live") as ws:
            self.assertIn("targets", ws.receive_json())
        self.client.post("/api/auth/logout")
        self.assertEqual(self.client.get("/targets").status_code, 401)
        self.assertIn(("faisal", "deconnexion"), self.audit_actions())

    def test_wrong_password_then_lockout(self):
        self.setup_admin()
        for _ in range(config.LOGIN_MAX_FAILURES):
            self.assertEqual(self.login("faisal", "mauvais-mot-de-passe").status_code, 401)
        self.assertEqual(self.login("faisal").status_code, 429)       # même le bon mot de passe est bloqué
        self.assertIn(("faisal", "connexion.bloquee"), self.audit_actions())
        self.assertEqual(self.login("inconnu", "x" * 12).status_code, 401)   # les autres comptes ne sont pas bloqués

    def test_one_address_trying_many_accounts_is_blocked(self):
        self.setup_admin()
        for i in range(config.LOGIN_MAX_FAILURES * 4):
            self.login(f"compte{i}", "mauvais-mot-de-passe")
        self.assertEqual(self.login("faisal").status_code, 429)

    def test_local_address_is_never_blocked_as_a_whole(self):
        s = SessionLocal()
        try:
            auth.create_operator(s, "faisal", PASSWORD, "admin")
            auth.create_operator(s, "awa", PASSWORD)
            for _ in range(config.LOGIN_MAX_FAILURES + 1):
                with self.assertRaises(auth.AuthError):
                    auth.login(s, "awa", "mauvais-mot-de-passe", "127.0.0.1")
            self.assertEqual(auth.login(s, "faisal", PASSWORD, "127.0.0.1").username, "faisal")
        finally:
            s.close()

    def test_csv_export_neutralises_formulas(self):
        self.setup_admin()
        self.photo_target(motif="=HYPERLINK(\"http://x\";\"clic\") recherche urgente")
        self.assertIn("'=HYPERLINK", self.client.get("/api/audit.csv").text)

    def test_unknown_user_and_wrong_password_get_the_same_answer(self):
        self.setup_admin()
        a, b = self.login("inconnu", PASSWORD), self.login("faisal", "mauvais-mot-de-passe")
        self.assertEqual((a.status_code, a.json()), (b.status_code, b.json()))

    def test_cross_origin_writes_are_refused(self):
        self.setup_admin()
        r = self.client.post("/target/clear", headers={"origin": "http://site-malveillant.example"})
        self.assertEqual(r.status_code, 403)
        r = self.client.post("/target/clear", headers={"origin": "http://testserver"})
        self.assertEqual(r.status_code, 200)

    # ---- rôles ------------------------------------------------------------------------
    def test_only_admins_manage_accounts_and_read_the_journal(self):
        self.setup_admin()
        self.make_operator("awa")
        self.login("awa")
        for path in ("/api/operators", "/api/audit", "/api/audit.csv"):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 403)
        r = self.client.post("/api/operators", json={"username": "x" * 5, "password": PASSWORD, "role": "admin"})
        self.assertEqual(r.status_code, 403)

    def test_last_admin_cannot_be_removed_and_disabled_accounts_cannot_log_in(self):
        self.setup_admin()
        me = self.client.get("/api/operators").json()["operators"][0]
        r = self.client.put(f"/api/operators/{me['id']}", json={"role": "operateur"})
        self.assertEqual(r.status_code, 409)
        awa = self.make_operator("awa")
        self.assertEqual(self.client.put(f"/api/operators/{awa['id']}", json={"active": False}).status_code, 200)
        self.assertEqual(self.login("awa").status_code, 401)

    def test_disabling_an_account_closes_its_sessions(self):
        self.setup_admin()
        awa = self.make_operator("awa")
        admin_cookie = dict(self.client.cookies)
        self.login("awa")
        awa_cookie = dict(self.client.cookies)
        self.client.cookies.clear()
        self.client.cookies.update(admin_cookie)
        self.client.put(f"/api/operators/{awa['id']}", json={"active": False})
        self.client.cookies.clear()
        self.client.cookies.update(awa_cookie)
        self.assertEqual(self.client.get("/targets").status_code, 401)

    def test_journal_cannot_be_deleted(self):
        self.setup_admin()
        self.assertIn(self.client.delete("/api/audit").status_code, (404, 405))

    # ---- cibles encadrées ----------------------------------------------------------------
    def test_a_target_needs_a_written_motif_and_a_bounded_duration(self):
        self.setup_admin()
        self.assertEqual(self.photo_target(motif="").status_code, 400)
        self.assertEqual(self.photo_target(motif="court").status_code, 400)
        self.assertEqual(self.photo_target(duree_min="2").status_code, 400)
        self.assertEqual(self.photo_target(duree_min=str(config.TARGET_MAX_MINUTES + 1)).status_code, 400)
        r = self.photo_target(duree_min="30")
        self.assertEqual(r.status_code, 200, r.text)
        t = r.json()["target"]
        self.assertEqual(t["created_by"], "faisal")
        self.assertEqual(t["motif"], MOTIF)
        self.assertAlmostEqual(t["expires_at"], time.time() + 30 * 60, delta=10)

    def test_designation_and_removal_are_written_to_the_journal(self):
        self.setup_admin()
        tid = self.photo_target().json()["target"]["id"]
        self.client.delete(f"/targets/{tid}")
        entries = self.client.get("/api/audit").json()["entries"]
        by_action = {e["action"]: e for e in entries}
        self.assertEqual(by_action["cible.designation"]["motif"], MOTIF)
        self.assertEqual(by_action["cible.designation"]["operator"], "faisal")
        self.assertEqual(by_action["cible.retrait"]["target_label"], "Cible 1")
        csv_text = self.client.get("/api/audit.csv").text
        self.assertIn(MOTIF, csv_text)
        self.assertIn(("faisal", "audit.export"), self.audit_actions())

    def test_expired_target_is_removed_and_logged_as_system(self):
        self.setup_admin()
        self.photo_target()
        main.app.state.expiry.step(now=time.time() + config.TARGET_MAX_MINUTES * 60 + 1)
        self.assertEqual(self.client.get("/targets").json()["targets"], [])
        self.assertIn((auth.SYSTEM, "cible.expiration"), self.audit_actions())

    def test_four_eyes_validation(self):
        self.setup_admin()
        self.make_operator("awa")
        with mock.patch.object(config, "TARGET_REQUIRE_VALIDATION", True):
            t = self.photo_target().json()["target"]
            self.assertTrue(t["pending"])
            cam = main.app.state.cams["entre"]
            self.assertEqual(cam.targets, [])                           # pas encore suivie
            r = self.client.post(f"/api/targets/{t['id']}/validate")
            self.assertEqual(r.status_code, 409)                         # l'auteur ne peut pas se valider lui-même
            self.login("awa")
            self.assertEqual(self.client.post(f"/api/targets/{t['id']}/validate").status_code, 200)
            self.assertEqual([x["id"] for x in cam.targets], [t["id"]])
            self.assertEqual(self.client.post(f"/api/targets/{t['id']}/validate").status_code, 409)
        self.assertIn(("awa", "cible.validation"), self.audit_actions())

    def test_viewing_a_person_record_is_logged(self):
        self.setup_admin()
        files = [("photos", ("p.png", io.BytesIO(png_bytes(3)), "image/png"))]
        pid = self.client.post("/participants/enroll", data={"nom": "Ouédraogo", "consentement": "true"},
                               files=files).json()["participant_id"]
        self.client.get(f"/api/people/{pid}")
        actions = self.audit_actions()
        self.assertIn(("faisal", "personne.enrolement"), actions)
        self.assertIn(("faisal", "personne.consultation"), actions)


if __name__ == "__main__":
    unittest.main()
