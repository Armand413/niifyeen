"""Boîte de réception interne des autorités.

Second petit serveur, distinct de l'application principale : il ne sert que les pages de réception et ne donne accès à rien d'autre
(ni caméras, ni personnes, ni réglages). Chaque autorité a un lien secret qui lui est propre ; elle ne voit que ses messages.

Sécurité de la liaison :
- le lien a la forme https://ADRESSE:8090/a/#t=JETON&fp=EMPREINTE. Le jeton est placé après le « # » : le navigateur ne
  l'envoie jamais dans l'adresse demandée au serveur (il n'apparaît dans aucun journal). La page et l'application Android le
  transmettent dans l'en-tête X-Inbox-Token ;
- la connexion est chiffrée (HTTPS) avec un certificat créé sur ce poste au premier démarrage. Le certificat n'est signé par
  aucune autorité de certification : l'application Android vérifie à la place son empreinte SHA-256 (paramètre fp du lien) ;
- après trop de jetons invalides venant d'une même adresse, celle-ci est bloquée quelques minutes.

Par défaut le serveur n'écoute que sur cet ordinateur (127.0.0.1). Pour l'ouvrir aux appareils du réseau local : case à cocher de
la page « Autorités » ou NIIFYEEN_INBOX_HOST=0.0.0.0.
"""
import hashlib
import hmac
import ipaddress
import logging
import socket
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse

from . import config, dispatch
from .db import Authority, SessionLocal

log = logging.getLogger("niifyeen.inbox")
STATIC = Path(__file__).resolve().parent / "static"
TOKEN_HEADER = "x-inbox-token"
HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer", "X-Robots-Tag": "noindex, nofollow",
           "X-Content-Type-Options": "nosniff", "Content-Security-Policy":
           "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' blob:; connect-src 'self'; "
           "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"}


# ---- limitation des essais -------------------------------------------------------------------------
class TokenGuard:
    """Bloque une adresse IP qui accumule les jetons invalides (essais au hasard)."""

    def __init__(self, max_failures: int = 20, window_sec: float = 600.0):
        self.max_failures = max_failures
        self.window_sec = window_sec
        self._lock = threading.Lock()
        self._fails: Dict[str, List[float]] = {}

    def blocked(self, ip: str, now: Optional[float] = None) -> bool:
        now = time.time() if now is None else now
        with self._lock:
            recent = [t for t in self._fails.get(ip, []) if now - t < self.window_sec]
            if recent:
                self._fails[ip] = recent
            else:
                self._fails.pop(ip, None)
            return len(recent) >= self.max_failures

    def fail(self, ip: str, now: Optional[float] = None) -> None:
        with self._lock:
            self._fails.setdefault(ip, []).append(time.time() if now is None else now)

    def clear(self) -> None:
        with self._lock:
            self._fails.clear()


GUARD = TokenGuard()


def _find_authority(db, token: str) -> Optional[Authority]:
    """Comparaison à temps constant avec chaque jeton (il y a peu d'autorités)."""
    found = None
    for row in db.query(Authority).filter(Authority.inbox_token.isnot(None)).all():
        if hmac.compare_digest(row.inbox_token.encode(), token.encode()):
            found = row
    return found


def _authority(db, request: Request) -> Authority:
    ip = request.client.host if request.client else "?"
    if GUARD.blocked(ip):
        raise HTTPException(429, "Trop d'essais : réessayez plus tard.")
    token = (request.headers.get(TOKEN_HEADER) or "").strip()
    if not token:
        auth_header = request.headers.get("authorization", "")
        if auth_header.lower().startswith("bearer "):
            token = auth_header[7:].strip()
    row = _find_authority(db, token) if token and len(token) <= 100 else None
    if row is None or not row.enabled:
        GUARD.fail(ip)
        raise HTTPException(404)               # même réponse pour « inconnu » et « désactivé » : rien à deviner
    return row


