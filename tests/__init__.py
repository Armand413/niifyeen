"""Prépare l'environnement de test *avant* tout import de ``backend.app``.

- la base SQLite est un fichier temporaire (jamais ``niifyeen.db``) ;
- ``ultralytics`` est remplacé par un faux module : les tests ne chargent pas YOLO ;
- les variables ``NIIFYEEN_*`` déjà présentes dans la session sont ignorées.

Lancer les tests avec :  python -m unittest discover -s tests -t . -v
"""
import atexit
import os
import shutil
import sys
import tempfile
import types

# Les tests partent toujours des réglages par défaut : on ignore toute variable NIIFYEEN_* laissée dans la
# session (par exemple par lancer.ps1, qui ouvre la boîte de réception au réseau local).
for _name in [k for k in os.environ if k.startswith("NIIFYEEN_")]:
    del os.environ[_name]

_TMP = tempfile.mkdtemp(prefix="niifyeen-tests-")
atexit.register(shutil.rmtree, _TMP, ignore_errors=True)

os.environ["NIIFYEEN_DB"] = os.path.join(_TMP, "test.db")
os.environ["NIIFYEEN_RECORDINGS_DIR"] = os.path.join(_TMP, "recordings")
os.environ["NIIFYEEN_INBOX_ENABLED"] = "0"          # pas de second serveur pendant les tests
os.environ["NIIFYEEN_CERT_DIR"] = os.path.join(_TMP, "certs")
os.environ["NIIFYEEN_AUTH"] = "0"                     # connexion testée à part (tests/test_auth.py)
os.environ["NIIFYEEN_CAMERAS_FILE"] = os.path.join(_TMP, "cameras.json")

if "ultralytics" not in sys.modules:
    fake = types.ModuleType("ultralytics")
    fake.YOLO = object
    sys.modules["ultralytics"] = fake
