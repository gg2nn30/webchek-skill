"""Routing, Medien-Upload und Serverstart."""

from __future__ import annotations

import logging
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import mcp, plugin_api, web
from .config import Einstellungen
from .db import Datenbank
from .seite import adapter_erstellen, medien_signatur
from .sicherheit import Ratenbegrenzer, gleich, jetzt, sha256
from .werkzeuge import medientyp_pruefen

log = logging.getLogger("konnektor")


class App:
    def __init__(self, einst: Einstellungen):
        self.einst = einst
        self.db = Datenbank(einst.db_pfad)
        self.begrenzer = Ratenbegrenzer(einst.limits)
        self.seite = adapter_erstellen(einst.seite_adapter, einst)
        os.makedirs(einst.medien_pfad, exist_ok=True)
        self.routen = {
            ("GET", "/gesundheit"): lambda app, a: web.json_antwort({"ok": True}),
            ("GET", "/.well-known/oauth-authorization-server"): plugin_api.as_metadaten,
            ("GET", "/.well-known/oauth-protected-resource"): plugin_api.resource_metadaten,
            ("GET", "/.well-known/oauth-protected-resource/mcp"): plugin_api.resource_metadaten,
            ("POST", "/register"): plugin_api.register_post,
            ("GET", "/authorize"): plugin_api.zustimmung_get,
            ("POST", "/authorize"): plugin_api.zustimmung_post,
            ("POST", "/token"): plugin_api.token_post,
            ("GET", "/anmelden"): plugin_api.anmelden_get,
            ("POST", "/anmelden"): plugin_api.anmelden_post,
            ("POST", "/mcp"): mcp.mcp_post,
            ("GET", "/mcp"): lambda app, a: web.leer(405).header("Allow", "POST"),
            ("DELETE", "/mcp"): lambda app, a: web.leer(405).header("Allow", "POST"),
        }

    def medienpfad(self, nutzer_id: str, medium_id: str, endung: str) -> str:
        return os.path.join(self.einst.medien_pfad, nutzer_id, medium_id + endung)

    def medien_aufraeumen(self) -> None:
        for m in self.db.alle("SELECT id, pfad FROM medien WHERE status != 'bereit' AND "
                              "(upload_ablauf IS NULL OR upload_ablauf < ?)", (jetzt(),)):
            if m["pfad"] and os.path.exists(m["pfad"]):
                os.remove(m["pfad"])
            self.db.ausfuehren("DELETE FROM medien WHERE id = ?", (m["id"],))
        self.db.ausfuehren("DELETE FROM vorschauen WHERE ablauf < ?", (jetzt(),))

    def hochladen(self, anfrage, token: str):
        if not self.begrenzer.erlaubt("hochladen", anfrage.client_ip):
            return web.json_antwort({"error": "Zu viele Uploads."}, 429)
        m = self.db.eins("SELECT * FROM medien WHERE upload_token_hash = ? AND status = 'wartet_auf_upload' "
                         "AND upload_ablauf > ?", (sha256(token), jetzt()))
        if not m:
            return web.json_antwort({"error": "Upload-Link ungültig oder abgelaufen."}, 404)
        # Link sofort entwerten (einmalig nutzbar).
        self.db.ausfuehren("UPDATE medien SET upload_token_hash = NULL, status = 'wird_hochgeladen' WHERE id = ?",
                           (m["id"],))
        grenze = self.einst.max_bild if m["art"] == "bild" else self.einst.max_video
        typ = (anfrage.headers.get("Content-Type") or "").split(";")[0].strip()
        fehler = None
        if typ != m["content_type"]:
            fehler = "Content-Type passt nicht."
        elif anfrage.laenge <= 0 or anfrage.laenge > grenze:
            fehler = f"Größe muss zwischen 1 und {grenze} Bytes liegen."
        if fehler:
            self.db.ausfuehren("UPDATE medien SET status = 'fehlerhaft' WHERE id = ?", (m["id"],))
            return web.json_antwort({"error": fehler}, 413 if "Größe" in fehler else 415)
        os.makedirs(os.path.dirname(m["pfad"]), exist_ok=True)
        rest, kopf = anfrage.laenge, b""
        with open(m["pfad"], "wb") as f:
            while rest:
                stueck = anfrage.rfile.read(min(rest, 1024 * 1024))
                if not stueck:
                    break
                if len(kopf) < 16:
                    kopf += stueck[:16]
                f.write(stueck)
                rest -= len(stueck)
        if rest or not medientyp_pruefen(m["art"], kopf[:16]):
            os.remove(m["pfad"])
            self.db.ausfuehren("UPDATE medien SET status = 'fehlerhaft' WHERE id = ?", (m["id"],))
            return web.json_antwort({"error": "Upload unvollständig oder Dateiinhalt passt nicht."}, 400)
        self.db.ausfuehren("UPDATE medien SET status = 'bereit', groesse = ?, upload_ablauf = NULL WHERE id = ?",
                           (anfrage.laenge, m["id"]))
        return web.json_antwort({"media_id": m["id"], "status": "bereit", "size": anfrage.laenge})

    def medium_ausliefern(self, anfrage, media_id: str):
        """Signierter Abruf eines Mediums durch die Social-Media-Zentrale (nur HttpAdapter)."""
        schluessel = self.einst.seite_schluessel
        ablauf, sig = anfrage.query.get("ablauf", ""), anfrage.query.get("sig", "")
        if (not schluessel or not ablauf.isdigit() or int(ablauf) < jetzt()
                or not gleich(sig, medien_signatur(schluessel, media_id, int(ablauf)))):
            return web.json_antwort({"error": "Link ungültig oder abgelaufen."}, 403)
        m = self.db.eins("SELECT pfad, content_type FROM medien WHERE id = ? AND status = 'bereit'", (media_id,))
        if not m or not m["pfad"] or not os.path.exists(m["pfad"]):
            return web.json_antwort({"error": "Nicht gefunden"}, 404)
        with open(m["pfad"], "rb") as f:
            a = web.Antwort(200, f.read())
        return (a.header("Content-Type", m["content_type"]).header("Cache-Control", "no-store")
                .header("X-Content-Type-Options", "nosniff"))

    def bearbeiten(self, anfrage) -> web.Antwort:
        if anfrage.methode == "PUT" and anfrage.pfad.startswith("/hochladen/"):
            return self.hochladen(anfrage, anfrage.pfad[len("/hochladen/"):])
        if anfrage.methode == "GET" and anfrage.pfad.startswith("/medien/"):
            return self.medium_ausliefern(anfrage, anfrage.pfad[len("/medien/"):])
        handler = self.routen.get((anfrage.methode, anfrage.pfad))
        if not handler:
            if any(p == anfrage.pfad for _, p in self.routen):
                return web.leer(405)
            return web.json_antwort({"error": "Nicht gefunden"}, 404)
        try:
            return handler(self, anfrage)
        except web.ZuGross:
            return web.json_antwort({"error": "Anfrage zu groß"}, 413)