def build_app(get_meta: Optional[Callable[[], Dict[str, Any]]] = None) -> FastAPI:
    app = FastAPI(title="NiifYéén — Réception des autorités", docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def secure_headers(request, call_next):
        response = await call_next(request)
        for key, value in HEADERS.items():
            response.headers[key] = value
        if request.url.scheme == "https":
            response.headers["Strict-Transport-Security"] = "max-age=31536000"
        return response

    @app.get("/static/inbox.js")
    def script():
        return Response((STATIC / "inbox.js").read_text(encoding="utf-8"), media_type="text/javascript")

    @app.get("/static/inbox.css")
    def style():
        return Response((STATIC / "inbox.css").read_text(encoding="utf-8"), media_type="text/css")

    def page_html():
        return HTMLResponse((STATIC / "inbox.html").read_text(encoding="utf-8"))

    @app.get("/a/", response_class=HTMLResponse)
    def page():
        return page_html()                     # la page ne contient aucune donnée : le jeton est lu côté navigateur

    @app.get("/a/{legacy_token}", response_class=HTMLResponse)
    def legacy_page(legacy_token: str):
        """Anciens liens (jeton dans l'adresse) : même page, qui déplace aussitôt le jeton après le « # »."""
        return page_html()

    @app.get("/api/messages")
    def messages(request: Request):
        db = SessionLocal()
        try:
            a = _authority(db, request)
            meta = (get_meta() if get_meta else None) or {}
            msgs = dispatch.inbox_messages(db, a.id)
            for m in msgs:
                cam = meta.get(m["camera_id"]) or {}
                m["camera_label"] = cam.get("label") or m["camera_id"] or ""
                m["camera_place"] = cam.get("location") or ""
            return {"authority": a.name, "service": a.service or "", "messages": msgs}
        finally:
            db.close()

    @app.get("/api/photo/{dispatch_id}/{index}")
    def photo(dispatch_id: int, index: int, request: Request):
        db = SessionLocal()
        try:
            a = _authority(db, request)
            row = db.get(dispatch.Dispatch, dispatch_id)
            if row is None or row.authority_id != a.id:
                raise HTTPException(404)
        finally:
            db.close()
        photos = dispatch.PHOTOS.get_all(dispatch_id)
        if not 0 <= index < len(photos):
            raise HTTPException(404)           # photo expirée (gardée en mémoire seulement) ou absente
        return Response(photos[index], media_type="image/jpeg")

    @app.post("/api/ack/{dispatch_id}")
    def ack(dispatch_id: int, request: Request):
        db = SessionLocal()
        try:
            a = _authority(db, request)
            if not dispatch.acknowledge(db, a.id, dispatch_id):
                raise HTTPException(404)
            return {"ok": True}
        finally:
            db.close()

    @app.delete("/api/messages/{dispatch_id}")
    def delete_one(dispatch_id: int, request: Request):
        db = SessionLocal()
        try:
            a = _authority(db, request)
            if not dispatch.hide_message(db, a.id, dispatch_id):
                raise HTTPException(404)
            return {"ok": True}
        finally:
            db.close()

    @app.delete("/api/messages")
    def delete_all(request: Request):
        db = SessionLocal()
        try:
            a = _authority(db, request)
            return {"ok": True, "deleted": dispatch.hide_all(db, a.id)}
        finally:
            db.close()

    return app


# ---- certificat HTTPS ------------------------------------------------------------------------------
def cert_paths() -> Tuple[Path, Path]:
    return config.INBOX_CERT_DIR / "inbox-cert.pem", config.INBOX_CERT_DIR / "inbox-key.pem"


def ensure_certificate() -> Optional[Tuple[Path, Path]]:
    """Crée (une fois) un certificat auto-signé pour la boîte de réception. None si HTTPS est désactivé ou impossible."""
    if not config.INBOX_TLS:
        return None
    cert_file, key_file = cert_paths()
    if cert_file.exists() and key_file.exists():
        return cert_file, key_file
    try:
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import ec
        from cryptography.x509.oid import NameOID
    except ImportError:
        log.warning("Module « cryptography » absent : la boîte de réception reste en HTTP (pip install cryptography).")
        return None
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "NiifYeen - boite de reception")])
    alt: List[x509.GeneralName] = [x509.DNSName("localhost"), x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]
    for ip in lan_addresses():
        try:
            alt.append(x509.IPAddress(ipaddress.ip_address(ip)))
        except ValueError:
            pass
    now = datetime.now(timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(days=1))
            .not_valid_after(now + timedelta(days=5 * 365))
            .add_extension(x509.SubjectAlternativeName(alt), critical=False)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .sign(key, hashes.SHA256()))
    config.INBOX_CERT_DIR.mkdir(parents=True, exist_ok=True)
    key_file.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                           serialization.NoEncryption()))
    try:
        key_file.chmod(0o600)
    except OSError:
        pass
    cert_file.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    log.info("Certificat de la boîte de réception créé : %s", cert_file)
    return cert_file, key_file


