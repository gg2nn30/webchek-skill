"""Bild von einer freigegebenen HTTPS-Adresse laden (z. B. Canva-Export).

Schutz gegen SSRF: nur HTTPS, nur Hosts aus ``KONNEKTOR_BILD_HOSTS`` (inkl.
Subdomains), keine Zugangsdaten oder fremden Ports in der URL, alle
aufgelösten Adressen müssen öffentlich sein, und die Verbindung geht genau an
die geprüfte Adresse (kein erneutes DNS). Weiterleitungen werden nicht verfolgt.
"""

from __future__ import annotations

import http.client
import ipaddress
import socket
import ssl
from urllib.parse import urlsplit


class AbrufFehler(Exception):
    pass


def host_erlaubt(host: str, erlaubte: tuple) -> bool:
    host = host.lower().rstrip(".")
    return any(host == h or host.endswith("." + h) for h in erlaubte)


def url_pruefen(url: str, erlaubte: tuple) -> tuple[str, str]:
    """Gibt (host, pfad_mit_query) zurück oder wirft AbrufFehler."""
    if not isinstance(url, str) or len(url) > 4096 or any(c.isspace() for c in url):
        raise AbrufFehler("Ungültige URL.")
    teile = urlsplit(url)
    if teile.scheme != "https":
        raise AbrufFehler("Nur https-Adressen sind erlaubt.")
    if teile.username or teile.password or "@" in teile.netloc:
        raise AbrufFehler("Zugangsdaten in der URL sind nicht erlaubt.")
    try:
        port = teile.port
    except ValueError:
        raise AbrufFehler("Ungültiger Port.")
    if port not in (None, 443):
        raise AbrufFehler("Nur Port 443 ist erlaubt.")
    host = (teile.hostname or "").lower()
    if not host or not host_erlaubt(host, erlaubte):
        raise AbrufFehler(f"Host nicht freigegeben: {host or '-'} (erlaubt: {', '.join(erlaubte) or 'keine'}).")
    pfad = teile.path or "/"
    if teile.query:
        pfad += "?" + teile.query
    return host, pfad


def oeffentliche_adresse(host: str) -> str:
    try:
        infos = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except socket.gaierror:
        raise AbrufFehler("Host nicht auflösbar.")
    adressen = {i[4][0] for i in infos}
    if not adressen or not all(ipaddress.ip_address(a.split("%")[0]).is_global for a in adressen):
        raise AbrufFehler("Host zeigt auf eine nicht öffentliche Adresse.")
    return sorted(adressen)[0]


class _FesteVerbindung(http.client.HTTPSConnection):
    """HTTPS zu einer festen IP, Zertifikat und SNI für den Hostnamen."""

    def __init__(self, host, ip, timeout):
        super().__init__(host, 443, timeout=timeout, context=ssl.create_default_context())
        self._ip = ip

    def connect(self):
        roh = socket.create_connection((self._ip, 443), self.timeout)
        self.sock = self._context.wrap_socket(roh, server_hostname=self.host)


def _holen(host: str, pfad: str, max_bytes: int, timeout: float = 20.0) -> bytes:
    ip = oeffentliche_adresse(host)
    verbindung = _FesteVerbindung(host, ip, timeout)
    try:
        verbindung.request("GET", pfad, headers={"User-Agent": "social-konnektor", "Accept": "image/*"})
        antwort = verbindung.getresponse()
        if antwort.status != 200:
            raise AbrufFehler(f"Abruf fehlgeschlagen (HTTP {antwort.status}). Weiterleitungen werden nicht verfolgt.")
        laenge = antwort.getheader("Content-Length")
        if laenge and laenge.isdigit() and int(laenge) > max_bytes:
            raise AbrufFehler("Datei zu groß.")
        daten = antwort.read(max_bytes + 1)
    except (OSError, http.client.HTTPException) as fehler:
        raise AbrufFehler(f"Abruf fehlgeschlagen: {fehler.__class__.__name__}")
    finally:
        verbindung.close()
    if len(daten) > max_bytes:
        raise AbrufFehler("Datei zu groß.")
    return daten


def laden(url: str, erlaubte: tuple, max_bytes: int) -> bytes:
    host, pfad = url_pruefen(url, erlaubte)
    return _holen(host, pfad, max_bytes)
