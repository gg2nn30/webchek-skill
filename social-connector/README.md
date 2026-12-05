# Social-Konnektor (MCP)

Remote-MCP-Server, mit dem Kundinnen und Kunden ihr eigenes Claude oder ChatGPT
verbinden. Das Modell schreibt Entwürfe, lädt Medien hoch und liest Hashtag-Sets
und Statistiken. **Veröffentlichen kann es nicht**: Die Freigabe bleibt beim Menschen.

Nur Python-Standardbibliothek (Python ≥ 3.11), Datenhaltung in SQLite.

## Start

```bash
cd social-connector
export KONNEKTOR_BASIS_URL=https://konnektor.example.com   # öffentliche HTTPS-Adresse
python3 -m konnektor                                         # lauscht auf 127.0.0.1:8080
```

In Claude: *Einstellungen → Konnektoren → Eigenen Konnektor hinzufügen* mit
`https://konnektor.example.com/mcp`.

| Variable | Standard | Bedeutung |
| --- | --- | --- |
| `KONNEKTOR_BASIS_URL` | `http://127.0.0.1:8080` | Öffentliche Basis-URL (Issuer, Upload-Links) |
| `KONNEKTOR_HOST` / `KONNEKTOR_PORT` | `127.0.0.1` / `8080` | Bind-Adresse |
| `KONNEKTOR_DB` | `konnektor.sqlite3` | SQLite-Datei |
| `KONNEKTOR_MEDIEN` | `medien` | Ablage für Uploads |
| `KONNEKTOR_REDIRECT_HOSTS` | `claude.ai,claude.com,chatgpt.com,localhost,127.0.0.1` | Erlaubte Hosts für Redirect-URIs (inkl. Subdomains) |
| `KONNEKTOR_MAX_CLIENTS` | `500` | Obergrenze registrierter OAuth-Clients |
| `KONNEKTOR_CLIENT_TTL` | `86400` | Clients ohne Token werden danach gelöscht |
| `KONNEKTOR_MAX_VIDEO` | `314572800` | Max. Videogröße beim Upload-Link (Bytes) |
| `KONNEKTOR_PROXY_VERTRAUEN` | aus | `1`: Client-IP aus `X-Forwarded-For` (nur hinter eigenem Reverse-Proxy) |

## Verwaltung

```bash
python3 verwaltung.py nutzer-anlegen kunde@example.com
python3 verwaltung.py abo-setzen kunde@example.com aktiv --bis 2027-12-31
python3 verwaltung.py marke-anlegen kunde@example.com "Café Nord" instagram,tiktok
python3 verwaltung.py hashtag-set kunde@example.com <marke_id> "Sommer" sommer kaffee
python3 verwaltung.py statistik-import kunde@example.com <marke_id> daten.csv
python3 verwaltung.py entwurf-status <entwurf_id> freigegeben
```

CSV-Spalten für den Statistik-Import: `plattform,datum,beitrag,impressionen,reichweite,likes,kommentare,shares,saves,follower`.

## Ablauf der Verbindung

1. Der Client liest `/.well-known/oauth-protected-resource/mcp` und
   `/.well-known/oauth-authorization-server` und registriert sich über `POST /register`.
2. `GET /authorize` (`zustimmung_get`): Ohne Sitzung geht es zu `/anmelden?weiter=…`;
   nach der Anmeldung automatisch zurück zur Zustimmungsseite.
3. „Verbinden“ sendet das Formular an `POST /authorize`, das per 303 zur
   Redirect-URI (z. B. `https://claude.ai/api/mcp/auth_callback`) weiterleitet.
   Die CSP der Zustimmungsseite enthält dafür `form-action 'self' <Herkunft der Redirect-URI>`.
   Chrome wendet `form-action` auch auf diese Weiterleitung an; mit nur `'self'`
   blockiert der Browser den Rücksprung („Verbinden“-Fehler).
4. `POST /token` mit PKCE (S256); Refresh-Tokens werden rotiert.

## Werkzeuge

`list_brands`, `upload_image`, `upload_video`, `get_media_status`, `create_draft`,
`get_draft_status`, `list_drafts`, `update_draft`, `delete_draft`,
`list_hashtag_sets`, `get_report`.

Uploads: Bilder bis 20 MB direkt als `data_base64` oder, wie Videos, über eine
einmalige `upload_url` (HTTP `PUT`, 1 h gültig). Der Dateiinhalt wird anhand der
Signatur geprüft.

## Verhalten und Grenzen

- Ohne aktives Abo bleibt die Verbindung bestehen (`initialize`, `tools/list`);
  `tools/call` meldet „Kein aktives Abo“ als Werkzeugfehler statt HTTP 402.
- JSON-RPC-Batches werden verarbeitet; Notifications (auch unbekannte
  `notifications/*`) werden mit 202 ohne Fehler quittiert.
- Ratenbegrenzung im Speicher je IP bzw. Nutzer (Registrierung, Anmeldung, Token,
  MCP, Uploads). Bei mehreren Prozessen gilt sie je Prozess.
- Noch nicht angebunden: Zahlungsanbieter, Selbstregistrierung von Kundenkonten,
  Weboberfläche zur Freigabe, Abruf von Statistiken bei Meta/TikTok, Veröffentlichung.

## Tests

```bash
cd social-connector && python3 -m unittest discover -s tests
```
