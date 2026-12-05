# Social-Konnektor (MCP)

Remote-MCP-Server, mit dem Kundinnen und Kunden ihr eigenes Claude oder ChatGPT
verbinden. Das Modell schreibt Entwürfe in der Stimme der Marke, lädt Designs und
Medien hoch und liest Hashtag-Sets und Statistiken. **Veröffentlicht wird nur nach
ausdrücklicher Bestätigung im Chat**: `publish_preview` zeigt den Testlauf,
`confirm_publish` übergibt den Beitrag erst danach an die Social-Media-Zentrale.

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
| `KONNEKTOR_SEITE` | `lokal` | Adapter zur Social-Media-Zentrale: `lokal` merkt nur vor, `http` nutzt die vorgeschlagene API (siehe unten) |
| `KONNEKTOR_SEITE_URL` | – | Basis-URL der Social-Media-Zentrale (nur `https`, für Tests `http://127.0.0.1`) |
| `KONNEKTOR_SEITE_SCHLUESSEL` | – | Gemeinsamer Schlüssel für die API und die signierten Medien-Links; nur als Umgebungsvariable |
| `KONNEKTOR_BILD_HOSTS` | `canva.com` | Hosts (inkl. Subdomains), von denen `upload_image` per `source_url` lädt; leer = keine |

## Verwaltung

```bash
python3 verwaltung.py nutzer-anlegen kunde@example.com
python3 verwaltung.py abo-setzen kunde@example.com aktiv --bis 2027-12-31
python3 verwaltung.py marke-anlegen kunde@example.com "Café Nord" instagram,tiktok
python3 verwaltung.py hashtag-set kunde@example.com <marke_id> "Sommer" sommer kaffee
python3 verwaltung.py statistik-import kunde@example.com <marke_id> daten.csv
python3 verwaltung.py markenstimme kunde@example.com <marke_id> stimme.json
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

`list_brands`, `get_brand_voice`, `set_brand_voice`, `upload_image`, `upload_video`,
`get_media_status`, `create_draft`, `get_draft_status`, `list_drafts`, `update_draft`,
`delete_draft`, `list_hashtag_sets`, `get_report`, `score_profile`, `publish_preview`, `confirm_publish`.

`get_report` liefert zusätzlich die Median-Reichweite je Plattform und bei den
Top-Beiträgen `multiple` (Reichweite geteilt durch den Median; 3.0 heißt dreimal
so viel wie ein typischer Beitrag). `score_profile` bewertet ein Instagram-Profil
nach einer festen Checkliste (Namensfeld, erste Bio-Zeile, Länge, nächster Schritt,
Link, Foto, angepinnte Beiträge, Highlights, Häufigkeit; zusammen 100 Punkte) und
nennt die drei wichtigsten Verbesserungen. Es speichert nichts.

Uploads: Bilder bis 20 MB direkt als `data_base64`, per `source_url` von einem
freigegebenen Host (z. B. Canva-Export) oder, wie Videos, über eine einmalige
`upload_url` (HTTP `PUT`, 1 h gültig). Der Dateiinhalt wird anhand der Signatur
geprüft. `source_url`: nur HTTPS auf Port 443, nur Hosts aus `KONNEKTOR_BILD_HOSTS`,
nur öffentliche IP-Adressen, keine Weiterleitungen.

### Designs

Vorgesehener Weg: Claude gestaltet mit dem Canva-Konnektor auf Basis der
Markenvorlage, exportiert PNG/JPG und übergibt die Export-URL an `upload_image`
(`source_url`). Der Konnektor selbst rendert keine Bilder.

### Texte prüfen

`create_draft` und `update_draft` entfernen unsichtbare Zeichen (Zero-Width-Space,
BOM, Steuerzeichen für Schreibrichtung; Emoji-Folgen bleiben erhalten) und liefern:

- `visible_start`: die erste Zeile, wie sie im Feed vor „… mehr“ etwa erscheint (ca. 125 Zeichen),
- `warnings`: Hinweise, die nicht blockieren (Anfang zu lang, Begrüßung oder Hashtag am
  Anfang, Füll-Hashtags wie `#fyp`, mehrere Handlungsaufforderungen, Wörter aus
  `words_avoid` der Markenstimme).