def cert_fingerprint() -> Optional[str]:
    """Empreinte SHA-256 (hexadécimal) du certificat en service : l'application Android la compare à celle du lien."""
    cert_file, _key = cert_paths()
    if not (config.INBOX_TLS and cert_file.exists()):
        return None
    import ssl
    der = ssl.PEM_cert_to_DER_cert(cert_file.read_text(encoding="ascii"))
    return hashlib.sha256(der).hexdigest()


def inbox_link(token: str) -> str:
    fp = cert_fingerprint()
    return f"{public_base()}/a/#t={token}" + (f"&fp={fp}" if fp else "")


def lan_address() -> Optional[str]:
    """Adresse de cet ordinateur sur le réseau local (sans rien envoyer), pour construire le lien à donner aux autorités."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))
            return s.getsockname()[0]
    except OSError:
        return None


def _useful_lan(ip: str) -> bool:
    """Écarte les adresses inutiles pour un téléphone : boucle locale, auto-attribuées, cartes virtuelles VirtualBox."""
    return not (ip.startswith("127.") or ip.startswith("169.254.") or ip.startswith("192.168.56.") or ip == "0.0.0.0")


def lan_addresses() -> list:
    """Adresses de cet ordinateur sur le réseau local, la plus probable d'abord (utile quand il a plusieurs cartes réseau :
    Wi-Fi, VirtualBox, WSL…)."""
    found = []
    primary = lan_address()
    if primary:
        found.append(primary)
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip not in found:
                found.append(ip)
    except OSError:
        pass
    good = [ip for ip in found if _useful_lan(ip)]
    # WSL / Hyper-V utilisent souvent 172.16-31.x : on ne les garde qu'en dernier recours
    def wsl_like(ip):
        parts = ip.split(".")
        return parts[0] == "172" and 16 <= int(parts[1]) <= 31
    good.sort(key=wsl_like)
    return good


_LAN_ON = False        # choix fait dans la page « Autorités » (réglage enregistré), en plus de NIIFYEEN_INBOX_HOST


def set_lan(value: bool) -> None:
    global _LAN_ON
    _LAN_ON = bool(value)


def current_host() -> str:
    """Adresse d'écoute : celle de la variable d'environnement, ou 0.0.0.0 si l'ouverture au réseau local est activée."""
    return "0.0.0.0" if _LAN_ON else config.INBOX_HOST


def lan_open() -> bool:
    return current_host() not in ("127.0.0.1", "localhost", "::1")


def public_base() -> str:
    host = current_host()
    if host in ("0.0.0.0", "::", ""):
        host = (lan_addresses() or [None])[0] or lan_address() or "127.0.0.1"
    scheme = "https" if cert_fingerprint() else "http"
    return f"{scheme}://{host}:{config.INBOX_PORT}"


class InboxServer:
    """Lance le serveur de réception dans un thread de l'application."""

    def __init__(self, get_meta: Optional[Callable[[], Dict[str, Any]]] = None):
        self._get_meta = get_meta
        self._server = None
        self._thread: Optional[threading.Thread] = None

    def start(self) -> bool:
        if not config.INBOX_ENABLED:
            return False
        import uvicorn
        tls = ensure_certificate()
        extra = {"ssl_certfile": str(tls[0]), "ssl_keyfile": str(tls[1])} if tls else {}
        conf = uvicorn.Config(build_app(self._get_meta), host=current_host(), port=config.INBOX_PORT, log_level="warning",
                              access_log=False, server_header=False, **extra)
        self._server = uvicorn.Server(conf)
        self._server.install_signal_handlers = lambda: None
        self._thread = threading.Thread(target=self._run, name="authority-inbox", daemon=True)
        self._thread.start()
        return True

    def _run(self):
        try:
            self._server.run()
        except (OSError, SystemExit) as exc:
            log.warning("Boîte de réception interne non démarrée (port %s occupé ?) : %s", config.INBOX_PORT, exc)

    def stop(self):
        if self._server is not None:
            self._server.should_exit = True
        if self._thread is not None:
            self._thread.join(timeout=5)

    def restart(self) -> bool:
        """Relance l'écoute (après un changement d'adresse d'écoute)."""
        self.stop()
        return self.start()
