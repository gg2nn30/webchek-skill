"""End-to-End-Tests gegen einen echten Server auf einem freien Port (nur Standardbibliothek)."""

import base64
import json
import os
import secrets
import shutil
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.cookies import SimpleCookie
from urllib.parse import parse_qs, quote, urlencode, urlsplit

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from konnektor import plugin_api  # noqa: E402
from konnektor.app import App, server_erstellen  # noqa: E402
from konnektor.config import Einstellungen  # noqa: E402
from konnektor.sicherheit import herkunft, jetzt, passwort_hash, pkce_s256, redirect_uri_gueltig  # noqa: E402

REDIRECT = "https://claude.ai/api/mcp/auth_callback"
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
MP4 = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64


class KeineWeiterleitung(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


OPENER = urllib.request.build_opener(KeineWeiterleitung)


class Basis(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        einst = Einstellungen(db_pfad=os.path.join(self.tmp, "db.sqlite3"),
                              medien_pfad=os.path.join(self.tmp, "medien"))
        self.app = App(einst)
        self.server = server_erstellen(self.app, "127.0.0.1", 0)
        einst.basis_url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.basis = einst.basis_url
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.app.db.ausfuehren("INSERT INTO nutzer VALUES ('u1', 'a@example.com', ?, ?)",
                               (passwort_hash("geheim-geheim-1"), jetzt()))
        self.app.db.ausfuehren("INSERT INTO marken VALUES ('b1', 'u1', 'Café Nord', ?, ?)",
                               (json.dumps(["instagram", "tiktok", "facebook"]), jetzt()))
        self.cookies = {}

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.app.db.conn.close()
        shutil.rmtree(self.tmp)

    # --- HTTP-Hilfen ---
    def anfrage(self, methode, pfad, daten=None, headers=None, roh=None):
        headers = dict(headers or {})
        if self.cookies:
            headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in self.cookies.items())
        koerper = roh
        if daten is not None and roh is None:
            if isinstance(daten, dict) and headers.get("Content-Type") == "application/x-www-form-urlencoded":
                koerper = urlencode(daten).encode()
            else:
                koerper = json.dumps(daten).encode()
                headers.setdefault("Content-Type", "application/json")
        url = pfad if pfad.startswith("http") else self.basis + pfad
        req = urllib.request.Request(url, data=koerper, method=methode, headers=headers)
        try:
            r = OPENER.open(req)
        except urllib.error.HTTPError as f:
            r = f
        for h in r.headers.get_all("Set-Cookie") or []:
            c = SimpleCookie(h)
            for k, m in c.items():
                if m.value:
                    self.cookies[k] = m.value
                else:
                    self.cookies.pop(k, None)
        inhalt = r.read()
        return r.status, r.headers, inhalt

    def form(self, pfad, daten):
        return self.anfrage("POST", pfad, daten, {"Content-Type": "application/x-www-form-urlencoded"})

    def registrieren(self, uris=(REDIRECT,)):
        status, _, k = self.anfrage("POST", "/register", {"client_name": "Claude", "redirect_uris": list(uris)})
        self.assertEqual(status, 201, k)
        return json.loads(k)["client_id"]

    def auth_params(self, client_id):
        self.verifier = secrets.token_urlsafe(48)
        return {"response_type": "code", "client_id": client_id, "redirect_uri": REDIRECT, "state": "xyz",
                "code_challenge": pkce_s256(self.verifier), "code_challenge_method": "S256", "scope": "konnektor"}

    def anmelden(self, weiter="/"):
        self.anfrage("GET", "/anmelden?weiter=" + quote(weiter, safe=""))
        return self.form("/anmelden", {"email": "a@example.com", "passwort": "geheim-geheim-1",
                                       "weiter": weiter, "csrf": self.cookies[plugin_api.LOGIN_CSRF_COOKIE]})

    def csrf_von(self, html):
        start = html.index('name="csrf" value="') + len('name="csrf" value="')
        return html[start:html.index('"', start)]

    def token_holen(self):
        cid = self.registrieren()
        params = self.auth_params(cid)
        self.anmelden()
        _, _, seite = self.anfrage("GET", "/authorize?" + urlencode(params))
        daten = dict(params, csrf=self.csrf_von(seite.decode()), entscheidung="erlauben")
        daten.pop("response_type")
        _, h, _ = self.form("/authorize", daten)
        code = parse_qs(urlsplit(h["Location"]).query)["code"][0]
        status, _, k = self.form("/token", {"grant_type": "authorization_code", "code": code, "client_id": cid,
                                            "redirect_uri": REDIRECT, "code_verifier": self.verifier})
        self.assertEqual(status, 200, k)
        self.client_id = cid
        return json.loads(k)

    def rpc(self, token, nachricht):
        return self.anfrage("POST", "/mcp", nachricht, {"Authorization": f"Bearer {token}",
                                                        "Accept": "application/json, text/event-stream"})

    def tool(self, token, name, args=None):
        status, _, k = self.rpc(token, {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                        "params": {"name": name, "arguments": args or {}}})
        self.assertEqual(status, 200, k)
        return json.loads(k)["result"]


class SicherheitTests(unittest.TestCase):
    def test_herkunft(self):
        self.assertEqual(herkunft(REDIRECT), "https://claude.ai")
        self.assertEqual(herkunft("http://localhost:6274/cb"), "http://localhost:6274")
        self.assertIsNone(herkunft("javascript:alert(1)"))

    def test_redirect_uri(self):
        hosts = ("claude.ai", "localhost", "127.0.0.1")
        self.assertTrue(redirect_uri_gueltig(REDIRECT, hosts))
        self.assertTrue(redirect_uri_gueltig("http://127.0.0.1:33418/callback", hosts))
        for schlecht in ("http://claude.ai/cb", "https://evil.example/cb", "https://claude.ai.evil.com/cb",
                         "https://user@claude.ai/cb", "https://claude.ai/cb#x", "https://claude.ai/a b",
                         "https://claude.ai/'; script-src *", "ftp://claude.ai/x"):
            self.assertFalse(redirect_uri_gueltig(schlecht, hosts), schlecht)

    def test_csp_enthaelt_redirect_herkunft(self):
        csp = plugin_api.zustimmung_csp(REDIRECT)
        self.assertIn("form-action 'self' https://claude.ai;", csp)


class OAuthTests(Basis):
    def test_metadaten(self):
        _, _, k = self.anfrage("GET", "/.well-known/oauth-authorization-server")
        meta = json.loads(k)
        self.assertEqual(meta["registration_endpoint"], self.basis + "/register")
        self.assertEqual(meta["code_challenge_methods_supported"], ["S256"])
        _, _, k = self.anfrage("GET", "/.well-known/oauth-protected-resource/mcp")
        self.assertEqual(json.loads(k)["resource"], self.basis + "/mcp")

    def test_registrierung_lehnt_fremde_redirects_ab(self):
        status, _, _ = self.anfrage("POST", "/register", {"redirect_uris": ["https://evil.example/cb"]})
        self.assertEqual(status, 400)

    def test_nicht_angemeldet_fuehrt_zur_anmeldung_und_zurueck(self):
        cid = self.registrieren()
        pfad = "/authorize?" + urlencode(self.auth_params(cid))
        status, h, _ = self.anfrage("GET", pfad)
        self.assertEqual(status, 303)
        self.assertTrue(h["Location"].startswith("/anmelden?weiter="))
        weiter = parse_qs(urlsplit(h["Location"]).query)["weiter"][0]
        self.assertEqual(weiter, pfad)
        status, h, _ = self.anmelden(weiter)
        self.assertEqual(status, 303)
        self.assertEqual(h["Location"], pfad)  # automatisch zurück zur Zustimmung
        status, h, seite = self.anfrage("GET", h["Location"])
        self.assertEqual(status, 200)
        self.assertIn("Verbinden", seite.decode())

    def test_anmeldung_kein_offener_redirect(self):
        _, h, _ = self.anmelden("//evil.example/x")
        self.assertEqual(h["Location"], "/")

    def test_zustimmungsseite_csp_erlaubt_rueckleitung(self):
        cid = self.registrieren()
        self.anmelden()
        status, h, _ = self.anfrage("GET", "/authorize?" + urlencode(self.auth_params(cid)))
        self.assertEqual(status, 200)
        self.assertIn("form-action 'self' https://claude.ai;", h["Content-Security-Policy"])

    def test_falsche_redirect_uri_wird_nicht_weitergeleitet(self):
        cid = self.registrieren()
        params = dict(self.auth_params(cid), redirect_uri="https://claude.ai/anders")
        status, h, _ = self.anfrage("GET", "/authorize?" + urlencode(params))
        self.assertEqual(status, 400)
        self.assertIsNone(h["Location"])

    def test_vollstaendiger_ablauf_und_refresh(self):
        tokens = self.token_holen()
        self.assertEqual(tokens["token_type"], "Bearer")
        status, _, k = self.form("/token", {"grant_type": "refresh_token", "client_id": self.client_id,
                                            "refresh_token": tokens["refresh_token"]})
        self.assertEqual(status, 200, k)
        # altes Refresh-Token ist verbraucht
        status, _, _ = self.form("/token", {"grant_type": "refresh_token", "client_id": self.client_id,
                                            "refresh_token": tokens["refresh_token"]})
        self.assertEqual(status, 400)

    def test_csrf_und_pkce(self):
        cid = self.registrieren()
        params = self.auth_params(cid)
        self.anmelden()
        daten = dict(params, csrf="falsch", entscheidung="erlauben")
        status, _, _ = self.form("/authorize", daten)
        self.assertEqual(status, 403)
        _, _, seite = self.anfrage("GET", "/authorize?" + urlencode(params))
        daten["csrf"] = self.csrf_von(seite.decode())
        _, h, _ = self.form("/authorize", daten)
        code = parse_qs(urlsplit(h["Location"]).query)["code"][0]
        status, _, _ = self.form("/token", {"grant_type": "authorization_code", "code": code, "client_id": cid,
                                            "redirect_uri": REDIRECT, "code_verifier": "falsch" * 8})
        self.assertEqual(status, 400)

    def test_ablehnen(self):
        cid = self.registrieren()
        params = self.auth_params(cid)
        self.anmelden()
        _, _, seite = self.anfrage("GET", "/authorize?" + urlencode(params))
        _, h, _ = self.form("/authorize", dict(params, csrf=self.csrf_von(seite.decode()), entscheidung="ablehnen"))
        q = parse_qs(urlsplit(h["Location"]).query)
        self.assertEqual(q["error"], ["access_denied"])
        self.assertEqual(q["state"], ["xyz"])

    def test_unbenutzte_clients_werden_nach_24h_entfernt_und_limit(self):
        alt = self.registrieren()
        self.app.db.ausfuehren("UPDATE oauth_clients SET erstellt = ? WHERE client_id = ?", (jetzt() - 25 * 3600, alt))
        self.app.einst.max_clients = 2
        self.registrieren()
        self.assertIsNone(self.app.db.eins("SELECT 1 FROM oauth_clients WHERE client_id = ?", (alt,)))
        self.registrieren()
        status, _, _ = self.anfrage("POST", "/register", {"redirect_uris": [REDIRECT]})
        self.assertEqual(status, 503)

    def test_registrierung_ratenbegrenzt(self):
        self.app.begrenzer.limits["register"] = (2, 3600)
        self.registrieren()
        self.registrieren()
        status, _, _ = self.anfrage("POST", "/register", {"redirect_uris": [REDIRECT]})
        self.assertEqual(status, 429)


class McpTests(Basis):
    def setUp(self):
        super().setUp()
        self.token = self.token_holen()["access_token"]
        self.app.db.ausfuehren("INSERT INTO abos VALUES ('u1', 'aktiv', NULL)")

    def test_ohne_token_401_mit_metadaten(self):
        status, h, _ = self.anfrage("POST", "/mcp", {"jsonrpc": "2.0", "id": 1, "method": "ping"})
        self.assertEqual(status, 401)
        self.assertIn("resource_metadata=", h["WWW-Authenticate"])

    def test_initialize_tools_und_notifications(self):
        _, _, k = self.rpc(self.token, {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                                        "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                                                   "clientInfo": {"name": "t", "version": "1"}}})
        self.assertEqual(json.loads(k)["result"]["protocolVersion"], "2025-06-18")
        status, _, _ = self.rpc(self.token, {"jsonrpc": "2.0", "method": "notifications/initialized"})
        self.assertEqual(status, 202)
        status, _, _ = self.rpc(self.token, {"jsonrpc": "2.0", "method": "notifications/unbekannt"})
        self.assertEqual(status, 202)
        _, _, k = self.rpc(self.token, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        namen = {t["name"] for t in json.loads(k)["result"]["tools"]}
        self.assertTrue({"list_brands", "upload_image", "upload_video", "create_draft", "get_draft_status",
                         "list_drafts", "update_draft", "delete_draft", "list_hashtag_sets", "get_report"} <= namen)
        self.assertFalse(any("publish" in n for n in namen))

    def test_batch(self):
        status, _, k = self.rpc(self.token, [{"jsonrpc": "2.0", "id": 1, "method": "ping"},
                                             {"jsonrpc": "2.0", "method": "notifications/initialized"},
                                             {"jsonrpc": "2.0", "id": 2, "method": "gibtsnicht"}, 5])
        self.assertEqual(status, 200)
        antworten = json.loads(k)
        self.assertEqual(len(antworten), 3)
        self.assertEqual(antworten[1]["error"]["code"], -32601)
        self.assertEqual(antworten[2]["error"]["code"], -32600)
        status, _, _ = self.rpc(self.token, [{"jsonrpc": "2.0", "method": "notifications/initialized"}])
        self.assertEqual(status, 202)
        status, _, _ = self.rpc(self.token, [])
        self.assertEqual(status, 400)

    def test_ohne_abo_verbindung_ok_aber_werkzeug_fehler(self):
        self.app.db.ausfuehren("UPDATE abos SET status = 'inaktiv'")
        status, _, _ = self.rpc(self.token, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        self.assertEqual(status, 200)
        r = self.tool(self.token, "list_brands")
        self.assertTrue(r["isError"])
        self.assertIn("Kein aktives Abo", r["content"][0]["text"])

    def test_entwurf_ablauf(self):
        self.assertEqual(self.tool(self.token, "list_brands")["structuredContent"]["brands"][0]["brand_id"], "b1")
        bild = self.tool(self.token, "upload_image", {"brand_id": "b1", "filename": "a.png", "content_type": "image/png",
                                                       "data_base64": base64.b64encode(PNG).decode()})
        mid = bild["structuredContent"]["media_id"]
        self.app.db.ausfuehren("INSERT INTO hashtag_sets VALUES ('h1', 'u1', 'b1', 'Sommer', ?)",
                               (json.dumps(["sommer", "kaffee"]),))
        sets = self.tool(self.token, "list_hashtag_sets", {"brand_id": "b1"})["structuredContent"]
        self.assertEqual(sets["hashtag_sets"][0]["hashtags"], ["sommer", "kaffee"])
        d = self.tool(self.token, "create_draft", {"brand_id": "b1", "platform": "instagram", "caption": "Hallo",
                                                   "media_ids": [mid], "hashtags": ["#Kaffee"], "hashtag_set_id": "h1"})
        self.assertFalse(d["isError"], d)
        entwurf = d["structuredContent"]
        self.assertEqual(entwurf["hashtags"], ["Kaffee", "sommer"])
        self.assertEqual(entwurf["status"], "entwurf")
        did = entwurf["draft_id"]
        self.assertEqual(self.tool(self.token, "get_draft_status", {"draft_id": did})["structuredContent"]["status"], "entwurf")
        neu = self.tool(self.token, "update_draft", {"draft_id": did, "caption": "Neu"})["structuredContent"]
        self.assertEqual(neu["caption"], "Neu")
        liste = self.tool(self.token, "list_drafts", {"brand_id": "b1"})["structuredContent"]
        self.assertEqual(liste["total"], 1)
        self.app.db.ausfuehren("UPDATE entwuerfe SET status = 'veroeffentlicht'")
        self.assertTrue(self.tool(self.token, "update_draft", {"draft_id": did, "caption": "x"})["isError"])
        self.assertTrue(self.tool(self.token, "delete_draft", {"draft_id": did})["isError"])
        self.app.db.ausfuehren("UPDATE entwuerfe SET status = 'abgelehnt'")
        self.assertTrue(self.tool(self.token, "delete_draft", {"draft_id": did})["structuredContent"]["deleted"])
        self.assertEqual(self.tool(self.token, "list_drafts")["structuredContent"]["total"], 0)

    def test_validierung(self):
        r = self.tool(self.token, "create_draft", {"brand_id": "b1", "platform": "instagram", "caption": "ohne Bild"})
        self.assertTrue(r["isError"])
        r = self.tool(self.token, "create_draft", {"brand_id": "b1", "platform": "linkedin", "caption": "x"})
        self.assertIn("nicht eingerichtet", r["content"][0]["text"])
        r = self.tool(self.token, "create_draft", {"brand_id": "fremd", "platform": "instagram", "caption": "x"})
        self.assertIn("Marke nicht gefunden", r["content"][0]["text"])
        r = self.tool(self.token, "upload_image", {"brand_id": "b1", "filename": "a.png", "content_type": "image/png",
                                                    "data_base64": base64.b64encode(b"kein bild").decode()})
        self.assertTrue(r["isError"])
        r = self.tool(self.token, "list_brands", {"unsinn": 1})
        self.assertTrue(r["isError"])

    def test_video_upload_url_und_reel(self):
        r = self.tool(self.token, "upload_video", {"brand_id": "b1", "filename": "r.mp4", "content_type": "video/mp4"})
        info = r["structuredContent"]
        self.assertEqual(info["status"], "wartet_auf_upload")
        d = self.tool(self.token, "create_draft", {"brand_id": "b1", "platform": "instagram", "format": "reel",
                                                   "caption": "x", "media_ids": [info["media_id"]]})
        self.assertIn("nicht bereit", d["content"][0]["text"])
        status, _, k = self.anfrage("PUT", info["upload_url"], roh=MP4, headers={"Content-Type": "video/mp4"})
        self.assertEqual(status, 200, k)
        status, _, _ = self.anfrage("PUT", info["upload_url"], roh=MP4, headers={"Content-Type": "video/mp4"})
        self.assertEqual(status, 404)  # einmalig
        d = self.tool(self.token, "create_draft", {"brand_id": "b1", "platform": "instagram", "format": "reel",
                                                   "caption": "Reel", "media_ids": [info["media_id"]]})
        self.assertFalse(d["isError"], d)
        status_m = self.tool(self.token, "get_media_status", {"media_id": info["media_id"]})["structuredContent"]
        self.assertEqual(status_m["status"], "bereit")

    def test_upload_url_falscher_inhalt(self):
        info = self.tool(self.token, "upload_image", {"brand_id": "b1", "filename": "a.png",
                                                      "content_type": "image/png"})["structuredContent"]
        status, _, _ = self.anfrage("PUT", info["upload_url"], roh=b"<html>" * 10, headers={"Content-Type": "image/png"})
        self.assertEqual(status, 400)
        self.assertEqual(self.tool(self.token, "get_media_status", {"media_id": info["media_id"]})
                         ["structuredContent"]["status"], "fehlerhaft")

    def test_bericht(self):
        for datum, reach, follower in (("2026-11-01", 100, 50), ("2026-11-10", 300, 60)):
            self.app.db.ausfuehren(
                "INSERT INTO statistiken (nutzer_id, marke_id, plattform, datum, beitrag, impressionen, reichweite, "
                "likes, follower) VALUES ('u1', 'b1', 'instagram', ?, ?, ?, ?, 5, ?)",
                (datum, "p-" + datum, reach * 2, reach, follower))
        r = self.tool(self.token, "get_report", {"brand_id": "b1", "from": "2026-11-01", "to": "2026-11-30"})
        b = r["structuredContent"]
        self.assertEqual(b["platforms"][0]["reach"], 400)
        self.assertEqual(b["followers"], {"instagram": 60})
        self.assertEqual(b["top_posts"][0]["reach"], 300)
        self.assertTrue(self.tool(self.token, "get_report", {"brand_id": "b1", "from": "kaputt"})["isError"])


if __name__ == "__main__":
    unittest.main()
