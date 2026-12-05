"""Prüfung von Beitragstexten vor dem Speichern.

Zwei Teile:

* ``bereinigen`` entfernt unsichtbare Zeichen (z. B. Zero-Width-Space), die
  KI-Texte oft enthalten und die auf Plattformen als Wasserzeichen oder
  Darstellungsfehler auffallen.
* ``hinweise`` liefert Warnungen, die den Entwurf nicht blockieren: was im Feed
  vor dem „… mehr“ sichtbar ist, Begrüßung oder Hashtag am Anfang,
  Füll-Hashtags, mehrere Handlungsaufforderungen, Wörter, die die Marke nicht
  verwenden will.

Die Regeln sind eigene Umsetzungen; die Ideen stammen aus
instagram-agent-skill (MIT), siehe THIRD_PARTY_NOTICES.md.
"""

from __future__ import annotations

import re
import unicodedata

# Ungefähr so viele Zeichen zeigt der Instagram-Feed vor „… mehr“.
SICHTBAR = 125

# Seit 18.12.2025 erlaubt Instagram höchstens 5 Hashtags je Beitrag/Reel.
HASHTAG_MAX = {"instagram": 5}

UNSICHTBAR = {
    "​", "‌", "‍", "⁠", "﻿", "­", "᠎", "؜",
    "‎", "‏", "‪", "‫", "‬", "‭", "‮",
    "⁡", "⁢", "⁣", "⁤", "⁦", "⁧", "⁨", "⁩",
}
# U+200D (Zero-Width-Joiner) verbindet Emoji-Folgen (z. B. Familie, Flaggen) und
# bleibt deshalb zwischen zwei Emoji erhalten.
_ZWJ = "‍"

HASHTAG_IM_TEXT = re.compile(r"(?:^|(?<=\s))#(\w+)", re.UNICODE)

FUELL_TAGS = {"viral", "fyp", "foryou", "foryoupage", "explore", "explorepage", "trending", "instagood",
              "love", "follow", "like4like", "follow4follow", "reels", "reelsinstagram", "viralreels",
              "instadaily", "keşfet", "kesfet"}

BEGRUESSUNG = re.compile(
    r"^\s*(hallo|hi|hey|servus|grüß gott|guten (morgen|tag|abend)|liebe (leute|community)|hello|"
    r"merhaba|selam|günaydın)\b", re.IGNORECASE)

AUFRUFE = [
    (re.compile(r"(?i)\b(kommentier\w*|comment|yorum\w*)\b"), "kommentieren"),
    (re.compile(r"(?i)\b(dm|direktnachricht|schreib(t)? (mir|uns)|mesaj at)\b"), "Nachricht schreiben"),
    (re.compile(r"(?i)\b(speicher\w*|save this|kaydet)\b"), "speichern"),
    (re.compile(r"(?i)\b(teil(e|t) (das|diesen|es)|share this|paylaş)\b"), "teilen"),
    (re.compile(r"(?i)\b(folg(e|t) (uns|mir)|follow (us|me)|takip et)\b"), "folgen"),
    (re.compile(r"(?i)\b(link in (der )?bio|bio'daki link)\b"), "Link in Bio"),
]


def _ist_emoji(zeichen: str) -> bool:
    return unicodedata.category(zeichen) == "So" or "\U0001f000" <= zeichen <= "\U0001faff"


def bereinigen(text: str) -> tuple[str, int]:
    """Entfernt unsichtbare Zeichen. Gibt (Text, Anzahl entfernter Zeichen) zurück."""
    ergebnis = []
    entfernt = 0
    for i, z in enumerate(text):
        if z in UNSICHTBAR:
            if (z == _ZWJ and 0 < i < len(text) - 1 and _ist_emoji(text[i - 1])
                    and _ist_emoji(text[i + 1])):
                ergebnis.append(z)
                continue
            entfernt += 1
            continue
        ergebnis.append(z)
    return "".join(ergebnis), entfernt


def hashtags_im_text(text: str) -> list[str]:
    return HASHTAG_IM_TEXT.findall(text)


def alle_hashtags(text: str, tags: list[str]) -> list[str]:
    """Hashtags aus Text und Liste, ohne Doppelte (Groß/Klein egal)."""
    gesehen, ergebnis = set(), []
    for t in hashtags_im_text(text) + list(tags):
        if t.lower() not in gesehen:
            gesehen.add(t.lower())
            ergebnis.append(t)
    return ergebnis


def sichtbarer_anfang(text: str, grenze: int = SICHTBAR) -> str:
    """Was der Feed ungefähr vor „… mehr“ zeigt (erste Zeile, höchstens ``grenze`` Zeichen)."""
    erste = text.strip().split("\n", 1)[0]
    return erste if len(erste) <= grenze else erste[:grenze].rstrip() + "…"


