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
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import urllib.error
import urllib.request
from http.cookies import SimpleCookie
from urllib.parse import parse_qs, quote, urlencode, urlsplit

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from konnektor import abruf, plugin_api, pruefung, seite, werkzeuge  # noqa: E402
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
        # Kein direktes Veröffentlichen: nur Vorschau und Bestätigung mit Token.
        self.assertEqual({n for n in namen if "publish" in n}, {"publish_preview", "confirm_publish"})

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
        self.assertEqual(b["median_reach"], {"instagram": 200})
        self.assertEqual(b["top_posts"][0]["multiple"], 1.5)
        self.assertTrue(self.tool(self.token, "get_report", {"brand_id": "b1", "from": "kaputt"})["isError"])


class PruefungTests(unittest.TestCase):
    def test_unsichtbare_zeichen(self):
        text, n = pruefung.bereinigen("Hal\u200blo\ufeff Welt\u00ad")
        self.assertEqual((text, n), ("Hallo Welt", 3))
        familie = "\U0001F468\u200d\U0001F469"  # Emoji-Folge bleibt erhalten
        self.assertEqual(pruefung.bereinigen(familie), (familie, 0))

    def test_hinweise(self):
        codes = lambda h: {x["code"] for x in h}  # noqa: E731
        lang = "Hallo zusammen, " + "a" * 130
        h = pruefung.hinweise("instagram", lang + "\nKommentiere SOMMER und speichere den Beitrag.", ["fyp"],
                              ["mega"])
        self.assertEqual(codes(h), {"anfang_abgeschnitten", "begruessung_am_anfang", "fuell_hashtags",
                                    "mehrere_aufrufe"})
        h = pruefung.hinweise("instagram", "#neu Das ist mega gut", [], ["mega"])
        self.assertEqual(codes(h), {"hashtag_am_anfang", "markenstimme"})
        self.assertEqual(pruefung.hinweise("instagram", "Neuer Röstkaffee ab heute.", ["kaffee"]), [])
        self.assertTrue(pruefung.sichtbarer_anfang("x" * 200).endswith("…"))

    def test_hashtags_text_und_liste(self):
        self.assertEqual(pruefung.alle_hashtags("Neu #Kaffee und #wien", ["kaffee", "Sommer"]),
                         ["Kaffee", "wien", "Sommer"])


class AbrufTests(unittest.TestCase):
    def test_url_pruefen(self):
        hosts = ("canva.com",)
        self.assertEqual(abruf.url_pruefen("https://export-download.canva.com/a/b.png?x=1", hosts),
                         ("export-download.canva.com", "/a/b.png?x=1"))
        for schlecht in ("http://export-download.canva.com/a.png", "https://evilcanva.com/a.png",
                         "https://canva.com.evil.example/a.png", "https://user@canva.com/a.png",
                         "https://canva.com:8443/a.png", "https://canva.com/a b.png", "file:///etc/passwd"):
            with self.assertRaises(abruf.AbrufFehler, msg=schlecht):
                abruf.url_pruefen(schlecht, hosts)
        with self.assertRaises(abruf.AbrufFehler):
            abruf.url_pruefen("https://canva.com/a.png", ())

    def test_private_adresse_abgelehnt(self):
        original = abruf.socket.getaddrinfo
        abruf.socket.getaddrinfo = lambda *a, **k: [(2, 1, 6, "", ("10.0.0.5", 443))]
        try:
            with self.assertRaises(abruf.AbrufFehler):
                abruf.oeffentliche_adresse("intern.canva.com")
        finally:
            abruf.socket.getaddrinfo = original


