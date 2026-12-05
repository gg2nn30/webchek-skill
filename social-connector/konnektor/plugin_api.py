"""OAuth 2.1 für den MCP-Konnektor: Metadaten, Client-Registrierung,
Anmeldung, Zustimmungsseite und Token-Endpunkt."""

from __future__ import annotations

import json
from urllib.parse import quote, urlencode, urlsplit, urlunsplit, parse_qsl

from . import web
from .sicherheit import (gleich, herkunft, jetzt, passwort_pruefen, pkce_s256,
                         redirect_uri_gueltig, sha256, zufall)
from .web import e

SCOPE = "konnektor"
SITZUNGS_COOKIE = "konnektor_sitzung"
LOGIN_CSRF_COOKIE = "konnektor_login_csrf"
OAUTH_PARAMS = ("client_id", "redirect_uri", "state", "code_challenge",
                "code_challenge_method", "scope", "resource")


# --- Metadaten ----------------------------------------------------------------

def as_metadaten(app, anfrage):
    b = app.einst.basis_url
    return web.json_antwort({
        "issuer": b,
        "authorization_endpoint": f"{b}/authorize",
        "token_endpoint": f"{b}/token",
        "registration_endpoint": f"{b}/register",
        "response_types_supported": ["code"],
        "grant_types_supported": ["authorization_code", "refresh_token"],
        "code_challenge_methods_supported": ["S256"],
        "token_endpoint_auth_methods_supported": ["none"],
        "scopes_supported": [SCOPE],
    })


def resource_metadaten(app, anfrage):
    b = app.einst.basis_url
    return web.json_antwort({
        "resource": f"{b}/mcp",
        "authorization_servers": [b],
        "bearer_methods_supported": ["header"],
        "scopes_supported": [SCOPE],
    })


# --- Aufräumen ----------------------------------------------------------------

def aufraeumen(app) -> None:
    """Entfernt abgelaufene Daten und Client-Registrierungen, die nach
    ``client_ttl`` (Standard 24 h) noch nie ein Token erhalten haben."""
    t = jetzt()
    db = app.db
    db.ausfuehren("DELETE FROM oauth_clients WHERE token_ausgestellt = 0 AND erstellt < ?",
                  (t - app.einst.client_ttl,))
    db.ausfuehren("DELETE FROM auth_codes WHERE ablauf < ?", (t,))
    db.ausfuehren("DELETE FROM tokens WHERE ablauf < ?", (t,))
    db.ausfuehren("DELETE FROM sitzungen WHERE ablauf < ?", (t,))
    app.medien_aufraeumen()


# --- Dynamische Client-Registrierung (RFC 7591) -----------------------------

def _oauth_fehler(code: str, beschreibung: str, status: int = 400):
    return web.json_antwort({"error": code, "error_description": beschreibung}, status)


def register_post(app, anfrage):
    if not app.begrenzer.erlaubt("register", anfrage.client_ip):
        return _oauth_fehler("too_many_requests", "Zu viele Registrierungen, später erneut versuchen.", 429)
    try:
        daten = json.loads(anfrage.koerper(16 * 1024) or b"{}")
    except (ValueError, web.ZuGross):
        return _oauth_fehler("invalid_client_metadata", "Ungültiges JSON.")
    if not isinstance(daten, dict):
        return _oauth_fehler("invalid_client_metadata", "Objekt erwartet.")
    uris = daten.get("redirect_uris")
    if not isinstance(uris, list) or not 1 <= len(uris) <= 5:
        return _oauth_fehler("invalid_redirect_uri", "1 bis 5 redirect_uris erforderlich.")
    for uri in uris:
        if not redirect_uri_gueltig(uri, app.einst.redirect_hosts):
            return _oauth_fehler("invalid_redirect_uri", f"Redirect-URI nicht erlaubt: {str(uri)[:200]}")
    methode = daten.get("token_endpoint_auth_method", "none")
    if methode != "none":
        return _oauth_fehler("invalid_client_metadata", "Nur öffentliche Clients (token_endpoint_auth_method=none).")
    name = str(daten.get("client_name") or "Unbekannter Client")[:100]

    aufraeumen(app)
    anzahl = app.db.eins("SELECT COUNT(*) AS n FROM oauth_clients")["n"]
    if anzahl >= app.einst.max_clients:
        return _oauth_fehler("temporarily_unavailable", "Registrierung derzeit voll.", 503)

    client_id = "c_" + zufall(18)
    t = jetzt()
    app.db.ausfuehren(
        "INSERT INTO oauth_clients (client_id, name, redirect_uris, erstellt) VALUES (?, ?, ?, ?)",
        (client_id, name, json.dumps(uris), t))
    return web.json_antwort({
        "client_id": client_id,
        "client_id_issued_at": t,
        "client_name": name,
        "redirect_uris": uris,
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "token_endpoint_auth_method": "none",
    }, 201)


