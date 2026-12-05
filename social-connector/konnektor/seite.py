"""Anbindung an die Social-Media-Zentrale (socialmedia.gate2next.com).

Der Konnektor veröffentlicht nie selbst. Nach der ausdrücklichen Bestätigung im
Chat (``confirm_publish``) übergibt er den Entwurf an einen ``SeitenAdapter``;
die Social-Media-Zentrale plant und veröffentlicht ihn.

Die API der Social-Media-Zentrale ist noch nicht angebunden. Bis dahin gibt es
den ``LokalerAdapter`` als Standard: Er merkt den Entwurf lokal als geplant vor
und meldet deutlich, dass nichts veröffentlicht wird. Der ``HttpAdapter``
spricht eine *vorgeschlagene* REST-Schnittstelle an, die die Seite noch
umsetzen muss (siehe Klassendokumentation).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit


class SeitenFehler(Exception):
    """Fehler der Gegenstelle; geht als Werkzeugfehler an das Modell."""


class SeitenAdapter:
    """Schnittstelle zur Social-Media-Zentrale."""

    name = "basis"
    angebunden = False

    def vorschau(self, beitrag: dict) -> dict:
        """Testlauf: was genau veröffentlicht würde. Darf nichts verändern.

        ``beitrag`` enthält brand_id, brand_name, platform, format, caption,
        hashtags, media (Liste mit media_id, kind, filename, content_type),
        scheduled_at (ISO-8601 oder None = sofort).
        Rückgabe: zusätzliche Hinweise der Gegenstelle, z. B. {"warnings": [...]}.
        """
        raise NotImplementedError

    def einplanen(self, beitrag: dict) -> dict:
        """Übergibt den bestätigten Beitrag. Rückgabe: {"external_id", "status", "message"}."""
        raise NotImplementedError


class LokalerAdapter(SeitenAdapter):
    name = "lokal"
    angebunden = False
    MELDUNG = ("Die Social-Media-Zentrale ist noch nicht angebunden. Der Beitrag ist nur im Konnektor als "
               "geplant vorgemerkt; es wird nichts veröffentlicht.")

    def vorschau(self, beitrag: dict) -> dict:
        return {"warnings": [{"code": "nicht_angebunden", "message": self.MELDUNG}]}

    def einplanen(self, beitrag: dict) -> dict:
        return {"external_id": None, "status": "geplant", "message": self.MELDUNG}


def medien_signatur(schluessel: str, media_id: str, ablauf: int) -> str:
    return hmac.new(schluessel.encode(), f"{media_id}.{ablauf}".encode(), hashlib.sha256).hexdigest()


class HttpAdapter(SeitenAdapter):
    """Vorgeschlagene REST-Schnittstelle der Social-Media-Zentrale (noch nicht bestätigt).

    POST {basis}/api/konnektor/v1/vorschau   -> {"warnings": [{code, message}]}
    POST {basis}/api/konnektor/v1/einplanen  -> {"external_id": "...", "status": "geplant", "message": "..."}

    Beide mit ``Authorization: Bearer <KONNEKTOR_SEITE_SCHLUESSEL>`` und JSON-Körper
    ``{"account_email": ..., "post": <beitrag>}``. Medien enthalten eine signierte,
    1 h gültige ``url``, unter der die Seite die Datei beim Konnektor abholt.
    ``einplanen`` sendet ``Idempotency-Key: <draft_id>``; die Seite soll doppelte
    Übergaben desselben Entwurfs erkennen.
    """

    name = "http"
    angebunden = True
    PFAD = "/api/konnektor/v1/"

    def __init__(self, einst):
        url = (einst.seite_url or "").rstrip("/")
        teile = urlsplit(url)
        lokal = teile.hostname in ("localhost", "127.0.0.1")
        if teile.scheme != "https" and not (teile.scheme == "http" and lokal):
            raise ValueError("KONNEKTOR_SEITE_URL muss eine https-Adresse sein.")
        if not einst.seite_schluessel:
            raise ValueError("KONNEKTOR_SEITE_SCHLUESSEL fehlt.")
        self.url = url
        self.schluessel = einst.seite_schluessel
        self.basis_url = einst.basis_url
        self.timeout = 20

    def _medien_urls(self, beitrag: dict) -> dict:
        ablauf = int(time.time()) + 3600
        medien = []
        for m in beitrag.get("media", []):
            sig = medien_signatur(self.schluessel, m["media_id"], ablauf)
            medien.append(dict(m, url=f"{self.basis_url}/medien/{m['media_id']}?ablauf={ablauf}&sig={sig}"))
        return dict(beitrag, media=medien)

    def _senden(self, endpunkt: str, beitrag: dict, extra_headers=None) -> dict:
        koerper = json.dumps({"account_email": beitrag.get("account_email"),
                              "post": self._medien_urls(beitrag)}, ensure_ascii=False).encode()
        headers = {"Content-Type": "application/json", "Accept": "application/json",
                   "Authorization": f"Bearer {self.schluessel}", "User-Agent": "social-konnektor"}
        headers.update(extra_headers or {})
        anfrage = urllib.request.Request(self.url + self.PFAD + endpunkt, data=koerper, method="POST",
                                         headers=headers)
        try:
            with _OHNE_WEITERLEITUNG.open(anfrage, timeout=self.timeout) as antwort:
                roh = antwort.read(1024 * 1024)
        except urllib.error.HTTPError as fehler:
            text = fehler.read(2000).decode("utf-8", "replace")
            try:
                text = json.loads(text).get("error") or text
            except (ValueError, AttributeError):
                pass
            raise SeitenFehler(f"HTTP {fehler.code}: {str(text)[:300]}")
        except (OSError, urllib.error.URLError) as fehler:
            raise SeitenFehler(f"nicht erreichbar ({fehler.__class__.__name__})")
        try:
            daten = json.loads(roh or b"{}")
        except ValueError:
            raise SeitenFehler("Antwort ist kein JSON.")
        if not isinstance(daten, dict):
            raise SeitenFehler("Antwort ist kein JSON-Objekt.")
        return daten

    def vorschau(self, beitrag: dict) -> dict:
        daten = self._senden("vorschau", beitrag)
        hinweise = daten.get("warnings") or []
        return {"warnings": [h for h in hinweise if isinstance(h, dict)][:20]}

    def einplanen(self, beitrag: dict) -> dict:
        daten = self._senden("einplanen", beitrag, {"Idempotency-Key": beitrag["draft_id"]})
        return {"external_id": str(daten["external_id"]) if daten.get("external_id") else None,
                "status": "geplant", "message": str(daten.get("message") or "An die Social-Media-Zentrale übergeben.")[:500]}


class _KeineWeiterleitung(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


_OHNE_WEITERLEITUNG = urllib.request.build_opener(_KeineWeiterleitung)

ADAPTER = {"lokal": LokalerAdapter, "http": HttpAdapter}


def adapter_erstellen(name: str, einst=None) -> SeitenAdapter:
    if name == "lokal":
        return LokalerAdapter()
    if name == "http":
        return HttpAdapter(einst)
    raise ValueError(f"Unbekannter Seitenadapter: {name} (verfügbar: {', '.join(ADAPTER)})")