Instagram: höchstens 5 Hashtags je Beitrag (Text und Liste zusammen), so wie
Instagram es seit dem 18.12.2025 vorgibt. Mehr wird abgelehnt.

### Markenstimme

`set_brand_voice` bzw. `verwaltung.py markenstimme` speichert je Marke:
`description`, `audience`, `tone`, `language`, `words_use`, `words_avoid`,
`emoji` (`nie`/`selten`/`frei`), `tone_preset` (`sachlich`/`premium`/`verspielt`/
`trocken`/`frech`) und bis zu 5 `examples`. `get_brand_voice` liest sie;
das Modell soll sie vor jedem Entwurf lesen.

### Veröffentlichen (Vorschau und Bestätigung)

1. `publish_preview(draft_id)`: Testlauf. Zeigt Marke, Plattform, Format, Text,
   Hashtags, Medien und Zeitpunkt (`scheduled_at`, sonst „sofort nach Bestätigung“),
   dazu Hinweise. Verändert den Entwurf nicht. Gibt ein `confirmation_token` zurück
   (30 Minuten gültig, nur der Hash wird gespeichert).
2. `confirm_publish(draft_id, confirmation_token)`: nur nach ausdrücklichem Ja des
   Nutzers im Chat. Das Token gilt einmal und nur, solange der Entwurf seit der
   Vorschau unverändert ist. Danach ist der Entwurf `geplant` und gesperrt.

Die Übergabe läuft über einen Adapter (`konnektor/seite.py`). **Die API der
Social-Media-Zentrale ist noch nicht angebunden.** Der Standardadapter `lokal`
merkt den Beitrag nur im Konnektor als geplant vor und meldet das in der
Vorschau und in der Antwort: Es wird nichts veröffentlicht.

**Vorschlag (noch nicht von der Seite umgesetzt):** Der Adapter `http` erwartet bei
der Social-Media-Zentrale zwei Endpunkte:

| Endpunkt | Antwort |
| --- | --- |
| `POST /api/konnektor/v1/vorschau` | `{"warnings": [{"code", "message"}]}` (Testlauf, ändert nichts) |
| `POST /api/konnektor/v1/einplanen` | `{"external_id", "message"}`; Header `Idempotency-Key: <draft_id>` |

Beide mit `Authorization: Bearer <KONNEKTOR_SEITE_SCHLUESSEL>` und dem Körper
`{"account_email": "...", "post": {draft_id, brand_id, brand_name, platform, format,
caption, hashtags, scheduled_at, media: [{media_id, kind, filename, content_type, url}]}}`.
Die Seite holt jede Datei über `url` ab: `GET /medien/<media_id>?ablauf=…&sig=…`
beim Konnektor, HMAC-SHA256 mit demselben Schlüssel, 1 Stunde gültig.
Fehler gibt die Seite als HTTP-Status ≥ 400 mit `{"error": "…"}` zurück; der
Konnektor reicht den Text an das Modell weiter und lässt den Entwurf unverändert.
Weiterleitungen werden nicht verfolgt. Offen: wie Konten der Seite und des
Konnektors zusammenhängen (derzeit über die E-Mail-Adresse).

## Verhalten und Grenzen

- Ohne aktives Abo bleibt die Verbindung bestehen (`initialize`, `tools/list`);
  `tools/call` meldet „Kein aktives Abo“ als Werkzeugfehler statt HTTP 402.
- JSON-RPC-Batches werden verarbeitet; Notifications (auch unbekannte
  `notifications/*`) werden mit 202 ohne Fehler quittiert.
- Ratenbegrenzung im Speicher je IP bzw. Nutzer (Registrierung, Anmeldung, Token,
  MCP, Uploads). Bei mehreren Prozessen gilt sie je Prozess.
- Noch nicht angebunden: Social-Media-Zentrale (Konten, Marken, Entwürfe und
  Veröffentlichung laufen noch über die eigene SQLite-Datenbank), Zahlungsanbieter,
  Selbstregistrierung von Kundenkonten, Abruf von Statistiken bei Meta/TikTok.

## Tests

```bash
cd social-connector && python3 -m unittest discover -s tests
```
