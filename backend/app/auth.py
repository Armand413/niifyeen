"""Comptes opérateurs, sessions de connexion et journal d'audit.

- Les mots de passe sont stockés sous forme d'empreinte PBKDF2-SHA256 (sel aléatoire, 200 000 itérations).
- Une session est un jeton aléatoire gardé en mémoire et envoyé au navigateur dans un cookie HttpOnly, SameSite=Strict.
  Redémarrer le serveur déconnecte tout le monde (aucun jeton n'est écrit sur disque).
- Après plusieurs échecs, la connexion est bloquée quelques minutes pour ce compte et pour cette adresse.
- Le journal d'audit est en ajout seul : aucune fonction de ce module ne modifie ni ne supprime une entrée.

Créer un compte depuis un terminal :
    python -m backend.app.auth ajouter <identifiant> [--admin]
"""
import csv
import hashlib
import hmac
import io
import json
import re
import secrets
import threading
import time
from typing import Any, Dict, List, Optional

from . import config
from .db import AuditEntry, Operator, SessionLocal, to_iso_utc, utcnow

COOKIE_NAME = "niifyeen_session"
ROLES = ("admin", "operateur")
SYSTEM = "système"
_ITERATIONS = 200_000
_USERNAME_RE = re.compile(r"^[a-z0-9._-]{3,32}$")


class AuthError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


# ---- mots de passe --------------------------------------------------------------------------------
def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, _ITERATIONS)
    return f"pbkdf2_sha256${_ITERATIONS}${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, iterations, salt_hex, digest_hex = stored.split("$")
        if algo != "pbkdf2_sha256":
            return False
        digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt_hex), int(iterations))
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(digest.hex(), digest_hex)


# Empreinte factice : un identifiant inconnu coûte le même temps de calcul qu'un mauvais mot de passe.
_DUMMY_HASH = hash_password(secrets.token_hex(8))


def normalize_username(username: str) -> str:
    value = (username or "").strip().lower()
    if not _USERNAME_RE.match(value):
        raise AuthError("Identifiant invalide : 3 à 32 caractères parmi a-z, 0-9, point, tiret et soulignement.")
    return value


def check_password_strength(password: str, username: str = "") -> None:
    if len(password or "") < config.PASSWORD_MIN_LENGTH:
        raise AuthError(f"Le mot de passe doit contenir au moins {config.PASSWORD_MIN_LENGTH} caractères.")
    if len(password) > 200:
        raise AuthError("Mot de passe trop long (200 caractères au plus).")
    if username and username.lower() in password.lower():
        raise AuthError("Le mot de passe ne doit pas contenir l'identifiant.")


# ---- comptes ---------------------------------------------------------------------------------------
def operator_out(op: Operator) -> Dict[str, Any]:
    return {"id": op.id, "username": op.username, "role": op.role, "active": bool(op.active),
            "created_at": to_iso_utc(op.created_at) if op.created_at else None,
            "last_login": to_iso_utc(op.last_login) if op.last_login else None}


def count_operators(db) -> int:
    return db.query(Operator).count()


def list_operators(db) -> List[Dict[str, Any]]:
    return [operator_out(o) for o in db.query(Operator).order_by(Operator.username).all()]


def create_operator(db, username: str, password: str, role: str = "operateur", created_by: str = SYSTEM) -> Operator:
    username = normalize_username(username)
    if role not in ROLES:
        raise AuthError("Rôle inconnu.")
    check_password_strength(password, username)
    if db.query(Operator).filter(Operator.username == username).first() is not None:
        raise AuthError("Cet identifiant existe déjà.", 409)
    op = Operator(username=username, password_hash=hash_password(password), role=role, active=True)
    db.add(op)
    db.commit()
    db.refresh(op)
    audit(db, created_by, "operateur.creation", details={"compte": username, "role": role})
    return op


def _active_admins(db) -> int:
    return db.query(Operator).filter(Operator.role == "admin", Operator.active.is_(True)).count()


def update_operator(db, operator_id: int, by: Dict[str, Any], active: Optional[bool] = None,
                    role: Optional[str] = None, password: Optional[str] = None) -> Operator:
    op = db.get(Operator, operator_id)
    if op is None:
        raise AuthError("Compte introuvable.", 404)
    changes: Dict[str, Any] = {}
    removes_admin = (active is False and op.active and op.role == "admin") or \
                    (role is not None and role != "admin" and op.role == "admin" and op.active)
    if removes_admin and _active_admins(db) <= 1:
        raise AuthError("Impossible : il doit rester au moins un administrateur actif.", 409)
    if active is False and op.id == by.get("id"):
        raise AuthError("Vous ne pouvez pas désactiver votre propre compte.", 409)
    if active is not None and bool(active) != bool(op.active):
        op.active = bool(active)
        changes["actif"] = op.active
    if role is not None and role != op.role:
        if role not in ROLES:
            raise AuthError("Rôle inconnu.")
        op.role = role
        changes["role"] = role
    if password:
        check_password_strength(password, op.username)
        op.password_hash = hash_password(password)
        changes["mot_de_passe"] = "réinitialisé"
    db.commit()
    if changes:
        SESSIONS.revoke_operator(op.id)          # droits modifiés : les sessions ouvertes doivent se reconnecter
        audit(db, by.get("username"), "operateur.modification", details={"compte": op.username, **changes})
    return op


