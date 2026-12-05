"""Anbindung an die Social-Media-Zentrale (socialmedia.gate2next.com).

Der Konnektor veröffentlicht nie selbst. Nach der ausdrücklichen Bestätigung im
Chat (``confirm_publish``) übergibt er den Entwurf an einen ``SeitenAdapter``;
die Social-Media-Zentrale plant und veröffentlicht ihn.

Die API der Social-Media-Zentrale ist noch nicht angebunden. Bis dahin gibt es
nur den ``LokalerAdapter``: Er merkt den Entwurf lokal als geplant vor und
meldet deutlich, dass nichts veröffentlicht wird. Ein späterer HTTP-Adapter
implementiert dieselben zwei Methoden.
"""

from __future__ import annotations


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


ADAPTER = {"lokal": LokalerAdapter}


def adapter_erstellen(name: str) -> SeitenAdapter:
    try:
        return ADAPTER[name]()
    except KeyError:
        raise ValueError(f"Unbekannter Seitenadapter: {name} (verfügbar: {', '.join(ADAPTER)})")