# --- Sitzungen ------------------------------------------------------------------

def sitzung(app, anfrage):
    token = anfrage.cookies.get(SITZUNGS_COOKIE)
    if not token:
        return None
    return app.db.eins(
        "SELECT s.nutzer_id, s.csrf, n.email FROM sitzungen s JOIN nutzer n ON n.id = s.nutzer_id "
        "WHERE s.token_hash = ? AND s.ablauf > ?", (sha256(token), jetzt()))


def _cookie(app, name, wert, max_age):
    teile = [f"{name}={wert}", "Path=/", "HttpOnly", "SameSite=Lax", f"Max-Age={max_age}"]
    if app.einst.sicher:
        teile.append("Secure")
    return "; ".join(teile)


def _sicheres_ziel(weiter: str | None) -> str:
    """Nur relative Pfade auf diesem Server (kein offener Redirect)."""
    if not weiter or not weiter.startswith("/") or weiter.startswith("//") or "\\" in weiter:
        return "/"
    if any(ord(z) < 32 for z in weiter):
        return "/"
    return weiter


CSP_SELF = ("default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; "
            "frame-ancestors 'none'; base-uri 'none'")


def _login_seite(weiter: str, csrf: str, fehler: str = ""):
    hinweis = f'<p class="fehler">{e(fehler)}</p>' if fehler else ""
    inhalt = f"""<h1>Anmelden</h1>{hinweis}
<form method="post" action="/anmelden" class="box">
<input type="hidden" name="weiter" value="{e(weiter)}">
<input type="hidden" name="csrf" value="{e(csrf)}">
<label for="email">E-Mail</label><input id="email" name="email" type="email" autocomplete="username" required>
<label for="passwort">Passwort</label><input id="passwort" name="passwort" type="password" autocomplete="current-password" required>
<button class="primaer" type="submit">Anmelden</button>
</form>
<p><small>Nach der Anmeldung geht es automatisch zur Verbindung zurück.</small></p>"""
    return inhalt


def anmelden_get(app, anfrage):
    weiter = _sicheres_ziel(anfrage.query.get("weiter"))
    csrf = zufall(16)
    a = web.html_antwort("Anmelden", _login_seite(weiter, csrf), CSP_SELF)
    a.header("Set-Cookie", _cookie(app, LOGIN_CSRF_COOKIE, csrf, 3600))
    return a


def anmelden_post(app, anfrage):
    form = anfrage.formular()
    weiter = _sicheres_ziel(form.get("weiter"))
    csrf_cookie = anfrage.cookies.get(LOGIN_CSRF_COOKIE, "")
    if not csrf_cookie or not gleich(csrf_cookie, form.get("csrf", "")):
        return web.html_antwort("Anmelden", _login_seite(weiter, csrf_cookie or zufall(16),
                                "Sitzung abgelaufen, bitte erneut versuchen."), CSP_SELF, 400)
    if not app.begrenzer.erlaubt("anmelden", anfrage.client_ip):
        return web.html_antwort("Anmelden", _login_seite(weiter, csrf_cookie,
                                "Zu viele Versuche. Bitte später erneut versuchen."), CSP_SELF, 429)
    nutzer = app.db.eins("SELECT id, pw_hash FROM nutzer WHERE email = ?",
                         (form.get("email", "").strip().lower(),))
    if not nutzer or not passwort_pruefen(form.get("passwort", ""), nutzer["pw_hash"]):
        return web.html_antwort("Anmelden", _login_seite(weiter, csrf_cookie,
                                "E-Mail oder Passwort falsch."), CSP_SELF, 401)
    token = zufall(32)
    app.db.ausfuehren("INSERT INTO sitzungen (token_hash, nutzer_id, csrf, ablauf) VALUES (?, ?, ?, ?)",
                      (sha256(token), nutzer["id"], zufall(24), jetzt() + app.einst.sitzung_ttl))
    a = web.weiterleitung(weiter)
    a.header("Set-Cookie", _cookie(app, SITZUNGS_COOKIE, token, app.einst.sitzung_ttl))
    a.header("Set-Cookie", _cookie(app, LOGIN_CSRF_COOKIE, "", 0))
    return a


