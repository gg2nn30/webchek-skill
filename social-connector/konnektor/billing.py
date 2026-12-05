"""Abo-Prüfung. Zahlungsanbieter (z. B. Stripe) ist noch nicht angebunden;
der Status wird über ``verwaltung.py abo-setzen`` gepflegt."""

from __future__ import annotations

from .sicherheit import jetzt


def zugriff(db, nutzer_id: str) -> bool:
    abo = db.eins("SELECT status, gueltig_bis FROM abos WHERE nutzer_id = ?", (nutzer_id,))
    if not abo or abo["status"] != "aktiv":
        return False
    return abo["gueltig_bis"] is None or abo["gueltig_bis"] > jetzt()