def hinweise(plattform: str, text: str, tags: list[str], verbotene_woerter=()) -> list[dict]:
    """Nicht blockierende Hinweise zum Text. Jeder Hinweis: {code, message}."""
    h = []
    anfang = text.strip()
    if plattform == "instagram":
        erste = anfang.split("\n", 1)[0]
        if len(erste) > SICHTBAR:
            h.append({"code": "anfang_abgeschnitten",
                      "message": f"Die erste Zeile hat {len(erste)} Zeichen; im Feed sind nur etwa {SICHTBAR} "
                                 "sichtbar. Die Kernaussage nach vorne ziehen."})
    if BEGRUESSUNG.match(anfang):
        h.append({"code": "begruessung_am_anfang",
                  "message": "Der Text beginnt mit einer Begrüßung. Besser direkt mit der Aussage beginnen."})
    if anfang.startswith("#"):
        h.append({"code": "hashtag_am_anfang", "message": "Der Text beginnt mit einem Hashtag."})
    fuell = [t for t in alle_hashtags(text, tags) if t.lower() in FUELL_TAGS]
    if fuell:
        h.append({"code": "fuell_hashtags",
                  "message": "Allgemeine Hashtags ohne Zielgruppe: " + ", ".join("#" + t for t in fuell)})
    aufrufe = sorted({name for muster, name in AUFRUFE if muster.search(text)})
    if len(aufrufe) > 1:
        h.append({"code": "mehrere_aufrufe",
                  "message": "Mehrere Handlungsaufforderungen (" + ", ".join(aufrufe) + "). Eine reicht."})
    klein = text.lower()
    treffer = [w for w in verbotene_woerter if w and re.search(r"(?<!\w)" + re.escape(w.lower()) + r"(?!\w)", klein)]
    if treffer:
        h.append({"code": "markenstimme",
                  "message": "Wörter, die die Marke nicht verwendet: " + ", ".join(treffer)})
    return h


# --- Profilbewertung ----------------------------------------------------------
# Eigene Checkliste (100 Punkte). Gewichtung: Was ein Fremder nach einem Reel als
# Erstes sieht (Name, erste Bio-Zeile, angepinnte Beiträge), zählt mehr als das Foto.

def profil_bewerten(name_field: str, bio: str, link=None, has_profile_photo=None, pinned_posts=None,
                    highlights=None, posts_last_30_days=None, keywords=None) -> dict:
    punkte = []

    def wertung(code, max_p, erreicht, ok, fix):
        punkte.append({"item": code, "points": erreicht, "max": max_p,
                       "status": "ok" if erreicht == max_p else ("teilweise" if erreicht else "fehlt"),
                       "note": ok if erreicht == max_p else fix})

    name = name_field.strip()
    bio = bio.strip()
    erste = bio.split("\n", 1)[0].strip()
    begriffe = [k.strip().lower() for k in (keywords or []) if isinstance(k, str) and k.strip()]
    trenner = any(t in name for t in ("|", "·", "•", "-", "–", ":"))
    im_namen = any(b in name.lower() for b in begriffe)
    wertung("name_field", 15, 15 if (im_namen or (trenner and not begriffe)) and len(name) <= 30
            else (7 if len(name) <= 30 and (trenner or im_namen) else 0),
            "Name enthält, was die Marke anbietet.",
            "Im Namensfeld (max. 30 Zeichen, wird durchsucht) neben dem Namen sagen, was ihr anbietet, z. B. "
            "'Café Nord | Kaffee Wien'." + (" Suchbegriff: " + begriffe[0] if begriffe else ""))
    wertung("bio_first_line", 20, 20 if 15 <= len(erste) <= 90 and not BEGRUESSUNG.match(erste)
            else (10 if erste else 0),
            "Erste Bio-Zeile sagt klar, was es hier gibt.",
            "Erste Bio-Zeile: in einem kurzen Satz, was jemand hier bekommt und für wen. Keine Begrüßung.")
    wertung("bio_length", 5, 5 if len(bio) <= 150 else 0, "Bio passt in 150 Zeichen.",
            f"Bio hat {len(bio)} Zeichen; Instagram erlaubt 150.")
    aufruf = any(m.search(bio) for m, _ in AUFRUFE) or re.search(r"(?i)\b(buch|bestell|reservier|termin|jetzt|hier|anmeld)|[↓👇]", bio)
    wertung("bio_call_to_action", 10, 10 if aufruf else 0, "Bio enthält einen nächsten Schritt.",
            "Am Ende der Bio einen nächsten Schritt nennen (z. B. 'Tisch reservieren ↓').")
    wertung("link", 10, 10 if link else 0, "Link ist gesetzt.",
            "Link setzen, am besten die Link-in-Bio-Seite der Marke.")
    wertung("profile_photo", 5, 5 if has_profile_photo else 0, "Profilbild vorhanden.",
            "Profilbild: Logo oder Gesicht, auch klein erkennbar." if has_profile_photo is not None
            else "Unbekannt: Gibt es ein Profilbild?")
    pin = pinned_posts if isinstance(pinned_posts, int) else 0
    wertung("pinned_posts", 15, {3: 15, 2: 10, 1: 5}.get(pin, 0), "Drei Beiträge angepinnt.",
            "Drei Beiträge anpinnen: wer ihr seid, euer bester Beitrag, ein Angebot.")
    hl = [h for h in (highlights or []) if isinstance(h, str) and h.strip()]
    wertung("highlights", 10, 10 if 3 <= len(hl) <= 7 else (5 if hl else 0), "3 bis 7 Highlights.",
            "3 bis 7 Highlights mit klaren Titeln (z. B. Angebot, Über uns, Bewertungen).")
    freq = posts_last_30_days if isinstance(posts_last_30_days, int) else 0
    wertung("posting_frequency", 10, 10 if freq >= 8 else (5 if freq >= 4 else 0),
            "Mindestens 8 Beiträge in 30 Tagen.",
            f"{freq} Beiträge in 30 Tagen; Ziel sind etwa 2 pro Woche.")
    gesamt = sum(p["points"] for p in punkte)
    offen = sorted((p for p in punkte if p["points"] < p["max"]), key=lambda p: p["points"] - p["max"])
    return {"score": gesamt, "max": 100, "items": punkte,
            "fix_first": [p["note"] for p in offen[:3]]}
