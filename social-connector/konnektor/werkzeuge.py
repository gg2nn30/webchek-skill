"""MCP-Werkzeuge. Es gibt bewusst kein Werkzeug zum Veröffentlichen:
Entwürfe werden vom Menschen freigegeben."""

from __future__ import annotations

import base64
import binascii
import datetime as dt
import json
import os
import re

from .sicherheit import jetzt, sha256, zufall


class WerkzeugFehler(Exception):
    """Fehler, der als ``isError`` an das Modell zurückgeht."""


PLATTFORMEN = ("instagram", "facebook", "tiktok", "linkedin")
FORMATE = ("post", "carousel", "reel", "story")
STATUS = ("entwurf", "freigegeben", "geplant", "veroeffentlicht", "abgelehnt")
GESPERRT = ("geplant", "veroeffentlicht")
TEXT_MAX = {"instagram": 2200, "tiktok": 2200, "linkedin": 3000, "facebook": 63206}
HASHTAG_MAX = {"instagram": 30}
_HASHTAG = re.compile(r"^\w{1,100}$", re.UNICODE)

BILD_TYPEN = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp"}
VIDEO_TYPEN = {"video/mp4": ".mp4", "video/quicktime": ".mov"}


def medientyp_pruefen(art: str, kopf: bytes) -> bool:
    if art == "bild":
        return (kopf.startswith(b"\xff\xd8\xff") or kopf.startswith(b"\x89PNG\r\n\x1a\n")
                or (kopf[:4] == b"RIFF" and kopf[8:12] == b"WEBP"))
    return kopf[4:8] == b"ftyp"


# --- Schemas ---------------------------------------------------------------------

def _obj(props: dict, required=()):
    return {"type": "object", "properties": props, "required": list(required), "additionalProperties": False}


_S = {"type": "string"}
_TAGS = {"type": "array", "items": _S, "description": "Hashtags ohne oder mit #"}

