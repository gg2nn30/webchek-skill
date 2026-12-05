"""MCP über Streamable HTTP (JSON-Antworten, kein SSE)."""

from __future__ import annotations

import json

from . import billing, web
from .plugin_api import access_token_pruefen
from .werkzeuge import DEFINITIONEN, WerkzeugFehler, Werkzeuge

PROTOKOLLE = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
SERVER_INFO = {"name": "social-konnektor", "version": "0.2.0"}
MAX_KOERPER = 30 * 1024 * 1024  # 20 MB base64-Bild + Overhead
MAX_BATCH = 20


def _fehler(id_, code, text):
    return {"jsonrpc": "2.0", "id": id_, "error": {"code": code, "message": text}}


def _ergebnis(id_, daten):
    return {"jsonrpc": "2.0", "id": id_, "result": daten}


def _nicht_autorisiert(app):
    a = web.json_antwort({"error": "invalid_token", "error_description": "Anmeldung erforderlich."}, 401)
    a.header("WWW-Authenticate",
             f'Bearer resource_metadata="{app.einst.basis_url}/.well-known/oauth-protected-resource/mcp"')
    return a


def mcp_post(app, anfrage):
    token = access_token_pruefen(app, anfrage.bearer())
    if not token:
        return _nicht_autorisiert(app)
    if not app.begrenzer.erlaubt("mcp", token["nutzer_id"]):
        return web.json_antwort(_fehler(None, -32000, "Zu viele Anfragen."), 429)
    try:
        nachricht = json.loads(anfrage.koerper(MAX_KOERPER))
    except web.ZuGross:
        return web.json_antwort(_fehler(None, -32600, "Anfrage zu groß."), 413)
    except ValueError:
        return web.json_antwort(_fehler(None, -32700, "Parse error"), 400)

    if isinstance(nachricht, list):  # JSON-RPC-Batch
        if not nachricht or len(nachricht) > MAX_BATCH:
            return web.json_antwort(_fehler(None, -32600, "Ungültiger Batch."), 400)
        antworten = [r for r in (verarbeiten(app, token, n) for n in nachricht) if r is not None]
        return web.json_antwort(antworten) if antworten else web.leer(202)

    antwort = verarbeiten(app, token, nachricht)
    return web.json_antwort(antwort) if antwort is not None else web.leer(202)


def verarbeiten(app, token, n):
    """Verarbeitet eine JSON-RPC-Nachricht. ``None`` bei Notifications und Antworten."""
    if not isinstance(n, dict) or n.get("jsonrpc") != "2.0":
        return _fehler(None, -32600, "Invalid Request")
    hat_id = "id" in n
    id_ = n.get("id")
    methode = n.get("method")
    if not isinstance(methode, str):
        # Antwort des Clients (z. B. auf eine Server-Anfrage) oder ungültig.
        return None if hat_id and ("result" in n or "error" in n) else _fehler(id_, -32600, "Invalid Request")
    if not hat_id:
        return None  # Notifications (auch unbekannte notifications/*) nie beantworten
    params = n.get("params") or {}
    if not isinstance(params, dict):
        return _fehler(id_, -32602, "params muss ein Objekt sein.")

    if methode == "initialize":
        gewuenscht = params.get("protocolVersion")
        return _ergebnis(id_, {
            "protocolVersion": gewuenscht if gewuenscht in PROTOKOLLE else PROTOKOLLE[0],
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": SERVER_INFO,
            "instructions": "Erstelle Social-Media-Entwürfe in der Stimme der Marke (get_brand_voice). "
                            "Veröffentlichen nur in zwei Schritten: publish_preview zeigen, dann "
                            "confirm_publish erst nach ausdrücklichem Ja des Nutzers im Chat.",
        })
    if methode == "ping":
        return _ergebnis(id_, {})
    if methode == "tools/list":
        return _ergebnis(id_, {"tools": DEFINITIONEN})
    if methode == "tools/call":
        name = params.get("name")
        # Ohne Abo bleibt die Verbindung bestehen; nur die Werkzeuge melden den Grund.
        if not billing.zugriff(app.db, token["nutzer_id"]):
            return _ergebnis(id_, _werkzeug_fehler("Kein aktives Abo. Bitte im Konto ein Abo abschließen."))
        try:
            daten = Werkzeuge(app, token["nutzer_id"]).aufrufen(name, params.get("arguments") or {})
        except WerkzeugFehler as fehler:
            return _ergebnis(id_, _werkzeug_fehler(str(fehler)))
        except (TypeError, ValueError) as fehler:
            return _ergebnis(id_, _werkzeug_fehler(f"Ungültige Parameter: {fehler}"))
        return _ergebnis(id_, {
            "content": [{"type": "text", "text": json.dumps(daten, ensure_ascii=False)}],
            "structuredContent": daten,
            "isError": False,
        })
    return _fehler(id_, -32601, f"Methode nicht gefunden: {methode}")


def _werkzeug_fehler(text):
    return {"content": [{"type": "text", "text": text}], "isError": True}
