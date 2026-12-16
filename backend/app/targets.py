"""Registre des cibles : plusieurs cibles peuvent être suivies en même temps.

Chaque cible a son identifiant, son libellé (« Cible 2 »), sa couleur, sa vignette (conservée en
mémoire uniquement, jamais écrite sur disque ni en base), sa correspondance éventuelle avec une
personne enrôlée, et son propre suivi de trajet.
"""
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Tuple

import cv2
import numpy as np

from . import config
from .target_path import TargetTracker
from .vision import cosine_similarity


class TargetLimitError(Exception):
    """Nombre maximal de cibles atteint."""


class TargetValidationError(Exception):
    """Validation refusée (cible déjà validée, ou validée par la personne qui l'a désignée)."""


class DuplicateTargetError(Exception):
    """La personne est déjà une cible."""

    def __init__(self, existing: "Target", score: float):
        super().__init__(existing.label)
        self.existing = existing
        self.score = score


@dataclass
class Target:
    id: int
    label: str
    color: str
    embedding: np.ndarray
    photo: Optional[bytes]            # vignette JPEG, en mémoire uniquement
    created_at: float
    session: int                      # identifiant du trajet enregistré en base
    match: Optional[Dict[str, Any]]   # résultat de target_profile.find_match
    tracker: TargetTracker
    source: str = "photo"            # « photo » (envoyée) ou « person » (choisie dans la base)
    created_by: Optional[str] = None  # opérateur qui a désigné la cible
    motif: str = ""                   # justification écrite, obligatoire
    expires_at: Optional[float] = None  # au-delà, la cible est retirée automatiquement
    pending: bool = False             # en attente de validation par un second opérateur : pas encore suivie
    validated_by: Optional[str] = None

    def public(self) -> Dict[str, Any]:
        """Champs d'encadrement affichés dans l'interface et inscrits au journal."""
        return {"created_by": self.created_by, "motif": self.motif, "expires_at": self.expires_at,
                "pending": self.pending, "validated_by": self.validated_by}


def make_thumbnail(img: np.ndarray, max_px: int = config.TARGET_THUMBNAIL_PX) -> Optional[bytes]:
    """Réduit une image (BGR) en vignette JPEG. Retourne None si l'encodage échoue."""
    h, w = img.shape[:2]
    scale = min(1.0, max_px / float(max(h, w)))
    if scale < 1.0:
        img = cv2.resize(img, (max(1, int(w * scale)), max(1, int(h * scale))), interpolation=cv2.INTER_AREA)
    ok, buf = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), 75])
    return buf.tobytes() if ok else None


def hex_to_bgr(color: str) -> Tuple[int, int, int]:
    color = color.lstrip("#")
    r, g, b = int(color[0:2], 16), int(color[2:4], 16), int(color[4:6], 16)
    return (b, g, r)