def change_own_password(db, operator_id: int, old: str, new: str) -> None:
    op = db.get(Operator, operator_id)
    if op is None or not verify_password(old or "", op.password_hash):
        raise AuthError("Mot de passe actuel incorrect.", 403)
    check_password_strength(new, op.username)
    op.password_hash = hash_password(new)
    db.commit()
    audit(db, op.username, "operateur.mot_de_passe")


# ---- sessions --------------------------------------------------------------------------------------
class SessionStore:
    def __init__(self):
        self._lock = threading.Lock()
        self._items: Dict[str, Dict[str, Any]] = {}

    def create(self, op: Operator) -> str:
        token = secrets.token_urlsafe(32)
        with self._lock:
            self._items[token] = {"id": op.id, "username": op.username, "role": op.role,
                                  "expires": time.time() + config.SESSION_HOURS * 3600}
        return token

    def get(self, token: Optional[str]) -> Optional[Dict[str, Any]]:
        if not token or len(token) > 100:
            return None
        now = time.time()
        with self._lock:
            item = self._items.get(token)
            if item is None:
                return None
            if item["expires"] < now:
                self._items.pop(token, None)
                return None
            item["expires"] = now + config.SESSION_HOURS * 3600      # session glissante : prolongée à chaque requête
            return dict(item)

    def revoke(self, token: Optional[str]) -> None:
        with self._lock:
            self._items.pop(token or "", None)

    def revoke_operator(self, operator_id: int) -> None:
        with self._lock:
            for token in [t for t, v in self._items.items() if v["id"] == operator_id]:
                self._items.pop(token, None)

    def clear(self) -> None:
        with self._lock:
            self._items.clear()


SESSIONS = SessionStore()


class LoginLimiter:
    """Compte les échecs par clé et bloque la clé quand le seuil est atteint.

    Clés : « user:<identifiant> » (seuil LOGIN_MAX_FAILURES) et « ip:<adresse> » (seuil 4 fois plus haut, pour freiner
    quelqu'un qui essaie plusieurs identifiants). L'adresse locale n'est pas comptée : l'application principale n'écoute
    que sur 127.0.0.1, donc tous les opérateurs ont la même adresse et un seul se tromper bloquerait tout le monde."""

    def __init__(self):
        self._lock = threading.Lock()
        self._fails: Dict[str, List[float]] = {}

    def _window(self) -> float:
        return config.LOGIN_LOCK_MINUTES * 60.0

    @staticmethod
    def _limit(key: str) -> int:
        return config.LOGIN_MAX_FAILURES * (4 if key.startswith("ip:") else 1)

    def blocked(self, *keys: str) -> bool:
        now = time.time()
        with self._lock:
            for key in keys:
                recent = [t for t in self._fails.get(key, []) if now - t < self._window()]
                self._fails[key] = recent
                if len(recent) >= self._limit(key):
                    return True
        return False

    def fail(self, *keys: str) -> None:
        now = time.time()
        with self._lock:
            for key in keys:
                self._fails.setdefault(key, []).append(now)

    def reset(self, *keys: str) -> None:
        with self._lock:
            for key in keys:
                self._fails.pop(key, None)

    def clear(self) -> None:
        with self._lock:
            self._fails.clear()


LIMITER = LoginLimiter()


def login(db, username: str, password: str, client_ip: str) -> Operator:
    name = (username or "").strip().lower()[:64]
    keys = (f"user:{name}",) if client_ip in ("127.0.0.1", "::1") else (f"user:{name}", f"ip:{client_ip}")
    if LIMITER.blocked(*keys):
        audit(db, name or None, "connexion.bloquee", details={"ip": client_ip})
        raise AuthError(f"Trop d'essais. Réessayez dans {config.LOGIN_LOCK_MINUTES} minutes.", 429)
    op = db.query(Operator).filter(Operator.username == name).first()
    ok = verify_password(password or "", op.password_hash if op else _DUMMY_HASH)
    if not ok or op is None or not op.active:
        LIMITER.fail(*keys)
        audit(db, name or None, "connexion.echec", details={"ip": client_ip})
        raise AuthError("Identifiant ou mot de passe incorrect.", 401)   # même message dans tous les cas
    LIMITER.reset(*keys)
    op.last_login = utcnow()
    db.commit()
    audit(db, op.username, "connexion", details={"ip": client_ip})
    return op