DEFINITIONEN = [
    {"name": "list_brands", "description": "Listet die Marken des Kontos mit ihren Plattformen.",
     "inputSchema": _obj({}), "annotations": {"readOnlyHint": True}},
    {"name": "upload_image",
     "description": "Lädt ein Bild (JPEG, PNG, WebP, max. 20 MB) für eine Marke hoch. Entweder data_base64 "
                    "mitgeben oder weglassen und die zurückgegebene upload_url per HTTP PUT nutzen.",
     "inputSchema": _obj({"brand_id": _S, "filename": _S,
                          "content_type": {"type": "string", "enum": list(BILD_TYPEN)},
                          "data_base64": _S}, ["brand_id", "filename", "content_type"])},
    {"name": "upload_video",
     "description": "Lädt ein Video (MP4, MOV) für Reels/TikTok hoch. Große Dateien über die zurückgegebene "
                    "einmalige upload_url (HTTP PUT); data_base64 nur bis 20 MB.",
     "inputSchema": _obj({"brand_id": _S, "filename": _S,
                          "content_type": {"type": "string", "enum": list(VIDEO_TYPEN)},
                          "data_base64": _S}, ["brand_id", "filename", "content_type"])},
    {"name": "get_media_status", "description": "Status eines hochgeladenen Mediums (wartet_auf_upload, bereit, fehlerhaft).",
     "inputSchema": _obj({"media_id": _S}, ["media_id"]), "annotations": {"readOnlyHint": True}},
    {"name": "create_draft",
     "description": "Legt einen Entwurf an. Er wird nicht veröffentlicht, sondern wartet auf Freigabe.",
     "inputSchema": _obj({
         "brand_id": _S, "platform": {"type": "string", "enum": list(PLATTFORMEN)},
         "format": {"type": "string", "enum": list(FORMATE), "default": "post"},
         "caption": _S, "media_ids": {"type": "array", "items": _S}, "hashtags": _TAGS,
         "hashtag_set_id": _S, "scheduled_at": {"type": "string", "description": "ISO-8601, nur Vorschlag"},
         "note": _S}, ["brand_id", "platform", "caption"])},
    {"name": "get_draft_status", "description": "Status eines Entwurfs.",
     "inputSchema": _obj({"draft_id": _S}, ["draft_id"]), "annotations": {"readOnlyHint": True}},
    {"name": "list_drafts", "description": "Listet Entwürfe, optional nach Marke und Status gefiltert.",
     "inputSchema": _obj({"brand_id": _S, "status": {"type": "string", "enum": list(STATUS)},
                          "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                          "offset": {"type": "integer", "minimum": 0}}),
     "annotations": {"readOnlyHint": True}},
    {"name": "update_draft",
     "description": "Ändert einen Entwurf. Geplante oder veröffentlichte Beiträge sind gesperrt. "
                    "Nach der Änderung ist der Status wieder 'entwurf'.",
     "inputSchema": _obj({"draft_id": _S, "format": {"type": "string", "enum": list(FORMATE)},
                          "caption": _S, "media_ids": {"type": "array", "items": _S}, "hashtags": _TAGS,
                          "scheduled_at": {"type": ["string", "null"]}, "note": _S}, ["draft_id"])},
    {"name": "delete_draft", "description": "Löscht einen Entwurf (nicht möglich bei geplant/veröffentlicht).",
     "inputSchema": _obj({"draft_id": _S}, ["draft_id"]), "annotations": {"destructiveHint": True}},
    {"name": "list_hashtag_sets", "description": "Liest die gespeicherten Hashtag-Sets einer Marke.",
     "inputSchema": _obj({"brand_id": _S}, ["brand_id"]), "annotations": {"readOnlyHint": True}},
    {"name": "get_report",
     "description": "Statistik einer Marke für einen Zeitraum (Standard: letzte 30 Tage): Summen je Plattform, "
                    "Top-Beiträge nach Reichweite und Anzahl Entwürfe je Status.",
     "inputSchema": _obj({"brand_id": _S, "from": {"type": "string", "description": "YYYY-MM-DD"},
                          "to": {"type": "string", "description": "YYYY-MM-DD"},
                          "platform": {"type": "string", "enum": list(PLATTFORMEN)}}, ["brand_id"]),
     "annotations": {"readOnlyHint": True}},
]


class Werkzeuge:
    def __init__(self, app, nutzer_id: str):
        self.app = app
        self.db = app.db
        self.nutzer_id = nutzer_id

    def aufrufen(self, name: str, args: dict):
        methode = getattr(self, "w_" + name, None)
        if not methode or name not in {d["name"] for d in DEFINITIONEN}:
            raise WerkzeugFehler(f"Unbekanntes Werkzeug: {name}")
        if not isinstance(args, dict):
            raise WerkzeugFehler("arguments muss ein Objekt sein.")
        return methode(**_nur_bekannte(name, args))

    # --- Hilfen ---------------------------------------------------------------

    def _marke(self, marke_id):
        m = self.db.eins("SELECT * FROM marken WHERE id = ? AND nutzer_id = ?", (str(marke_id), self.nutzer_id))
        if not m:
            raise WerkzeugFehler("Marke nicht gefunden.")
        return m

    def _entwurf(self, entwurf_id):
        d = self.db.eins("SELECT * FROM entwuerfe WHERE id = ? AND nutzer_id = ?", (str(entwurf_id), self.nutzer_id))
        if not d:
            raise WerkzeugFehler("Entwurf nicht gefunden.")
        return d

    def _medien(self, marke_id, ids) -> list:
        if not isinstance(ids, list) or len(ids) > 10:
            raise WerkzeugFehler("media_ids: Liste mit höchstens 10 Einträgen.")
        ergebnis = []
        for mid in ids:
            m = self.db.eins("SELECT id, art, status FROM medien WHERE id = ? AND nutzer_id = ? AND marke_id = ?",
                             (str(mid), self.nutzer_id, marke_id))
            if not m:
                raise WerkzeugFehler(f"Medium {mid} nicht gefunden (falsche Marke?).")
            if m["status"] != "bereit":
                raise WerkzeugFehler(f"Medium {mid} ist noch nicht bereit (Status: {m['status']}).")
            ergebnis.append(m)
        return ergebnis

    @staticmethod
    def _hashtags(tags) -> list:
        if tags is None:
            return []
        if not isinstance(tags, list):
            raise WerkzeugFehler("hashtags muss eine Liste sein.")
        ergebnis = []
        for t in tags:
            t = str(t).strip().lstrip("#")
            if not _HASHTAG.match(t):
                raise WerkzeugFehler(f"Ungültiger Hashtag: {t[:50]}")
            if t.lower() not in (x.lower() for x in ergebnis):
                ergebnis.append(t)
        return ergebnis

    @staticmethod
    def _pruefen(plattform, format_, text, medien, tags):
        if format_ not in FORMATE:
            raise WerkzeugFehler("Unbekanntes Format.")
        if not isinstance(text, str):
            raise WerkzeugFehler("caption muss Text sein.")
        voll = text + ("\n\n" + " ".join("#" + t for t in tags) if tags else "")
        if len(voll) > TEXT_MAX[plattform]:
            raise WerkzeugFehler(f"Text inkl. Hashtags zu lang für {plattform} (max. {TEXT_MAX[plattform]}).")
        if len(tags) > HASHTAG_MAX.get(plattform, 100):
            raise WerkzeugFehler(f"Zu viele Hashtags für {plattform}.")
        videos = [m for m in medien if m["art"] == "video"]
        if format_ == "reel":
            if plattform not in ("instagram", "facebook") or len(medien) != 1 or not videos:
                raise WerkzeugFehler("Reels: genau ein Video, nur Instagram oder Facebook.")
        if plattform == "tiktok" and (len(medien) != 1 or not videos):
            raise WerkzeugFehler("TikTok: genau ein Video.")
        if format_ == "carousel" and not 2 <= len(medien) <= 10:
            raise WerkzeugFehler("Carousel: 2 bis 10 Medien.")
        if format_ == "story" and len(medien) != 1:
            raise WerkzeugFehler("Story: genau ein Medium.")
        if plattform == "instagram" and not medien:
            raise WerkzeugFehler("Instagram braucht mindestens ein Medium.")

    @staticmethod
    def _zeitpunkt(wert):
        if wert in (None, ""):
            return None
        try:
            return dt.datetime.fromisoformat(str(wert).replace("Z", "+00:00")).isoformat()
        except ValueError:
            raise WerkzeugFehler("scheduled_at muss ISO-8601 sein.")

    @staticmethod
    def _entwurf_dict(d) -> dict:
        return {"draft_id": d["id"], "brand_id": d["marke_id"], "platform": d["plattform"],
                "format": d["format"], "caption": d["text"], "media_ids": json.loads(d["medien"]),
                "hashtags": json.loads(d["hashtags"]), "scheduled_at": d["geplant_fuer"],
                "status": d["status"], "note": d["hinweis"],
                "created_at": _iso(d["erstellt"]), "updated_at": _iso(d["geaendert"])}

    # --- Werkzeuge --------------------------------------------------------------

    def w_list_brands(self):
        marken = self.db.alle("SELECT id, name, plattformen FROM marken WHERE nutzer_id = ? ORDER BY name",
                              (self.nutzer_id,))
        return {"brands": [{"brand_id": m["id"], "name": m["name"], "platforms": json.loads(m["plattformen"])}
                           for m in marken]}

    def _upload(self, art, brand_id, filename, content_type, data_base64):
        typen = BILD_TYPEN if art == "bild" else VIDEO_TYPEN
        if content_type not in typen:
            raise WerkzeugFehler("Nicht unterstützter content_type.")
        marke = self._marke(brand_id)
        einst = self.app.einst
        mid = "m_" + zufall(12)
        name = os.path.basename(str(filename))[:200] or "datei"
        pfad = self.app.medienpfad(self.nutzer_id, mid, typen[content_type])
        t = jetzt()
        if data_base64:
            grenze = einst.max_bild if art == "bild" else einst.max_base64_video
            if len(data_base64) > grenze * 4 // 3 + 8:
                raise WerkzeugFehler("Datei zu groß für base64; ohne data_base64 aufrufen und upload_url nutzen.")
            try:
                daten = base64.b64decode(data_base64, validate=True)
            except (binascii.Error, ValueError):
                raise WerkzeugFehler("data_base64 ist kein gültiges Base64.")
            if len(daten) > grenze:
                raise WerkzeugFehler("Datei zu groß.")
            if not medientyp_pruefen(art, daten[:16]):
                raise WerkzeugFehler("Dateiinhalt passt nicht zum content_type.")
            os.makedirs(os.path.dirname(pfad), exist_ok=True)
            with open(pfad, "wb") as f:
                f.write(daten)
            self.db.ausfuehren(
                "INSERT INTO medien (id, nutzer_id, marke_id, art, dateiname, content_type, groesse, pfad, status, erstellt) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'bereit', ?)",
                (mid, self.nutzer_id, marke["id"], art, name, content_type, len(daten), pfad, t))
            return {"media_id": mid, "status": "bereit", "size": len(daten)}

        token = zufall(32)
        ablauf = t + einst.upload_ttl
        self.db.ausfuehren(
            "INSERT INTO medien (id, nutzer_id, marke_id, art, dateiname, content_type, pfad, status, "
            "upload_token_hash, upload_ablauf, erstellt) VALUES (?, ?, ?, ?, ?, ?, ?, 'wartet_auf_upload', ?, ?, ?)",
            (mid, self.nutzer_id, marke["id"], art, name, content_type, pfad, sha256(token), ablauf, t))
        return {"media_id": mid, "status": "wartet_auf_upload",
                "upload_url": f"{einst.basis_url}/hochladen/{token}", "method": "PUT",
                "headers": {"Content-Type": content_type},
                "max_bytes": einst.max_bild if art == "bild" else einst.max_video,
                "expires_at": _iso(ablauf)}

    def w_upload_image(self, brand_id, filename, content_type, data_base64=None):
        return self._upload("bild", brand_id, filename, content_type, data_base64)

    def w_upload_video(self, brand_id, filename, content_type, data_base64=None):
        return self._upload("video", brand_id, filename, content_type, data_base64)

    def w_get_media_status(self, media_id):
        m = self.db.eins("SELECT id, art, status, groesse, dateiname FROM medien WHERE id = ? AND nutzer_id = ?",
                         (str(media_id), self.nutzer_id))
        if not m:
            raise WerkzeugFehler("Medium nicht gefunden.")
        return {"media_id": m["id"], "kind": m["art"], "status": m["status"], "size": m["groesse"],
                "filename": m["dateiname"]}

    def w_create_draft(self, brand_id, platform, caption, format="post", media_ids=None, hashtags=None,
                       hashtag_set_id=None, scheduled_at=None, note=None):
        marke = self._marke(brand_id)
        if platform not in json.loads(marke["plattformen"]):
            raise WerkzeugFehler(f"Plattform {platform} ist für diese Marke nicht eingerichtet.")
        medien = self._medien(marke["id"], media_ids or [])
        tags = self._hashtags(hashtags)
        if hashtag_set_id:
            hs = self.db.eins("SELECT tags FROM hashtag_sets WHERE id = ? AND nutzer_id = ? AND marke_id = ?",
                              (str(hashtag_set_id), self.nutzer_id, marke["id"]))
            if not hs:
                raise WerkzeugFehler("Hashtag-Set nicht gefunden.")
            tags = self._hashtags(tags + json.loads(hs["tags"]))
        self._pruefen(platform, format, caption, medien, tags)
        t = jetzt()
        did = "d_" + zufall(12)
        self.db.ausfuehren(
            "INSERT INTO entwuerfe VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'entwurf', ?, ?, ?)",
            (did, self.nutzer_id, marke["id"], platform, format, caption, json.dumps([m["id"] for m in medien]),
             json.dumps(tags), self._zeitpunkt(scheduled_at), (str(note)[:1000] if note else None), t, t))
        return self._entwurf_dict(self._entwurf(did))

    def w_get_draft_status(self, draft_id):
        d = self._entwurf(draft_id)
        return {"draft_id": d["id"], "status": d["status"], "updated_at": _iso(d["geaendert"])}

    def w_list_drafts(self, brand_id=None, status=None, limit=20, offset=0):
        sql, params = "SELECT * FROM entwuerfe WHERE nutzer_id = ?", [self.nutzer_id]
        if brand_id:
            sql += " AND marke_id = ?"
            params.append(self._marke(brand_id)["id"])
        if status:
            if status not in STATUS:
                raise WerkzeugFehler("Unbekannter Status.")
            sql += " AND status = ?"
            params.append(status)
        limit = max(1, min(int(limit), 100))
        offset = max(0, int(offset))
        gesamt = self.db.eins(sql.replace("SELECT *", "SELECT COUNT(*) AS n", 1), params)["n"]
        zeilen = self.db.alle(sql + " ORDER BY geaendert DESC, id LIMIT ? OFFSET ?", params + [limit, offset])
        return {"total": gesamt, "drafts": [self._entwurf_dict(d) for d in zeilen]}

    def w_update_draft(self, draft_id, **aenderungen):
        d = self._entwurf(draft_id)
        if d["status"] in GESPERRT:
            raise WerkzeugFehler(f"Entwurf ist {d['status']} und kann nicht geändert werden.")
        if not aenderungen:
            raise WerkzeugFehler("Keine Änderungen angegeben.")
        format_ = aenderungen.get("format", d["format"])
        text = aenderungen.get("caption", d["text"])
        medien = self._medien(d["marke_id"], aenderungen.get("media_ids", json.loads(d["medien"])))
        tags = self._hashtags(aenderungen.get("hashtags", json.loads(d["hashtags"])))
        self._pruefen(d["plattform"], format_, text, medien, tags)
        geplant = self._zeitpunkt(aenderungen["scheduled_at"]) if "scheduled_at" in aenderungen else d["geplant_fuer"]
        hinweis = str(aenderungen["note"])[:1000] if "note" in aenderungen else d["hinweis"]
        self.db.ausfuehren(
            "UPDATE entwuerfe SET format = ?, text = ?, medien = ?, hashtags = ?, geplant_fuer = ?, hinweis = ?, "
            "status = 'entwurf', geaendert = ? WHERE id = ? AND nutzer_id = ?",
            (format_, text, json.dumps([m["id"] for m in medien]), json.dumps(tags), geplant, hinweis,
             jetzt(), d["id"], self.nutzer_id))
        return self._entwurf_dict(self._entwurf(d["id"]))

    def w_delete_draft(self, draft_id):
        d = self._entwurf(draft_id)
        if d["status"] in GESPERRT:
            raise WerkzeugFehler(f"Entwurf ist {d['status']} und kann nicht gelöscht werden.")
        self.db.ausfuehren("DELETE FROM entwuerfe WHERE id = ? AND nutzer_id = ?", (d["id"], self.nutzer_id))
        return {"draft_id": d["id"], "deleted": True}

    def w_list_hashtag_sets(self, brand_id):
        marke = self._marke(brand_id)
        sets = self.db.alle("SELECT id, name, tags FROM hashtag_sets WHERE nutzer_id = ? AND marke_id = ? ORDER BY name",
                            (self.nutzer_id, marke["id"]))
        return {"hashtag_sets": [{"hashtag_set_id": s["id"], "name": s["name"], "hashtags": json.loads(s["tags"])}
                                 for s in sets]}

    def w_get_report(self, brand_id, platform=None, **zeitraum):
        marke = self._marke(brand_id)
        try:
            bis = dt.date.fromisoformat(zeitraum.get("to") or dt.date.today().isoformat())
            von = dt.date.fromisoformat(zeitraum.get("from") or (bis - dt.timedelta(days=29)).isoformat())
        except ValueError:
            raise WerkzeugFehler("from/to müssen YYYY-MM-DD sein.")
        if von > bis or (bis - von).days > 366:
            raise WerkzeugFehler("Zeitraum ungültig (max. 1 Jahr).")
        filt = "nutzer_id = ? AND marke_id = ? AND datum BETWEEN ? AND ?"
        params = [self.nutzer_id, marke["id"], von.isoformat(), bis.isoformat()]
        if platform:
            filt += " AND plattform = ?"
            params.append(platform)
        summen = self.db.alle(
            f"SELECT plattform, SUM(impressionen) AS impressions, SUM(reichweite) AS reach, SUM(likes) AS likes, "
            f"SUM(kommentare) AS comments, SUM(shares) AS shares, SUM(saves) AS saves, COUNT(beitrag) AS posts "
            f"FROM statistiken WHERE {filt} GROUP BY plattform ORDER BY plattform", params)
        top = self.db.alle(
            f"SELECT plattform, beitrag, datum, reichweite, likes, kommentare FROM statistiken "
            f"WHERE {filt} AND beitrag IS NOT NULL ORDER BY reichweite DESC LIMIT 5", params)
        follower = self.db.alle(
            f"SELECT plattform, follower FROM statistiken s WHERE {filt} AND follower IS NOT NULL "
            f"AND datum = (SELECT MAX(datum) FROM statistiken x WHERE x.nutzer_id = s.nutzer_id "
            f"AND x.marke_id = s.marke_id AND x.plattform = s.plattform AND x.follower IS NOT NULL "
            f"AND x.datum BETWEEN ? AND ?)", params + [von.isoformat(), bis.isoformat()])
        entwuerfe = self.db.alle("SELECT status, COUNT(*) AS n FROM entwuerfe WHERE nutzer_id = ? AND marke_id = ? "
                                 "GROUP BY status", (self.nutzer_id, marke["id"]))
        return {
            "brand_id": marke["id"], "from": von.isoformat(), "to": bis.isoformat(),
            "platforms": [dict(s) for s in summen],
            "followers": {f["plattform"]: f["follower"] for f in follower},
            "top_posts": [{"platform": t["plattform"], "post": t["beitrag"], "date": t["datum"],
                           "reach": t["reichweite"], "likes": t["likes"], "comments": t["kommentare"]} for t in top],
            "drafts_by_status": {x["status"]: x["n"] for x in entwuerfe},
            "note": None if summen else "Keine Statistikdaten im Zeitraum.",
        }


def _nur_bekannte(name: str, args: dict) -> dict:
    schema = next(d["inputSchema"] for d in DEFINITIONEN if d["name"] == name)
    unbekannt = set(args) - set(schema["properties"])
    if unbekannt:
        raise WerkzeugFehler(f"Unbekannte Parameter: {', '.join(sorted(unbekannt))}")
    fehlend = [p for p in schema["required"] if args.get(p) in (None, "")]
    if fehlend:
        raise WerkzeugFehler(f"Fehlende Parameter: {', '.join(fehlend)}")
    return args


def _iso(ts):
    return dt.datetime.fromtimestamp(ts, dt.timezone.utc).isoformat() if ts else None
