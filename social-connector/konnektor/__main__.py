"""Start: ``python3 -m konnektor`` (Host/Port über KONNEKTOR_HOST/KONNEKTOR_PORT)."""

import logging
import os

from .app import App, aufraeum_schleife, server_erstellen
from .config import Einstellungen

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
app = App(Einstellungen.aus_umgebung())
aufraeum_schleife(app)
host = os.environ.get("KONNEKTOR_HOST", "127.0.0.1")
port = int(os.environ.get("KONNEKTOR_PORT", "8080"))
logging.info("Social-Konnektor auf %s:%s, öffentlich als %s", host, port, app.einst.basis_url)
server_erstellen(app, host, port).serve_forever()
