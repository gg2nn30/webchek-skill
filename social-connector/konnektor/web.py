"""Minimale HTTP-Schicht auf Basis von http.server."""

from __future__ import annotations

import html
import json
from dataclasses import dataclass, field
from http.cookies import SimpleCookie
from urllib.parse import parse_qs, urlsplit


class ZuGross(Exception):
    pass


class Anfrage:
    def __init__(self, methode, pfad_roh, headers, rfile, client_ip):
        teile = urlsplit(pfad_roh)
        self.methode = methode
        self.pfad = teile.path
        self.pfad_mit_query = pfad_roh
        self.query = {k: v[0] for k, v in parse_qs(teile.query, keep_blank_values=True).items()}
        self.headers = headers
        self.rfile = rfile
        self.client_ip = client_ip
        self.laenge = int(headers.get("Content-Length") or 0)
        self._koerper = None
        jar = SimpleCookie()
        try:
            jar.load(headers.get("Cookie") or "")
        except Exception:
            pass
        self.cookies = {k: m.value for k, m in jar.items()}

    def koerper(self, maximal: int) -> bytes:
        if self._koerper is None:
            if self.laenge > maximal:
                raise ZuGross()
            self._koerper = self.rfile.read(self.laenge) if self.laenge else b""
        return self._koerper

    def formular(self, maximal: int = 64 * 1024) -> dict:
        roh = self.koerper(maximal).decode("utf-8", "replace")
        return {k: v[0] for k, v in parse_qs(roh, keep_blank_values=True).items()}

    def bearer(self) -> str | None:
        wert = self.headers.get("Authorization") or ""
        if wert[:7].lower() == "bearer ":
            return wert[7:].strip() or None
        return None


@dataclass
class Antwort:
    status: int = 200
    koerper: bytes = b""
    headers: list = field(default_factory=list)

    def header(self, name, wert):
        self.headers.append((name, wert))
        return self


def json_antwort(daten, status: int = 200) -> Antwort:
    a = Antwort(status, json.dumps(daten, ensure_ascii=False).encode())
    a.header("Content-Type", "application/json; charset=utf-8")
    a.header("Cache-Control", "no-store")
    return a


def weiterleitung(ziel: str, status: int = 303) -> Antwort:
    return Antwort(status).header("Location", ziel).header("Cache-Control", "no-store")


def leer(status: int) -> Antwort:
    return Antwort(status)


def e(text) -> str:
    return html.escape(str(text), quote=True)


SEITE = """<!DOCTYPE html>
<html lang="de"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{titel}</title>
<style>
body{{font-family:system-ui,sans-serif;max-width:30rem;margin:3rem auto;padding:0 1rem;color:#1d1d1f}}
h1{{font-size:1.4rem}} .box{{border:1px solid #ddd;border-radius:8px;padding:1rem 1.2rem}}
label{{display:block;margin:.8rem 0 .2rem}} input{{width:100%;padding:.5rem;box-sizing:border-box}}
button{{padding:.6rem 1.2rem;margin:1rem .5rem 0 0;border-radius:6px;border:1px solid #888;cursor:pointer}}
button.primaer{{background:#1d1d1f;color:#fff;border-color:#1d1d1f}} .fehler{{color:#b00020}}
ul{{padding-left:1.2rem}} small{{color:#666}}
</style></head><body>{inhalt}</body></html>"""


def html_antwort(titel: str, inhalt: str, csp: str, status: int = 200) -> Antwort:
    a = Antwort(status, SEITE.format(titel=e(titel), inhalt=inhalt).encode())
    a.header("Content-Type", "text/html; charset=utf-8")
    a.header("Content-Security-Policy", csp)
    a.header("X-Frame-Options", "DENY")
    a.header("Referrer-Policy", "no-referrer")
    a.header("X-Content-Type-Options", "nosniff")
    a.header("Cache-Control", "no-store")
    return a