class VeroeffentlichenTests(Basis):
    def setUp(self):
        super().setUp()
        self.token = self.token_holen()["access_token"]
        self.app.db.ausfuehren("INSERT INTO abos VALUES ('u1', 'aktiv', NULL)")
        bild = self.tool(self.token, "upload_image", {"brand_id": "b1", "filename": "a.png",
                                                      "content_type": "image/png",
                                                      "data_base64": base64.b64encode(PNG).decode()})
        self.mid = bild["structuredContent"]["media_id"]

    def entwurf(self, **extra):
        args = dict({"brand_id": "b1", "platform": "instagram", "caption": "Neue Bohnen\u200b aus Wien.",
                     "media_ids": [self.mid]}, **extra)
        r = self.tool(self.token, "create_draft", args)
        self.assertFalse(r["isError"], r)
        return r["structuredContent"]

    def test_entwurf_bereinigt_und_hinweise(self):
        d = self.entwurf(hashtags=["fyp"])
        self.assertEqual(d["caption"], "Neue Bohnen aus Wien.")
        codes = [w["code"] for w in d["warnings"]]
        self.assertEqual(codes[0], "unsichtbare_zeichen")
        self.assertIn("fuell_hashtags", codes)
        self.assertEqual(d["visible_start"], "Neue Bohnen aus Wien.")

    def test_instagram_hoechstens_fuenf_hashtags(self):
        r = self.tool(self.token, "create_draft", {"brand_id": "b1", "platform": "instagram",
                                                   "caption": "Neu #eins #zwei", "media_ids": [self.mid],
                                                   "hashtags": ["drei", "vier", "fuenf", "sechs"]})
        self.assertTrue(r["isError"])
        self.assertIn("max. 5", r["content"][0]["text"])
        d = self.entwurf(hashtags=["eins", "zwei", "drei", "vier", "fuenf"])
        self.assertEqual(len(d["hashtags"]), 5)

    def test_markenstimme(self):
        r = self.tool(self.token, "get_brand_voice", {"brand_id": "b1"})["structuredContent"]
        self.assertIsNone(r["voice"])
        r = self.tool(self.token, "set_brand_voice", {"brand_id": "b1", "tone": "ruhig, trocken",
                                                      "words_avoid": ["mega"], "emoji": "selten"})
        self.assertFalse(r["isError"], r)
        self.assertEqual(self.tool(self.token, "get_brand_voice", {"brand_id": "b1"})["structuredContent"]
                         ["voice"]["words_avoid"], ["mega"])
        d = self.entwurf(caption="Mega Bohnen aus Wien.")
        self.assertIn("markenstimme", [w["code"] for w in d["warnings"]])
        self.assertTrue(self.tool(self.token, "set_brand_voice", {"brand_id": "b1", "emoji": "immer"})["isError"])
        r = self.tool(self.token, "set_brand_voice", {"brand_id": "b1", "tone_preset": "premium"})
        self.assertEqual(r["structuredContent"]["voice"], {"tone_preset": "premium"})
        self.assertTrue(self.tool(self.token, "set_brand_voice", {"brand_id": "b1", "tone_preset": "laut"})["isError"])
        self.assertTrue(self.tool(self.token, "set_brand_voice", {"brand_id": "b1"})["isError"])
        self.assertTrue(self.tool(self.token, "set_brand_voice", {"brand_id": "fremd", "tone": "x"})["isError"])

    def test_vorschau_und_bestaetigung(self):
        d = self.entwurf()
        did = d["draft_id"]
        self.assertTrue(self.tool(self.token, "confirm_publish",
                                  {"draft_id": did, "confirmation_token": "geraten"})["isError"])
        v = self.tool(self.token, "publish_preview", {"draft_id": did})["structuredContent"]
        self.assertEqual(v["preview"]["caption"], "Neue Bohnen aus Wien.")
        self.assertEqual(v["preview"]["brand_name"], "Café Nord")
        self.assertEqual(v["preview"]["publish_time"], "sofort nach Bestätigung")
        self.assertFalse(v["connected"])
        self.assertIn("nicht_angebunden", [w["code"] for w in v["warnings"]])
        self.assertEqual(self.tool(self.token, "get_draft_status", {"draft_id": did})
                         ["structuredContent"]["status"], "entwurf")  # Vorschau ändert nichts
        r = self.tool(self.token, "confirm_publish", {"draft_id": did, "confirmation_token": v["confirmation_token"]})
        self.assertFalse(r["isError"], r)
        self.assertEqual(r["structuredContent"]["status"], "geplant")
        self.assertIn("nicht angebunden", r["structuredContent"]["message"])
        self.assertEqual(self.app.db.eins("SELECT adapter FROM uebergaben WHERE entwurf_id = ?", (did,))["adapter"],
                         "lokal")
        # Token wirkt nur einmal, geplante Entwürfe sind gesperrt.
        self.assertTrue(self.tool(self.token, "confirm_publish",
                                  {"draft_id": did, "confirmation_token": v["confirmation_token"]})["isError"])
        self.assertTrue(self.tool(self.token, "publish_preview", {"draft_id": did})["isError"])

    def test_aenderung_nach_vorschau_braucht_neue_vorschau(self):
        did = self.entwurf()["draft_id"]
        v = self.tool(self.token, "publish_preview", {"draft_id": did})["structuredContent"]
        self.tool(self.token, "update_draft", {"draft_id": did, "caption": "Anderer Text."})
        r = self.tool(self.token, "confirm_publish", {"draft_id": did, "confirmation_token": v["confirmation_token"]})
        self.assertTrue(r["isError"])
        # Inhalt direkt in der Datenbank geändert: Hash passt nicht mehr.
        v = self.tool(self.token, "publish_preview", {"draft_id": did})["structuredContent"]
        self.app.db.ausfuehren("UPDATE entwuerfe SET text = 'manipuliert' WHERE id = ?", (did,))
        r = self.tool(self.token, "confirm_publish", {"draft_id": did, "confirmation_token": v["confirmation_token"]})
        self.assertIn("geändert", r["content"][0]["text"])

    def test_abgelaufene_vorschau_und_vergangener_zeitpunkt(self):
        did = self.entwurf()["draft_id"]
        v = self.tool(self.token, "publish_preview", {"draft_id": did})["structuredContent"]
        self.app.db.ausfuehren("UPDATE vorschauen SET ablauf = 1")
        r = self.tool(self.token, "confirm_publish", {"draft_id": did, "confirmation_token": v["confirmation_token"]})
        self.assertIn("abgelaufen", r["content"][0]["text"])
        did2 = self.entwurf(scheduled_at="2020-01-01T10:00:00+00:00")["draft_id"]
        self.assertIn("Vergangenheit", self.tool(self.token, "publish_preview", {"draft_id": did2})
                      ["content"][0]["text"])

    def test_fremder_nutzer_kann_nicht_bestaetigen(self):
        did = self.entwurf()["draft_id"]
        v = self.tool(self.token, "publish_preview", {"draft_id": did})["structuredContent"]
        fremd = werkzeuge.Werkzeuge(self.app, "u2")
        with self.assertRaises(werkzeuge.WerkzeugFehler):
            fremd.aufrufen("confirm_publish", {"draft_id": did, "confirmation_token": v["confirmation_token"]})

    def test_bild_von_url(self):
        original = abruf._holen
        abruf._holen = lambda host, pfad, max_bytes: PNG
        try:
            r = self.tool(self.token, "upload_image", {"brand_id": "b1", "filename": "design.png",
                                                       "content_type": "image/png",
                                                       "source_url": "https://export-download.canva.com/x.png"})
            self.assertEqual(r["structuredContent"]["status"], "bereit", r)
            r = self.tool(self.token, "upload_image", {"brand_id": "b1", "filename": "d.png",
                                                       "content_type": "image/png",
                                                       "source_url": "https://evil.example/x.png"})
            self.assertIn("nicht freigegeben", r["content"][0]["text"])
            abruf._holen = lambda host, pfad, max_bytes: b"<html>kein Bild</html>"
            r = self.tool(self.token, "upload_image", {"brand_id": "b1", "filename": "d.png",
                                                       "content_type": "image/png",
                                                       "source_url": "https://www.canva.com/x.png"})
            self.assertTrue(r["isError"])
        finally:
            abruf._holen = original