# --- Zustimmung (/authorize) -------------------------------------------------------

class _Ungueltig(Exception):
    """Fehler, der nicht an den Client zurückgeleitet werden darf."""


def _anfrage_pruefen(app, p: dict):
    client = app.db.eins("SELECT * FROM oauth_clients WHERE client_id = ?", (p.get("client_id", ""),))
    if not client:
        raise _Ungueltig("Unbekannter Client. Bitte die Verbindung in Claude bzw. ChatGPT neu starten.")
    redirect_uri = p.get("redirect_uri", "")
    if redirect_uri not in json.loads(client["redirect_uris"]):
        raise _Ungueltig("Redirect-URI passt nicht zur Registrierung.")
    if not redirect_uri_gueltig(redirect_uri, app.einst.redirect_hosts) or not herkunft(redirect_uri):
        raise _Ungueltig("Redirect-URI nicht erlaubt.")
    return client, redirect_uri


def _mit_parametern(uri: str, params: dict) -> str:
    teile = urlsplit(uri)
    query = parse_qsl(teile.query, keep_blank_values=True) + [(k, v) for k, v in params.items() if v]
    return urlunsplit((teile.scheme, teile.netloc, teile.path, urlencode(query), ""))


def _fehler_seite(text: str, status: int = 400):
    return web.html_antwort("Verbindung nicht möglich",
                            f"<h1>Verbindung nicht möglich</h1><p class=\"fehler\">{e(text)}</p>",
                            CSP_SELF, status)


def zustimmung_csp(redirect_uri: str) -> str:
    """CSP der Zustimmungsseite.

    ``form-action`` muss neben 'self' die Herkunft des Redirect-Ziels enthalten,
    weil Chrome die Direktive auch auf die 303-Weiterleitung nach dem Absenden
    anwendet. Mit nur 'self' scheitert „Verbinden“ beim Rücksprung zu claude.ai.
    """
    ziel = herkunft(redirect_uri)
    form_action = "'self'" + (f" {ziel}" if ziel else "")
    return ("default-src 'none'; style-src 'unsafe-inline'; "
            f"form-action {form_action}; frame-ancestors 'none'; base-uri 'none'")


def zustimmung_get(app, anfrage):
    p = anfrage.query
    try:
        client, redirect_uri = _anfrage_pruefen(app, p)
    except _Ungueltig as fehler:
        return _fehler_seite(str(fehler))

    state = p.get("state", "")
    if p.get("response_type") != "code":
        return web.weiterleitung(_mit_parametern(redirect_uri, {"error": "unsupported_response_type", "state": state}))
    if p.get("code_challenge_method") != "S256" or not 43 <= len(p.get("code_challenge", "")) <= 128:
        return web.weiterleitung(_mit_parametern(redirect_uri, {
            "error": "invalid_request", "error_description": "PKCE mit S256 erforderlich", "state": state}))

    s = sitzung(app, anfrage)
    if not s:
        # Nach der Anmeldung automatisch zu genau dieser Zustimmungsseite zurück.
        return web.weiterleitung("/anmelden?weiter=" + quote(anfrage.pfad_mit_query, safe=""))

    versteckt = "".join(
        f'<input type="hidden" name="{k}" value="{e(p.get(k, ""))}">' for k in OAUTH_PARAMS)
    inhalt = f"""<h1>{e(client["name"])} verbinden?</h1>
<div class="box">
<p><strong>{e(client["name"])}</strong> möchte für <strong>{e(s["email"])}</strong> zugreifen auf:</p>
<ul><li>Marken, Hashtag-Sets und Statistiken lesen</li>
<li>Bilder und Videos hochladen</li>
<li>Entwürfe anlegen, bearbeiten und löschen</li></ul>
<p><small>Veröffentlichen kann der Client nicht. Die Freigabe bleibt bei dir.</small></p>
<p><small>Rücksprung nach: {e(herkunft(redirect_uri))}</small></p>
<form method="post" action="/authorize">
{versteckt}<input type="hidden" name="csrf" value="{e(s["csrf"])}">
<button class="primaer" type="submit" name="entscheidung" value="erlauben">Verbinden</button>
<button type="submit" name="entscheidung" value="ablehnen">Abbrechen</button>
</form></div>"""
    return web.html_antwort("Verbindung bestätigen", inhalt, zustimmung_csp(redirect_uri))


