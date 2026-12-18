"""Beobachtung bewerteter Räder (Paket 3, Hannes 18.12.).

- Start: einmalig die letzten 50 bewerteten Räder, danach kommt jedes neu bewertete Rad dazu.
- Takt: Tage 1–30 nach Erfassung täglich, Tage 31–45 alle 2 Tage, danach Ende.
- Notiert: online seit, jede Preisänderung, reserviert, offline mit Datum und Einstufung.
- Einstufung beim Verschwinden: vorher reserviert oder offline vor Tag 40 → "wohl verkauft",
  sonst / zum Ablauf → "abgelaufen", als verkauft markiert → "verkauft (markiert)".
- Wieder eingestellt (gleiches Erstfoto oder gleicher Titel bei ähnlichem Preis): neuer Eintrag wird
  mit dem alten verknüpft, führt dessen "online seit" weiter, alter Eintrag → "wieder eingestellt".
Alles als Gast (wh.detail ohne Login).
"""
import json
import os
import re
import time
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import willhaben as wh

VIE = ZoneInfo("Europe/Vienna")
ROOT = os.path.join(os.path.dirname(__file__), "..", "data")
PATH = os.path.join(ROOT, "tracking.json")
THUMBS = os.path.join(ROOT, "thumbs")
START_N = 50
DAILY_UNTIL, END_DAY, SOLD_BEFORE_DAY = 30, 45, 40
HASH_DIST = 6


def today():
    return datetime.now(VIE).date()


def _d(v):
    try:
        return date.fromisoformat(str(v)[:10])
    except (TypeError, ValueError):
        return None