def handler_klasse(app: App):
    class Handler(BaseHTTPRequestHandler):
        server_version = "SocialKonnektor"
        sys_version = ""
        protocol_version = "HTTP/1.1"

        def _ausfuehren(self):
            ip = self.client_address[0]
            if app.einst.proxy_vertrauen and self.headers.get("X-Forwarded-For"):
                ip = self.headers["X-Forwarded-For"].split(",")[-1].strip()
            anfrage = web.Anfrage(self.command, self.path, self.headers, self.rfile, ip)
            try:
                antwort = app.bearbeiten(anfrage)
            except Exception:
                log.exception("Interner Fehler bei %s %s", self.command, anfrage.pfad)
                antwort = web.json_antwort({"error": "Interner Fehler"}, 500)
            # Unverbrauchten Körper verwerfen bzw. Verbindung schließen.
            schliessen = anfrage.laenge and anfrage._koerper is None and antwort.status >= 400
            self.send_response(antwort.status)
            for name, wert in antwort.headers:
                self.send_header(name, wert)
            self.send_header("Content-Length", str(len(antwort.koerper)))
            if schliessen:
                self.send_header("Connection", "close")
                self.close_connection = True
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(antwort.koerper)

        do_GET = do_POST = do_PUT = do_DELETE = _ausfuehren

        def log_message(self, fmt, *args):  # keine Query-Strings (Codes, Tokens) loggen
            log.info("%s %s %s", self.command, self.path.split("?")[0].split("/hochladen/")[0], args[1] if len(args) > 1 else "")

    return Handler


def aufraeum_schleife(app: App, intervall: int = 3600):
    def schleife():
        while True:
            try:
                plugin_api.aufraeumen(app)
            except Exception:
                log.exception("Aufräumen fehlgeschlagen")
            time.sleep(intervall)
    threading.Thread(target=schleife, daemon=True).start()


def server_erstellen(app: App, host: str, port: int) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer((host, port), handler_klasse(app))
    server.daemon_threads = True
    return server
