"""Hannes 20.12.: wie viele Bikes hat der Roboter pro Tag geprüft? -> data/tageszaehler.csv (eine Zeile pro Tag, Wiener Datum).

Gezählt wird jedes Rad, das die Suche im Detail angesehen hat (record_check), pro Tag nur einmal je Anzeige.
Die Anzeigen-IDs des laufenden Tages liegen in data/.tag_ids.json (wird jeden Tag neu begonnen).
"""
import csv
import json
import os
from datetime import datetime
from zoneinfo import ZoneInfo

ROOT = os.path.join(os.path.dirname(__file__), "..", "data")
VIE = ZoneInfo("Europe/Vienna")
CSV = os.path.join(ROOT, "tageszaehler.csv")
IDS = os.path.join(ROOT, ".tag_ids.json")
HEADER = ["datum", "geprueft", "bewertet", "aussortiert", "defekt", "alarm", "deal", "hinweis"]


def _today():
    return datetime.now(VIE).strftime("%Y-%m-%d")


def _load_ids():
    try:
        d = json.load(open(IDS, encoding="utf-8"))
    except (OSError, ValueError):
        d = {}
    if d.get("datum") != _today():
        first = not d
        d = {"datum": _today(), "ids": {}}
        if first:  # allererster Lauf: heute schon Geprüftes aus geprueft.json übernehmen (Feld geprueft = letzte Prüfung)
            try:
                chk = json.load(open(os.path.join(ROOT, "geprueft.json"), encoding="utf-8"))
            except (OSError, ValueError):
                chk = {}
            for k, r in chk.items():
                if (r.get("geprueft") or "")[:10] == d["datum"]:
                    d["ids"][str(k)] = {"v": r.get("verdict") or "", "d": bool(r.get("defekt"))}
    return d


def _row(d):
    v = list(d["ids"].values())
    verd = [x["v"] for x in v]
    return {"datum": d["datum"], "geprueft": len(v),
            "bewertet": sum(1 for x in verd if x != "aussortiert"),
            "aussortiert": sum(1 for x in verd if x == "aussortiert"),
            "defekt": sum(1 for x in v if x["d"]),
            "alarm": sum(1 for x in verd if x.startswith("Alarm")),
            "deal": sum(1 for x in verd if x.startswith("Deal")),
            "hinweis": sum(1 for x in verd if x.startswith("Markt"))}


def rows():
    if not os.path.exists(CSV):
        return []
    return list(csv.DictReader(open(CSV, encoding="utf-8"), delimiter=";"))


def _write_today(row):
    old = [r for r in rows() if r.get("datum") != row["datum"]]
    allr = sorted(old + [row], key=lambda r: r["datum"])
    with open(CSV, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, HEADER, delimiter=";", extrasaction="ignore")
        w.writeheader()
        w.writerows(allr)


def count(ad_id, verdict, defect=False):
    """Von record_check aufgerufen. Gleiche Anzeige am selben Tag zählt einmal (letztes Urteil gilt)."""
    d = _load_ids()
    d["ids"][str(ad_id)] = {"v": verdict or "", "d": bool(defect) or d["ids"].get(str(ad_id), {}).get("d", False)}
    with open(IDS, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False)
    _write_today(_row(d))


def today():
    """Zahlen des heutigen Tages (für den Abend-Push)."""
    return _row(_load_ids())


def yesterday():
    """Zeile des Vortags aus der CSV (oder None)."""
    from datetime import timedelta
    y = (datetime.now(VIE) - timedelta(days=1)).strftime("%Y-%m-%d")
    return next((r for r in rows() if r.get("datum") == y), None)
