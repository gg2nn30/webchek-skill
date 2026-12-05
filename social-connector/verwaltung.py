#!/usr/bin/env python3
"""Verwaltungs-CLI für den Social-Konnektor (nur Standardbibliothek).

Beispiele:
  python3 verwaltung.py nutzer-anlegen kunde@example.com          # Passwort wird abgefragt
  python3 verwaltung.py abo-setzen kunde@example.com aktiv --bis 2027-12-31
  python3 verwaltung.py marke-anlegen kunde@example.com "Café Nord" instagram,tiktok
  python3 verwaltung.py hashtag-set kunde@example.com <marke_id> "Sommer" sommer kaffee
  python3 verwaltung.py statistik-import kunde@example.com <marke_id> daten.csv
  python3 verwaltung.py markenstimme kunde@example.com <marke_id> stimme.json
  python3 verwaltung.py entwurf-status <entwurf_id> freigegeben
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import getpass
import json
import sys

from konnektor.config import Einstellungen
from konnektor.db import Datenbank
from konnektor.sicherheit import jetzt, passwort_hash, zufall
from konnektor.werkzeuge import PLATTFORMEN, STATUS, Werkzeuge, WerkzeugFehler

STAT_SPALTEN = ("plattform", "datum", "beitrag", "impressionen", "reichweite", "likes",
                "kommentare", "shares", "saves", "follower")


def nutzer_id(db, email):
    n = db.eins("SELECT id FROM nutzer WHERE email = ?", (email.strip().lower(),))
    if not n:
        sys.exit(f"Nutzer {email} nicht gefunden.")
    return n["id"]


def marke_pruefen(db, nid, marke_id):
    if not db.eins("SELECT 1 FROM marken WHERE id = ? AND nutzer_id = ?", (marke_id, nid)):
        sys.exit("Marke nicht gefunden.")


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="befehl", required=True)
    s = sub.add_parser("nutzer-anlegen"); s.add_argument("email")
    s = sub.add_parser("abo-setzen"); s.add_argument("email"); s.add_argument("status", choices=["aktiv", "inaktiv"])
    s.add_argument("--bis", help="YYYY-MM-DD (optional)")
    s = sub.add_parser("marke-anlegen"); s.add_argument("email"); s.add_argument("name")
    s.add_argument("plattformen", help="kommagetrennt: " + ",".join(PLATTFORMEN))
    s = sub.add_parser("hashtag-set"); s.add_argument("email"); s.add_argument("marke_id"); s.add_argument("name")
    s.add_argument("tags", nargs="+")
    s = sub.add_parser("statistik-import"); s.add_argument("email"); s.add_argument("marke_id"); s.add_argument("csv")
    s = sub.add_parser("markenstimme"); s.add_argument("email"); s.add_argument("marke_id")
    s.add_argument("json", help="JSON-Datei mit description, audience, tone, language, words_use, "
                                "words_avoid, emoji, examples")
    s = sub.add_parser("entwurf-status"); s.add_argument("entwurf_id"); s.add_argument("status", choices=STATUS)
    a = p.parse_args(argv)
    db = Datenbank(Einstellungen.aus_umgebung().db_pfad)

    if a.befehl == "nutzer-anlegen":
        pw = sys.stdin.readline().rstrip("\n") if not sys.stdin.isatty() else getpass.getpass("Passwort: ")
        if len(pw) < 12:
            sys.exit("Passwort: mindestens 12 Zeichen.")
        nid = "u_" + zufall(12)
        db.ausfuehren("INSERT INTO nutzer VALUES (?, ?, ?, ?)", (nid, a.email.strip().lower(), passwort_hash(pw), jetzt()))
        print(nid)
    elif a.befehl == "abo-setzen":
        nid = nutzer_id(db, a.email)
        bis = int(dt.datetime.fromisoformat(a.bis).replace(tzinfo=dt.timezone.utc).timestamp()) if a.bis else None
        db.ausfuehren("INSERT INTO abos VALUES (?, ?, ?) ON CONFLICT(nutzer_id) DO UPDATE SET "
                      "status = excluded.status, gueltig_bis = excluded.gueltig_bis", (nid, a.status, bis))
        print("ok")
    elif a.befehl == "marke-anlegen":
        nid = nutzer_id(db, a.email)
        plattformen = [x.strip() for x in a.plattformen.split(",") if x.strip()]
        if not plattformen or any(x not in PLATTFORMEN for x in plattformen):
            sys.exit("Plattformen: " + ",".join(PLATTFORMEN))
        mid = "b_" + zufall(12)
        db.ausfuehren("INSERT INTO marken VALUES (?, ?, ?, ?, ?)", (mid, nid, a.name, json.dumps(plattformen), jetzt()))
        print(mid)
    elif a.befehl == "hashtag-set":
        nid = nutzer_id(db, a.email)
        marke_pruefen(db, nid, a.marke_id)
        try:
            tags = Werkzeuge._hashtags(a.tags)
        except WerkzeugFehler as f:
            sys.exit(str(f))
        hid = "h_" + zufall(12)
        db.ausfuehren("INSERT INTO hashtag_sets VALUES (?, ?, ?, ?, ?)", (hid, nid, a.marke_id, a.name, json.dumps(tags)))
        print(hid)
    elif a.befehl == "statistik-import":
        nid = nutzer_id(db, a.email)
        marke_pruefen(db, nid, a.marke_id)
        anzahl = 0
        with open(a.csv, newline="", encoding="utf-8") as f:
            for zeile in csv.DictReader(f):
                if zeile.get("plattform") not in PLATTFORMEN:
                    sys.exit(f"Ungültige Plattform in Zeile {anzahl + 2}.")
                dt.date.fromisoformat(zeile["datum"])
                werte = [int(zeile.get(k) or 0) for k in STAT_SPALTEN[3:9]]
                follower = int(zeile["follower"]) if zeile.get("follower") else None
                db.ausfuehren(
                    "INSERT INTO statistiken (nutzer_id, marke_id, plattform, datum, beitrag, impressionen, reichweite, "
                    "likes, kommentare, shares, saves, follower) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (nid, a.marke_id, zeile["plattform"], zeile["datum"], zeile.get("beitrag") or None, *werte, follower))
                anzahl += 1
        print(f"{anzahl} Zeilen importiert")
    elif a.befehl == "markenstimme":
        nid = nutzer_id(db, a.email)
        marke_pruefen(db, nid, a.marke_id)
        with open(a.json, encoding="utf-8") as f:
            felder = json.load(f)
        if not isinstance(felder, dict):
            sys.exit("Die JSON-Datei muss ein Objekt enthalten.")

        class _App:  # Werkzeuge brauchen nur db
            pass
        app = _App()
        app.db = db
        try:
            ergebnis = Werkzeuge(app, nid).aufrufen("set_brand_voice", dict(felder, brand_id=a.marke_id))
        except WerkzeugFehler as f:
            sys.exit(str(f))
        print(json.dumps(ergebnis["voice"], ensure_ascii=False))
    elif a.befehl == "entwurf-status":
        cur = db.ausfuehren("UPDATE entwuerfe SET status = ?, geaendert = ? WHERE id = ?", (a.status, jetzt(), a.entwurf_id))
        print("ok" if cur.rowcount else "Entwurf nicht gefunden")


if __name__ == "__main__":
    main()
