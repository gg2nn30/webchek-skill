"""Hashing, Passwörter, Ratenbegrenzung und Redirect-Prüfung."""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import threading
import time
from urllib.parse import urlsplit


def jetzt() -> int:
    return int(time.time())


def zufall(n: int = 32) -> str:
    return secrets.token_urlsafe(n)


def sha256(wert: str) -> str:
    return hashlib.sha256(wert.encode()).hexdigest()


def gleich(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode(), b.encode())


# --- Passwörter (scrypt) ----------------------------------------------------

_SCRYPT = {"n": 2 ** 14, "r": 8, "p": 1}


def passwort_hash(passwort: str) -> str:
    salz = secrets.token_bytes(16)
    roh = hashlib.scrypt(passwort.encode(), salt=salz, dklen=32, **_SCRYPT)
    return "scrypt$" + base64.b64encode(salz).decode() + "$" + base64.b64encode(roh).decode()


def passwort_pruefen(passwort: str, gespeichert: str) -> bool:
    try:
        art, salz_b64, roh_b64 = gespeichert.split("$")
    except ValueError:
        return False
    if art != "scrypt":
        return False
    roh = hashlib.scrypt(passwort.encode(), salt=base64.b64decode(salz_b64), dklen=32, **_SCRYPT)
    return hmac.compare_digest(roh, base64.b64decode(roh_b64))


# --- PKCE -------------------------------------------------------------------

def pkce_s256(verifier: str) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()


# --- Redirect-URIs ------------------------------------------------------------

_LOOPBACK = {"localhost", "127.0.0.1", "::1"}
_VERBOTEN = set(" \t\r\n\"';,<>\\")


def redirect_uri_gueltig(uri: str, erlaubte_hosts) -> bool:
    """Prüft eine Redirect-URI bei der Client-Registrierung.

    Erlaubt: https auf freigegebenen Hosts (inkl. Subdomains) oder http nur auf Loopback.
    """
    if not isinstance(uri, str) or not uri or len(uri) > 2000 or any(z in _VERBOTEN for z in uri):
        return False
    try:
        teile = urlsplit(uri)
        host = (teile.hostname or "").lower()
        teile.port  # wirft ValueError bei ungültigem Port
    except ValueError:
        return False
    if teile.username or teile.password or teile.fragment or not host:
        return False
    if teile.scheme == "http":
        return host in _LOOPBACK and any(h in erlaubte_hosts for h in _LOOPBACK)
    if teile.scheme != "https":
        return False
    return any(host == h or host.endswith("." + h) for h in erlaubte_hosts)


def herkunft(uri: str) -> str | None:
    """Liefert die Herkunft ``scheme://host[:port]`` einer (bereits geprüften) Redirect-URI.

    Das Ergebnis wird in die CSP-Direktive ``form-action`` geschrieben. Chrome wendet
    ``form-action`` auch auf Weiterleitungen nach dem Absenden an; ohne die Herkunft
    des Redirect-Ziels blockiert der Browser den Rücksprung zu claude.ai.
    """
    try:
        teile = urlsplit(uri)
        host = teile.hostname
        port = teile.port
    except ValueError:
        return None
    if teile.scheme not in ("https", "http") or not host:
        return None
    if any(z in _VERBOTEN for z in host):
        return None
    if ":" in host:  # IPv6
        host = f"[{host}]"
    return f"{teile.scheme}://{host}" + (f":{port}" if port else "")


# --- Ratenbegrenzung ----------------------------------------------------------

class Ratenbegrenzer:
    """Gleitendes Fenster im Speicher, pro (Bereich, Schlüssel)."""

    def __init__(self, limits: dict):
        self.limits = limits
        self._treffer: dict = {}
        self._sperre = threading.Lock()

    def erlaubt(self, bereich: str, schluessel: str) -> bool:
        anzahl, fenster = self.limits[bereich]
        t = time.monotonic()
        with self._sperre:
            liste = [x for x in self._treffer.get((bereich, schluessel), []) if t - x < fenster]
            if len(liste) >= anzahl:
                self._treffer[(bereich, schluessel)] = liste
                return False
            liste.append(t)
            self._treffer[(bereich, schluessel)] = liste
            if len(self._treffer) > 50_000:
                self._treffer.clear()
            return True