class TargetRegistry:
    def __init__(self, max_targets: int = config.MAX_TARGETS, colors: Optional[List[str]] = None,
                 on_move: Optional[Callable[["Target", Dict[str, Any]], None]] = None):
        self.max_targets = max_targets
        self.colors = list(colors or config.TARGET_COLORS)
        self._on_move = on_move
        self._lock = threading.RLock()
        self._targets: Dict[int, Target] = {}
        self._next_id = 1
        self._last_session = 0
        self.version = 0      # augmente à chaque ajout / retrait : les pages savent qu'elles doivent recharger la liste

    # ---- ajout / retrait --------------------------------------------------------
    def _new_session(self) -> int:
        self._last_session = max(int(time.time() * 1000), self._last_session + 1)
        return self._last_session

    def _pick_color(self) -> str:
        used = {t.color for t in self._targets.values()}
        for color in self.colors:
            if color not in used:
                return color
        return self.colors[(self._next_id - 1) % len(self.colors)]

    def add(self, embedding: np.ndarray, photo: Optional[bytes] = None, match: Optional[Dict[str, Any]] = None,
            duplicate_threshold: Optional[float] = None, source: str = "photo", created_by: Optional[str] = None,
            motif: str = "", expires_at: Optional[float] = None, pending: bool = False) -> Target:
        threshold = config.TARGET_DUPLICATE_THRESHOLD if duplicate_threshold is None else duplicate_threshold
        embedding = np.asarray(embedding, dtype=np.float32)
        with self._lock:
            if len(self._targets) >= self.max_targets:
                raise TargetLimitError(f"Nombre maximal de cibles atteint ({self.max_targets}). "
                                       "Retirez une cible pour en ajouter une autre.")
            for existing in self._targets.values():
                score = cosine_similarity(embedding, existing.embedding)
                if score >= threshold:
                    raise DuplicateTargetError(existing, score)
            target_id = self._next_id
            self._next_id += 1
            target = Target(id=target_id, label=f"Cible {target_id}", color=self._pick_color(),
                            embedding=embedding, photo=photo, created_at=time.time(),
                            session=self._new_session(), match=match, tracker=TargetTracker(),
                            source=source, created_by=created_by, motif=motif, expires_at=expires_at,
                            pending=pending)
            if self._on_move:
                target.tracker.on_move = lambda move, t=target: self._on_move(t, move)
            self._targets[target_id] = target
            self.version += 1
            return target

    def set_capacity(self, value: int) -> int:
        """Change le nombre maximal de cibles. Refuse de descendre sous le nombre de cibles en cours."""
        value = int(value)
        if not 1 <= value <= config.TARGETS_HARD_LIMIT:
            raise ValueError(f"La capacité doit être comprise entre 1 et {config.TARGETS_HARD_LIMIT}.")
        with self._lock:
            if value < len(self._targets):
                raise TargetLimitError(f"{len(self._targets)} cibles sont en cours : retirez-en avant de "
                                       f"descendre à {value}.")
            self.max_targets = value
            self.version += 1
            return value

    def participant_ids(self) -> List[int]:
        """Personnes enrôlées actuellement suivies (dans l'ordre d'ajout)."""
        with self._lock:
            return [t.match["participant_id"] for t in self._targets.values()
                    if t.match and t.match.get("matched") and t.match.get("participant_id")]

    def remove(self, target_id: int) -> bool:
        return self.pop(target_id) is not None

    def pop(self, target_id: int) -> Optional[Target]:
        """Retire une cible et la renvoie (None si elle n'existe pas)."""
        with self._lock:
            target = self._targets.pop(target_id, None)
            if target is not None:
                self.version += 1
            return target

    def validate(self, target_id: int, by: Optional[str]) -> Target:
        """Second regard : un autre opérateur que l'auteur confirme la désignation, et le suivi commence."""
        with self._lock:
            target = self._targets.get(target_id)
            if target is None:
                raise KeyError(target_id)
            if not target.pending:
                raise TargetValidationError("Cette cible est déjà validée.")
            if by is not None and by == target.created_by:
                raise TargetValidationError("La validation doit être faite par un autre opérateur que celui qui a "
                                            "désigné la cible.")
            target.pending = False
            target.validated_by = by
            self.version += 1
            return target

    def expire(self, now: Optional[float] = None) -> List[Target]:
        """Retire les cibles arrivées à échéance et les renvoie."""
        now = time.time() if now is None else now
        with self._lock:
            done = [t for t in self._targets.values() if t.expires_at is not None and t.expires_at <= now]
            for t in done:
                self._targets.pop(t.id, None)
            if done:
                self.version += 1
            return done

    def clear(self) -> int:
        return len(self.clear_all())

    def clear_all(self) -> List[Target]:
        with self._lock:
            removed = list(self._targets.values())
            self._targets.clear()
            self._next_id = 1           # la numérotation repart de « Cible 1 »
            self.version += 1
            return removed

    # ---- lecture -----------------------------------------------------------------
    def get(self, target_id: int) -> Optional[Target]:
        with self._lock:
            return self._targets.get(target_id)

    def items(self) -> List[Target]:
        with self._lock:
            return list(self._targets.values())

    def __len__(self) -> int:
        with self._lock:
            return len(self._targets)

    def for_cameras(self) -> List[Dict[str, Any]]:
        """Ce dont les caméras ont besoin pour reconnaître les cibles."""
        return [{"id": t.id, "label": t.label, "embedding": t.embedding,
                 "threshold": config.TARGET_THRESHOLD, "color_bgr": hex_to_bgr(t.color)}
                for t in self.items() if not t.pending]     # une cible en attente de validation n'est pas suivie

    def snapshot(self) -> List[Dict[str, Any]]:
        """État en direct de chaque cible (envoyé par WebSocket)."""
        out = []
        for t in self.items():
            snap = t.tracker.snapshot()
            status = snap["target"]
            out.append({"id": t.id, "label": t.label, "color": t.color,
                        "active": status["active"], "camera_id": status["camera_id"],
                        "score": status["score"], "last_seen_ts": status["last_seen_ts"],
                        "path": snap["target_path"], "pending": t.pending, "expires_at": t.expires_at})
        return out


class ExpiryWorker:
    """Thread qui retire les cibles arrivées à échéance (toutes les quelques secondes)."""

    def __init__(self, registry: TargetRegistry, on_expired: Callable[[List[Target]], None], interval: float = 5.0):
        self.registry = registry
        self.on_expired = on_expired
        self.interval = interval
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def step(self, now: Optional[float] = None) -> List[Target]:
        done = self.registry.expire(now)
        if done:
            self.on_expired(done)
        return done

    def start(self):
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="target-expiry", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)

    def _run(self):
        import logging
        while not self._stop.is_set():
            try:
                self.step()
            except Exception:
                logging.getLogger(__name__).exception("Expiration des cibles : erreur")
            self._stop.wait(self.interval)