class ProfilTests(unittest.TestCase):
    def test_volles_profil(self):
        r = pruefung.profil_bewerten("Café Nord | Kaffee Wien", "Röstkaffee aus Wien für dein Frühstück.\n"
                                     "Tisch reservieren ↓", link="https://example.com", has_profile_photo=True,
                                     pinned_posts=3, highlights=["Angebot", "Über uns", "Bewertungen"],
                                     posts_last_30_days=9, keywords=["kaffee"])
        self.assertEqual(r["score"], 100)
        self.assertEqual(r["fix_first"], [])

    def test_schwaches_profil(self):
        r = pruefung.profil_bewerten("Café Nord", "Hallo und willkommen!")
        self.assertLess(r["score"], 40)
        self.assertEqual(len(r["fix_first"]), 3)
        self.assertIn("Namensfeld", " ".join(p["note"] for p in r["items"] if p["item"] == "name_field"))


class FakeSeite(BaseHTTPRequestHandler):
    anfragen = []
    antwort = (200, {"warnings": [{"code": "testlauf_ok", "message": "Testlauf ok"}]})

    def do_POST(self):
        koerper = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        FakeSeite.anfragen.append((self.path, dict(self.headers), koerper))
        status, daten = FakeSeite.antwort
        roh = json.dumps(daten).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(roh)))
        self.end_headers()
        self.wfile.write(roh)

    def log_message(self, *a):
        pass