def load():
    try:
        with open(PATH, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return None


def save(data):
    with open(PATH, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)


def img_hash(ad_id):
    """64-bit Mittelwert-Hash des gespeicherten Vorschaubilds (hex) oder None."""
    p = os.path.join(THUMBS, f"{ad_id}.jpg")
    if not os.path.exists(p):
        return None
    try:
        from PIL import Image
        im = Image.open(p).convert("L").resize((8, 8))
        px = list(im.getdata())
        avg = sum(px) / 64
        return f"{sum(1 << i for i, v in enumerate(px) if v >= avg):016x}"
    except Exception:  # noqa: BLE001
        return None


def _dist(a, b):
    return bin(int(a, 16) ^ int(b, 16)).count("1")


def norm_title(t):
    return re.sub(r"[^a-z0-9äöüß]", "", (t or "").lower())


def new_entry(r, online_seit=None):
    t = today().isoformat()
    return {"id": r["id"], "titel": r.get("title", ""), "url": r.get("url", ""),
            "erfasst": t, "online_seit": (online_seit or r.get("online_seit") or "")[:10],
            "online_seit_original": (online_seit or r.get("online_seit") or "")[:10],
            "preise": [{"datum": t, "preis": r.get("price")}] if r.get("price") else [],
            "status": "verfuegbar", "status_seit": t, "reserviert_seit": "", "offline_seit": "",
            "einstufung": "", "aktiv": True, "letzte_pruefung": t, "ablauf": "",
            "bild": img_hash(r["id"]), "wieder_eingestellt_von": "", "wieder_eingestellt_als": ""}


def ensure(checked):
    """Tracking-Datei anlegen (einmalig: die letzten 50 bewerteten) und zurückgeben."""
    data = load()
    if data is not None:
        return data
    rated = [r for r in checked.values() if r.get("calc") and r.get("verdict") != "aussortiert"]
    rated.sort(key=lambda r: r.get("erfasst", ""), reverse=True)
    data = {}
    for r in rated[:START_N]:
        e = new_entry(r)
        e["erfasst"] = (r.get("erfasst") or e["erfasst"])[:10]
        data[r["id"]] = e
    save(data)
    print(f"Tracking angelegt: {len(data)} Räder")
    return data


def find_relist(data, d, h):
    """Passt eine neue Anzeige zu einem schon beobachteten Rad? -> alte id oder None."""
    nt = norm_title(d.get("title"))
    for oid, e in data.items():
        if oid == d["id"] or e.get("wieder_eingestellt_als"):
            continue
        if h and e.get("bild") and _dist(h, e["bild"]) <= HASH_DIST:
            return oid
        last = (e.get("preise") or [{}])[-1].get("preis")
        if len(nt) >= 15 and nt == norm_title(e.get("titel")) and last and d.get("price") \
                and abs(d["price"] - last) <= 0.25 * last:
            return oid
    return None


def on_checked(d, rated):
    """Aus record_check: neue Räder aufnehmen, Wiedereinstellungen erkennen. d = detail-dict."""
    data = load()
    if data is None or d["id"] in data:
        return
    h = img_hash(d["id"])
    old = find_relist(data, d, h)
    if not (rated or old):
        return
    e = new_entry(d)
    e["bild"] = h
    if old:
        o = data[old]
        e["online_seit_original"] = o.get("online_seit_original") or o.get("online_seit") or e["online_seit"]
        e["wieder_eingestellt_von"] = old
        e["preise"] = (o.get("preise") or []) + e["preise"]
        o["wieder_eingestellt_als"] = d["id"]
        o["einstufung"] = "wieder eingestellt (nicht verkauft)"
        o["aktiv"] = False
        if not o.get("offline_seit"):
            o["offline_seit"] = today().isoformat()
        print(f"  wieder eingestellt: {d['id']} = früher {old}")
    data[d["id"]] = e
    save(data)


def due(e, t):
    start, last = _d(e.get("erfasst")) or t, _d(e.get("letzte_pruefung"))
    day = (t - start).days
    if day > END_DAY:
        return "ende"
    if last == t:
        return None
    if day <= DAILY_UNTIL:
        return "jetzt"
    return "jetzt" if not last or (t - last).days >= 2 else None


def classify(e, t, raw_status):
    if raw_status == "verkauft":
        return "verkauft (markiert)"
    if e.get("reserviert_seit"):
        return "wohl verkauft (vorher reserviert)"
    end = _d(e.get("ablauf"))
    if end and t >= end - timedelta(days=1):
        return "abgelaufen"
    online = _d(e.get("online_seit"))
    if online and (t - online).days < SOLD_BEFORE_DAY:
        return "wohl verkauft"
    return "abgelaufen"


def run(max_minutes=15):
    data = load()
    if not data:
        print("kein Tracking")
        return
    t, deadline, n = today(), time.time() + 60 * max_minutes, 0
    for e in data.values():
        if not e.get("aktiv"):
            continue
        what = due(e, t)
        if what == "ende":
            e["aktiv"], e["einstufung"] = False, e.get("einstufung") or "Beobachtung beendet (nach 45 Tagen noch online)"
            continue
        if not what:
            continue
        if time.time() > deadline:
            print("Tracking: Zeit um, Rest beim nächsten Mal")
            break
        try:
            d = wh.detail(e["id"])
        except Exception as ex:  # noqa: BLE001
            print("Tracking-Fehler", e["id"], ex)
            continue
        n += 1
        time.sleep(1.5)
        ts = t.isoformat()
        e["letzte_pruefung"] = ts
        st = d.get("status")
        if st in ("geloescht", "verkauft"):
            e["status"], e["status_seit"], e["offline_seit"] = "offline", ts, ts
            e["einstufung"], e["aktiv"] = classify(e, t, st), False
            continue
        e["ablauf"] = (d.get("ablauf") or e.get("ablauf") or "")[:10]
        if d.get("online_seit") and not e.get("online_seit"):
            e["online_seit"] = d["online_seit"][:10]
            e["online_seit_original"] = e.get("online_seit_original") or e["online_seit"]
        if st != e.get("status"):
            e["status"], e["status_seit"] = st, ts
            if st == "reserviert" and not e.get("reserviert_seit"):
                e["reserviert_seit"] = ts
        p = d.get("price")
        if p and (not e["preise"] or e["preise"][-1]["preis"] != p):
            e["preise"].append({"datum": ts, "preis": p})
    save(data)
    print(f"Tracking: {n} Anzeigen geprüft, {sum(1 for e in data.values() if e.get('aktiv'))} aktiv")


def summary(e):
    """Kennzahlen für Excel/Bericht."""
    pr = [x["preis"] for x in e.get("preise") or [] if x.get("preis")]
    cuts = [(a, b) for a, b in zip(pr, pr[1:]) if b < a]
    total = round((pr[-1] / pr[0] - 1) * 100) if len(pr) >= 2 and pr[0] else 0
    on = _d(e.get("online_seit_original") or e.get("online_seit"))
    off = _d(e.get("offline_seit"))
    return {"senkungen": len(cuts), "senkung_pct": total, "preis_start": pr[0] if pr else None,
            "preis_jetzt": pr[-1] if pr else None, "online_seit": on,
            "tage_online": ((off or today()) - on).days if on else None,
            "offline": bool(off), "wieder": bool(e.get("wieder_eingestellt_von"))}


def short(e):
    s = summary(e)
    parts = []
    if s["online_seit"]:
        parts.append(f"online seit {s['online_seit']:%d.%m.} ({s['tage_online']} T)")
    if s["senkungen"]:
        parts.append(f"{s['senkungen']}× gesenkt, {s['senkung_pct']} %")
    if e.get("status") == "reserviert":
        parts.append(f"reserviert seit {_d(e['status_seit']):%d.%m.}")
    if e.get("offline_seit"):
        parts.append(f"offline seit {_d(e['offline_seit']):%d.%m.}")
    if e.get("einstufung"):
        parts.append(e["einstufung"])
    if s["wieder"]:
        parts.insert(0, "🔁 wieder eingestellt")
    return " · ".join(parts)