def zustimmung_post(app, anfrage):
    form = anfrage.formular()
    try:
        client, redirect_uri = _anfrage_pruefen(app, form)
    except _Ungueltig as fehler:
        return _fehler_seite(str(fehler))
    s = sitzung(app, anfrage)
    if not s:
        return _fehler_seite("Nicht angemeldet. Bitte die Verbindung neu starten.", 401)
    if not gleich(s["csrf"], form.get("csrf", "")):
        return _fehler_seite("Ungültiges Formular. Bitte die Verbindung neu starten.", 403)
    state = form.get("state", "")
    if form.get("entscheidung") != "erlauben":
        return web.weiterleitung(_mit_parametern(redirect_uri, {"error": "access_denied", "state": state}))
    challenge = form.get("code_challenge", "")
    if form.get("code_challenge_method") != "S256" or not 43 <= len(challenge) <= 128:
        return web.weiterleitung(_mit_parametern(redirect_uri, {"error": "invalid_request", "state": state}))

    code = zufall(32)
    app.db.ausfuehren(
        "INSERT INTO auth_codes (code_hash, client_id, nutzer_id, redirect_uri, code_challenge, scope, ablauf) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (sha256(code), client["client_id"], s["nutzer_id"], redirect_uri, challenge, SCOPE,
         jetzt() + app.einst.code_ttl))
    return web.weiterleitung(_mit_parametern(redirect_uri, {"code": code, "state": state}))


# --- Token-Endpunkt ------------------------------------------------------------------

def _tokens_ausstellen(app, conn, client_id, nutzer_id, scope):
    t = jetzt()
    access, refresh = zufall(32), zufall(32)
    conn.execute("INSERT INTO tokens VALUES (?, 'access', ?, ?, ?, ?)",
                 (sha256(access), client_id, nutzer_id, scope, t + app.einst.access_ttl))
    conn.execute("INSERT INTO tokens VALUES (?, 'refresh', ?, ?, ?, ?)",
                 (sha256(refresh), client_id, nutzer_id, scope, t + app.einst.refresh_ttl))
    conn.execute("UPDATE oauth_clients SET token_ausgestellt = 1, zuletzt_genutzt = ? WHERE client_id = ?",
                 (t, client_id))
    return web.json_antwort({"access_token": access, "token_type": "Bearer",
                             "expires_in": app.einst.access_ttl, "refresh_token": refresh, "scope": scope})


def token_post(app, anfrage):
    if not app.begrenzer.erlaubt("token", anfrage.client_ip):
        return _oauth_fehler("slow_down", "Zu viele Anfragen.", 429)
    try:
        form = anfrage.formular()
    except web.ZuGross:
        return _oauth_fehler("invalid_request", "Anfrage zu groß.")
    art = form.get("grant_type")
    client_id = form.get("client_id", "")

    with app.db.transaktion() as conn:
        if art == "authorization_code":
            code = conn.execute("SELECT * FROM auth_codes WHERE code_hash = ?",
                                (sha256(form.get("code", "")),)).fetchone()
            if code:
                conn.execute("DELETE FROM auth_codes WHERE code_hash = ?", (code["code_hash"],))
            if (not code or code["ablauf"] < jetzt() or code["client_id"] != client_id
                    or code["redirect_uri"] != form.get("redirect_uri")):
                return _oauth_fehler("invalid_grant", "Code ungültig oder abgelaufen.")
            if not gleich(pkce_s256(form.get("code_verifier", "")), code["code_challenge"]):
                return _oauth_fehler("invalid_grant", "PKCE-Prüfung fehlgeschlagen.")
            return _tokens_ausstellen(app, conn, client_id, code["nutzer_id"], code["scope"])

        if art == "refresh_token":
            alt = conn.execute("SELECT * FROM tokens WHERE token_hash = ? AND art = 'refresh'",
                               (sha256(form.get("refresh_token", "")),)).fetchone()
            if not alt or alt["ablauf"] < jetzt() or alt["client_id"] != client_id:
                return _oauth_fehler("invalid_grant", "Refresh-Token ungültig.")
            conn.execute("DELETE FROM tokens WHERE token_hash = ?", (alt["token_hash"],))
            return _tokens_ausstellen(app, conn, client_id, alt["nutzer_id"], alt["scope"])

    return _oauth_fehler("unsupported_grant_type", "Nur authorization_code und refresh_token.")


def access_token_pruefen(app, token: str | None):
    if not token:
        return None
    return app.db.eins("SELECT nutzer_id, client_id FROM tokens WHERE token_hash = ? AND art = 'access' "
                       "AND ablauf > ?", (sha256(token), jetzt()))