class HttpAdapterTests(Basis):
    def setUp(self):
        super().setUp()
        self.seite_server = ThreadingHTTPServer(("127.0.0.1", 0), FakeSeite)
        threading.Thread(target=self.seite_server.serve_forever, daemon=True).start()
        FakeSeite.anfragen = []
        einst = self.app.einst
        einst.seite_url = f"http://127.0.0.1:{self.seite_server.server_address[1]}"
        einst.seite_schluessel = "test-schluessel-123"
        self.app.seite = seite.adapter_erstellen("http", einst)
        self.token = self.token_holen()["access_token"]
        self.app.db.ausfuehren("INSERT INTO abos VALUES ('u1', 'aktiv', NULL)")
        bild = self.tool(self.token, "upload_image", {"brand_id": "b1", "filename": "a.png",
                                                      "content_type": "image/png",
                                                      "data_base64": base64.b64encode(PNG).decode()})
        self.mid = bild["structuredContent"]["media_id"]
        self.did = self.tool(self.token, "create_draft", {"brand_id": "b1", "platform": "instagram",
                                                         "caption": "Neue Bohnen.", "media_ids": [self.mid]}
                             )["structuredContent"]["draft_id"]

    def tearDown(self):
        self.seite_server.shutdown()
        self.seite_server.server_close()
        super().tearDown()

    def test_vorschau_einplanen_und_medienabruf(self):
        FakeSeite.antwort = (200, {"warnings": [{"code": "testlauf_ok", "message": "Testlauf ok"}]})
        v = self.tool(self.token, "publish_preview", {"draft_id": self.did})["structuredContent"]
        self.assertTrue(v["connected"])
        self.assertIn("testlauf_ok", [w["code"] for w in v["warnings"]])
        pfad, headers, koerper = FakeSeite.anfragen[-1]
        self.assertEqual(pfad, "/api/konnektor/v1/vorschau")
        self.assertEqual(headers["Authorization"], "Bearer test-schluessel-123")
        self.assertEqual(koerper["account_email"], "a@example.com")
        url = koerper["post"]["media"][0]["url"]
        status, h, inhalt = self.anfrage("GET", url)
        self.assertEqual((status, inhalt, h["Content-Type"]), (200, PNG, "image/png"))
        status, _, _ = self.anfrage("GET", url.replace("sig=", "sig=0"))
        self.assertEqual(status, 403)
        FakeSeite.antwort = (200, {"external_id": "smz-42", "message": "Geplant für Montag."})
        r = self.tool(self.token, "confirm_publish", {"draft_id": self.did,
                                                      "confirmation_token": v["confirmation_token"]})
        self.assertFalse(r["isError"], r)
        self.assertEqual(r["structuredContent"]["external_id"], "smz-42")
        pfad, headers, _ = FakeSeite.anfragen[-1]
        self.assertEqual(pfad, "/api/konnektor/v1/einplanen")
        self.assertEqual(headers["Idempotency-Key"], self.did)

    def test_fehler_der_seite(self):
        FakeSeite.antwort = (200, {})
        v = self.tool(self.token, "publish_preview", {"draft_id": self.did})["structuredContent"]
        FakeSeite.antwort = (422, {"error": "Instagram-Konto nicht verbunden"})
        r = self.tool(self.token, "confirm_publish", {"draft_id": self.did,
                                                      "confirmation_token": v["confirmation_token"]})
        self.assertTrue(r["isError"])
        self.assertIn("Instagram-Konto nicht verbunden", r["content"][0]["text"])
        self.assertEqual(self.tool(self.token, "get_draft_status", {"draft_id": self.did})
                         ["structuredContent"]["status"], "entwurf")

    def test_konfiguration(self):
        with self.assertRaises(ValueError):
            seite.adapter_erstellen("http", Einstellungen(seite_url="http://example.com", seite_schluessel="x"))
        with self.assertRaises(ValueError):
            seite.adapter_erstellen("http", Einstellungen(seite_url="https://example.com"))
        with self.assertRaises(ValueError):
            seite.adapter_erstellen("gibtsnicht")


if __name__ == "__main__":
    unittest.main()
