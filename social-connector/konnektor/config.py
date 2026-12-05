"""Einstellungen aus Umgebungsvariablen."""

from __future__ import annotations

import os
from dataclasses import dataclass, field

STANDARD_REDIRECT_HOSTS = ("claude.ai", "claude.com", "chatgpt.com", "localhost", "127.0.0.1")
STANDARD_BILD_HOSTS = ("canva.com",)


def _zahl(name: str, standard: int) -> int:
    wert = os.environ.get(name)
    return int(wert) if wert else standard


@dataclass
class Einstellungen:
    basis_url: str = "http://127.0.0.1:8080"
    db_pfad: str = "konnektor.sqlite3"
    medien_pfad: str = "medien"
    redirect_hosts: tuple = STANDARD_REDIRECT_HOSTS
    max_clients: int = 500
    client_ttl: int = 24 * 3600
    max_bild: int = 20 * 1024 * 1024
    max_video: int = 300 * 1024 * 1024
    max_base64_video: int = 20 * 1024 * 1024
    access_ttl: int = 3600
    refresh_ttl: int = 30 * 24 * 3600
    code_ttl: int = 300
    sitzung_ttl: int = 12 * 3600
    upload_ttl: int = 3600
    proxy_vertrauen: bool = False
    seite_adapter: str = "lokal"
    seite_url: str = ""
    seite_schluessel: str = field(default="", repr=False)
    bild_hosts: tuple = STANDARD_BILD_HOSTS
    vorschau_ttl: int = 30 * 60
    # Grenzwerte für die Ratenbegrenzung: (Anzahl, Sekunden)
    limits: dict = field(default_factory=lambda: {
        "register": (10, 3600),
        "anmelden": (10, 900),
        "token": (60, 60),
        "mcp": (240, 60),
        "hochladen": (30, 3600),
    })

    @property
    def sicher(self) -> bool:
        return self.basis_url.startswith("https://")

    @classmethod
    def aus_umgebung(cls) -> "Einstellungen":
        hosts = os.environ.get("KONNEKTOR_REDIRECT_HOSTS")
        bild_hosts = os.environ.get("KONNEKTOR_BILD_HOSTS")
        return cls(
            basis_url=os.environ.get("KONNEKTOR_BASIS_URL", cls.basis_url).rstrip("/"),
            db_pfad=os.environ.get("KONNEKTOR_DB", cls.db_pfad),
            medien_pfad=os.environ.get("KONNEKTOR_MEDIEN", cls.medien_pfad),
            redirect_hosts=tuple(h.strip().lower() for h in hosts.split(",") if h.strip())
            if hosts else STANDARD_REDIRECT_HOSTS,
            max_clients=_zahl("KONNEKTOR_MAX_CLIENTS", cls.max_clients),
            client_ttl=_zahl("KONNEKTOR_CLIENT_TTL", cls.client_ttl),
            max_video=_zahl("KONNEKTOR_MAX_VIDEO", cls.max_video),
            proxy_vertrauen=os.environ.get("KONNEKTOR_PROXY_VERTRAUEN") == "1",
            seite_adapter=os.environ.get("KONNEKTOR_SEITE", cls.seite_adapter),
            seite_url=os.environ.get("KONNEKTOR_SEITE_URL", ""),
            seite_schluessel=os.environ.get("KONNEKTOR_SEITE_SCHLUESSEL", ""),
            bild_hosts=tuple(h.strip().lower() for h in bild_hosts.split(",") if h.strip())
            if bild_hosts is not None else STANDARD_BILD_HOSTS,
        )