# ---- journal d'audit -------------------------------------------------------------------------------
ACTION_LABELS = {
    "cible.designation": "Désignation d'une cible",
    "cible.validation": "Validation d'une cible",
    "cible.retrait": "Retrait d'une cible",
    "cible.retrait_tout": "Retrait de toutes les cibles",
    "cible.expiration": "Expiration d'une cible",
    "cible.reprise_session": "Reprise d'une session de cibles",
    "personne.enrolement": "Enrôlement d'une personne",
    "personne.consultation": "Consultation d'une fiche",
    "personne.modification": "Modification d'une fiche",
    "personne.suppression": "Suppression d'une personne",
    "connexion": "Connexion",
    "connexion.echec": "Échec de connexion",
    "connexion.bloquee": "Connexion bloquée",
    "deconnexion": "Déconnexion",
    "operateur.creation": "Création d'un compte",
    "operateur.modification": "Modification d'un compte",
    "operateur.mot_de_passe": "Changement de mot de passe",
    "audit.export": "Export du journal",
}


def audit(db, operator: Optional[str], action: str, target_label: Optional[str] = None,
          participant_id: Optional[int] = None, motif: Optional[str] = None,
          details: Optional[Dict[str, Any]] = None) -> AuditEntry:
    entry = AuditEntry(operator=operator, action=action, target_label=target_label, participant_id=participant_id,
                       motif=motif, details=json.dumps(details, ensure_ascii=False) if details else None)
    db.add(entry)
    db.commit()
    return entry


def audit_now(operator: Optional[str], action: str, **kw) -> None:
    """Même chose qu'``audit`` avec sa propre session (pour les threads de fond)."""
    db = SessionLocal()
    try:
        audit(db, operator, action, **kw)
    finally:
        db.close()


def entry_out(e: AuditEntry) -> Dict[str, Any]:
    try:
        details = json.loads(e.details) if e.details else {}
    except ValueError:
        details = {}
    return {"id": e.id, "created_at": to_iso_utc(e.created_at) if e.created_at else None,
            "operator": e.operator, "action": e.action, "action_label": ACTION_LABELS.get(e.action, e.action),
            "target_label": e.target_label, "participant_id": e.participant_id, "motif": e.motif, "details": details}


def list_audit(db, limit: int = 100, before_id: Optional[int] = None, action: str = "",
               operator: str = "") -> List[Dict[str, Any]]:
    q = db.query(AuditEntry)
    if before_id:
        q = q.filter(AuditEntry.id < before_id)
    if action:
        q = q.filter(AuditEntry.action.like(action.replace("%", "") + "%"))
    if operator:
        q = q.filter(AuditEntry.operator == operator)
    return [entry_out(e) for e in q.order_by(AuditEntry.id.desc()).limit(limit).all()]


def _csv_cell(value) -> str:
    """Neutralise les formules : une cellule qui commence par = + - @ serait exécutée par un tableur."""
    text_ = "" if value is None else str(value)
    return "'" + text_ if text_[:1] in ("=", "+", "-", "@", "\t", "\r") else text_


def audit_csv(db) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";")
    w.writerow(["id", "date_utc", "operateur", "action", "cible", "personne_id", "motif", "details"])
    for e in db.query(AuditEntry).order_by(AuditEntry.id).yield_per(500):
        w.writerow([e.id, to_iso_utc(e.created_at) if e.created_at else "", _csv_cell(e.operator),
                    ACTION_LABELS.get(e.action, e.action), _csv_cell(e.target_label),
                    e.participant_id or "", _csv_cell(e.motif), _csv_cell(e.details)])
    return buf.getvalue()


# ---- ligne de commande ------------------------------------------------------------------------------
def _cli(argv: Optional[List[str]] = None) -> int:
    import argparse
    import getpass
    from .db import init_db

    parser = argparse.ArgumentParser(prog="python -m backend.app.auth", description="Comptes opérateurs NiifYéén")
    sub = parser.add_subparsers(dest="cmd", required=True)
    add = sub.add_parser("ajouter", help="créer un compte")
    add.add_argument("identifiant")
    add.add_argument("--admin", action="store_true", help="donner le rôle administrateur")
    sub.add_parser("lister", help="lister les comptes")
    args = parser.parse_args(argv)

    init_db()
    db = SessionLocal()
    try:
        if args.cmd == "lister":
            for o in list_operators(db):
                print(f"{o['username']:<20} {o['role']:<10} {'actif' if o['active'] else 'désactivé'}")
            return 0
        password = getpass.getpass("Mot de passe : ")
        if getpass.getpass("Confirmer : ") != password:
            print("Les mots de passe ne correspondent pas.")
            return 1
        try:
            op = create_operator(db, args.identifiant, password, "admin" if args.admin else "operateur",
                                 created_by="ligne de commande")
        except AuthError as exc:
            print(exc)
            return 1
        print(f"Compte « {op.username} » créé ({op.role}).")
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(_cli())
