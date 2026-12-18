"""Willhaben E-Bike robot.

  python bot/main.py search   # every ~10 min: new defekt/unfall bikes + Bosch deals
  python bot/main.py watch    # 3x daily: check watchlist for price/text/status changes
  python bot/main.py merkliste  # 1x daily: new ads from Hannes' willhaben-Merkliste -> watchlist (needs WH_COOKIE)

Only reads public willhaben pages. Never buys or contacts anyone.
"""
import csv
import hashlib
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(__file__))
import value as val  # noqa: E402
import tracking  # noqa: E402
import vision  # noqa: E402
import willhaben as wh  # noqa: E402

ROOT = os.path.join(os.path.dirname(__file__), "..", "data")
BIKES = os.path.join(ROOT, "fahrraeder")
STATE = os.path.join(ROOT, ".state.json")
TOPIC = os.environ.get("NTFY_TOPIC", "wh-ebike-zzee721a6z")
NTFY = "https://ntfy.sh"
VIE = ZoneInfo("Europe/Vienna")

MAX_PRICE = 1500  # gilt für alle Suchen (Hannes 18.12.)
ONLY_PRIVATE = True
MIN_YEAR = 2018
DEAL = 0.25
ALERT = 0.35
DRY = os.environ.get("DRY_RUN") == "1"


def now():
    return datetime.now(VIE).strftime("%Y-%m-%d %H:%M")


def load(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return default


def save(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)


def append_csv(name, header, row):
    path = os.path.join(ROOT, name)
    new = not os.path.exists(path)
    with open(path, "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f, delimiter=";")
        if new:
            w.writerow(header)
        w.writerow(row)


def push(title, msg, url=None, prio="high", tags="bike,moneybag"):
    print(f"[push] {title} | {msg}")
    if DRY:
        return
    headers = {"Title": title.encode("utf-8"), "Priority": prio, "Tags": tags}
    if url:
        headers["Click"] = url
    req = urllib.request.Request(f"{NTFY}/{TOPIC}", data=msg.encode("utf-8"), headers=headers)
    try:
        urllib.request.urlopen(req, timeout=20).read()
    except Exception as e:
        print("ntfy failed:", e)


def eur(x):
    return "?" if x is None else f"{x:,.0f} €".replace(",", ".")


DEFECT_RE = re.compile(r"defekt|unfall|sturzschaden|rahmenbruch|kaputt|beschädigt|beschaedigt|bastler|"
                       r"motorschaden|akku\s*(ist\s*)?(tot|kaputt|defekt)|fehlermeldung|error\s*\d|geht nicht|"
                       r"funktioniert nicht|ersatzteilspender", re.I)


OTHER_MOTOR_RE = re.compile(r"shimano\s*steps|\bsteps\s*e\d|yamaha|bafang|panasonic|ananda|mivice|"
                            r"fazua|mahle|giant\s*syncdrive|heckmotor|hinterradmotor|"
                            r"frontmotor|vorderradmotor|nabenmotor", re.I)
VISION_PER_DAY = int(os.environ.get("VISION_PER_DAY", "50"))  # cost cap: ~1.5 Cent per bike -> max ~22 €/Monat


def vision_budget(state):
    v = state.setdefault("vision", {})
    today = datetime.now(VIE).strftime("%Y-%m-%d")
    if v.get("date") != today:
        v["date"], v["n"] = today, 0
    if v["n"] >= VISION_PER_DAY:
        return False
    v["n"] += 1
    return True


def is_defect(ad, zustand=""):
    txt = f"{ad['title']} {ad.get('snippet', '')} {ad.get('description', '')}"
    if re.search(r"nicht\s+defekt|kein(e|en)?\s+(unfall|defekt)|unfallfrei", txt, re.I) and "defekt" not in zustand.lower():
        txt = re.sub(r"nicht\s+defekt|kein(e|en)?\s+(unfall|defekt)|unfallfrei", "", txt, flags=re.I)
    return "defekt" in zustand.lower() or bool(DEFECT_RE.search(txt))


PII_RE = re.compile(r"(\+?\d[\d /-]{7,}\d)|([\w.+-]+@[\w-]+\.[\w.]+)")


def scrub(text):
    """Remove phone numbers and e-mail addresses of sellers before storing text."""
    return PII_RE.sub("[entfernt]", text or "")


DEAL_HEADER = ["erfasst", "id", "modell", "titel", "preis", "schaetzwert", "rabatt_%", "jahr", "laufleistung_km",
               "uvp", "uvp_quelle", "kaufrabatt_%", "altersabschlag_%", "privatabschlag_%", "km_abschlag_%",
               "system2_%", "servicekosten", "entfernung_km", "link"]


def deal_row(d, e, disc, y, odo, model_txt):
    return [now(), d["id"], model_txt, d["title"], d["price"], e["value"], round(disc * 100), y, odo or "",
            e["uvp"], e["uvp_quelle"], e["kaufrabatt_pct"], e["altersabschlag_pct"], e["privatabschlag_pct"],
            e["km_abschlag_pct"], e["system_abschlag_pct"], e["servicekosten"], d["km"], d["url"]]


def bike_report(d, est=None, note=""):
    os.makedirs(BIKES, exist_ok=True)
    path = os.path.join(BIKES, f"{d['id']}.md")
    lines = [f"# {d['title']}", "", f"- Link: {d['url']}", f"- Preis: {eur(d.get('price'))}",
             f"- Ort: {d.get('location', '')} ({d.get('km', '?')} km von 4493)",
             f"- Zustand: {d.get('zustand') or '?'}", f"- Status: {d.get('status', '?')}",
             f"- Erfasst: {now()}"]
    if note:
        lines.append(f"- Hinweis: {note}")
    if est:
        e = est
        lines += ["", "## Preisbildung (Dossier-Methode)",
                  "| Schritt | Wert |", "|---|---|",
                  f"| Antrieb | {e['drive']} |",
                  f"| UVP ({e['uvp_quelle']}) | {eur(e['uvp'])} |",
                  f"| − vermuteter Rabatt beim Kauf ({e['year']}) | −{e['kaufrabatt_pct']} % → {eur(e['strassenpreis'])} |",
                  f"| − Altersabschlag ({e['age']} J.) | −{e['altersabschlag_pct']} % → Händlerwert {eur(e['haendlerwert'])} |",
                  f"| − Privat statt Händler | −{e['privatabschlag_pct']} % → {eur(e['intact_value'])} |",
                  f"| km-Korrektur ({str(e['mileage']) + ' km' if e.get('mileage') else 'km unbekannt'}) | {e['km_abschlag_pct']:+} % |",
                  f"| Bosch System 2 | {e['system_abschlag_pct']} % |",
                  f"| Zustand | ×{e['condition_factor']} {', '.join(e['condition_notes'])} |",
                  f"| − Servicekosten | −{eur(e['servicekosten'])} |",
                  f"| Marktcheck | {e['comparables']} Vergleichsinserate" + (f", Median {eur(e['comparable_median'])}" if e.get('comparable_median') else "")
                  + (" → gedeckelt" if e.get('gedeckelt') else "") + " |",
                  f"| **Geschätzter Privatwert** | **{eur(e['value'])}** |",
                  f"| **Rabatt zum Angebot** | **{e.get('discount', 0) * 100:.0f} %** |"]
    lines += ["", "## Beschreibung", "", scrub(d.get("description", ""))[:4000], ""]
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))


# ---------------------------------------------------------------- watchlist add via ntfy
CHECKED = os.path.join(ROOT, "geprueft.json")
EXCEL_LAYOUT = "A"   # Layout Blatt "Bewertung": A Liste, B Karten, C Rechenweg-Spalten
BACKFILL = False  # recheck mode: only record, no pushes / csv / watchlist / state


def record_check(d, verdict, reason, year=None, year_src="", vis=None, est=None, disc=None, odo=None, defect=False):
    """Every bike the search looked at in detail -> data/geprueft.json (with photo thumb + calculation)."""
    data = load(CHECKED, {})
    old = data.get(d["id"], {})
    e = dict(est or {})
    e.pop("condition_notes", None)
    data[d["id"]] = {
        "id": d["id"], "erfasst": old.get("erfasst") or now(), "geprueft": now(),
        "title": d.get("title", ""), "url": d.get("url", ""), "price": d.get("price"),
        "entfernung_km": d.get("km"), "ort": d.get("location") or "", "zustand": d.get("zustand") or "",
        "online_seit": (d.get("online_seit") or "")[:10], "kategorie": d.get("kategorie") or "",
        "verdict": verdict, "grund": reason, "defekt": bool(defect),
        "jahr": year, "jahr_quelle": year_src, "laufleistung_km": odo,
        "motor_text": "Bosch" if val.is_bosch(f"{d.get('title','')} {d.get('description','')}") else
                      "Brose" if val.is_brose(f"{d.get('title','')} {d.get('description','')}") else "",
        "vision": {k: (vis or {}).get(k) for k in ("marke", "modell", "modelljahr", "motor_hersteller", "bosch_linie",
                                                     "akku_wh", "uvp_eur", "laufleistung_km", "schaeden", "sicherheit",
                                                     "quelle", "notiz")} if vis else None,
        "calc": e or None, "zustand_notizen": (est or {}).get("condition_notes") or [],
        "rabatt_pct": round(disc * 100) if disc is not None else None,
        "thumb": bool(d.get("images")),
    }
    if d.get("images"):
        ensure_thumb(d["id"], d["images"][0])
    # bewertete Räder bleiben dauerhaft, aussortierte nur die letzten 800
    out = [k for k in data if data[k].get("verdict") == "aussortiert"]
    if len(out) > 800:
        for k in sorted(out, key=lambda k: data[k].get("geprueft", ""))[:-800]:
            data.pop(k)
    save(CHECKED, data)
    if not BACKFILL:
        try:
            tracking.on_checked(d, rated=verdict != "aussortiert")
        except Exception as e:  # noqa: BLE001
            print("Tracking (Aufnahme) fehlgeschlagen:", e)


def run_tracking():
    tracking.ensure(load(CHECKED, {}))
    tracking.run()
    write_bewertungen()


def _e(x):
    return eur(x) if x is not None else "?"


def explain_price(r):
    """Markdown-Rechenweg für ein geprüftes Rad (aus geprueft.json)."""
    c, v = r.get("calc") or {}, r.get("vision") or {}
    L = []
    if v:
        L.append(f"- **Erkannt (Fotos/Spezifikation, Sicherheit {v.get('sicherheit') or '?'}):** "
                 f"{v.get('marke') or '?'} {v.get('modell') or ''}, Modelljahr {v.get('modelljahr') or '?'}, "
                 f"Motor {((v.get('motor_hersteller') or '?') + ' ' + (v.get('bosch_linie') or '')).strip()}, "
                 f"Akku {str(v.get('akku_wh')) + ' Wh' if v.get('akku_wh') else '?'}, UVP {_e(v.get('uvp_eur'))}")
        if v.get("notiz"):
            L.append(f"  - Notiz: {v['notiz']}")
        if v.get("schaeden"):
            L.append(f"  - Schäden laut Foto/Text: {v['schaeden']}")
    L.append(f"- **Modelljahr:** {r.get('jahr') or '?'} (Quelle: {r.get('jahr_quelle') or '?'})"
             f" · **Laufleistung:** {str(r['laufleistung_km']) + ' km' if r.get('laufleistung_km') else 'unbekannt'}")
    if not c:
        return L
    y = c.get("year")
    km = c.get("mileage")
    steps = [
        ("1. Neupreis (UVP)", f"{_e(c.get('uvp'))} ({c.get('uvp_quelle')}"
         + ("" if c.get("uvp_quelle") == "Spezifikation" else f"; Antrieb {c.get('drive')}, Marke {c.get('brand') or 'Standard'}"
            f", Akku {c.get('battery_wh') or '?'} Wh") + ")"),
        ("2. Kaufrabatt", f"−{c.get('kaufrabatt_pct')} % (üblich für Modelljahr {y}) → Straßenpreis {_e(c.get('strassenpreis'))}"),
        ("3. Alterswertverlust", f"−{c.get('altersabschlag_pct')} % ({c.get('age')} Jahre) → Händlerwert {_e(c.get('haendlerwert'))}"),
        ("4. Privatverkauf", f"−{c.get('privatabschlag_pct')} % → {_e(c.get('intact_value'))}"),
        ("5. Kilometer", f"{c.get('km_abschlag_pct') or 0:+g} % ({f'{km} km' if km else 'km unbekannt'})"),
        ("6. Motorsystem", f"{c.get('system_abschlag_pct') or 0:+d} %" + (" (Bosch System 2, kein Smart System)" if c.get("system_abschlag_pct") else "")),
        ("7. Zustand", f"× {c.get('condition_factor')}" + (f" ({'; '.join(r.get('zustand_notizen') or [])})" if r.get("zustand_notizen") else
                                                       " (neuwertig +5 %)" if c.get("condition_factor") == 1.05 else "")),
        ("8. Service/Durchsicht", f"−{c.get('service_pct', 5)} % = −{_e(c.get('servicekosten'))}"),
    ]
    steps.append(("9. Marktcheck", market_text(c)))
    L += ["", "| Schritt | Rechnung |", "|---|---|"] + [f"| {a} | {b} |" for a, b in steps]
    L.append(f"| **Schätzwert** | **{_e(c.get('value'))}** |")
    if r.get("price"):
        L.append(f"| Angebotspreis | {_e(r['price'])} → **{r.get('grund')}** |")
    return L


def run_revalue():
    """Bewertete Räder aus geprueft.json mit aktueller Methode neu rechnen (5 % Durchsicht, neue Vergleichssuche)."""
    data = load(CHECKED, {})
    for r in data.values():
        c = r.get("calc")
        if not c:
            continue
        v = r.get("vision") or {}
        if c.get("strassenpreis") and c.get("age") is not None:  # neue Alterskurve
            keep = val.age_keep(c["age"])
            c["altersabschlag_pct"] = round((1 - keep) * 100)
            c["haendlerwert"] = round(c["strassenpreis"] * keep)
            c["intact_value"] = round(c["haendlerwert"] * (1 - val.PRIVAT_ABSCHLAG))
        before = c["intact_value"] * (1 + c["km_abschlag_pct"] / 100) * (1 + c["system_abschlag_pct"] / 100) * c["condition_factor"]
        c["service_pct"] = round(val.SERVICE_PCT * 100)
        c["servicekosten"] = round(before * val.SERVICE_PCT)
        c["value"] = c["formelwert"] = max(50, round(before - c["servicekosten"]))
        motor = "specialized" if "Brose" in (c.get("drive") or "") else "bosch"
        med, n, comps = val.comparable_median(r["title"], c.get("year"), motor, text=f"{c.get('drive')} {v.get('modell') or ''}",
                                              brand=v.get("marke"), model=v.get("modell"), exclude_id=r["id"])
        time.sleep(1)
        c.update(comparables=n, comparable_median=med, gedeckelt=False, markt_interessant=False,
                 vergleiche=sorted(comps, key=lambda x: x["preis"])[:15])
        if med:
            mv = med * c["condition_factor"]
            if c["value"] > mv * val.CAP_FACTOR:
                c["value"], c["gedeckelt"] = round(mv * val.CAP_FACTOR), True
            elif mv >= c["value"] * val.HINT_FACTOR:
                c["markt_interessant"] = True
        disc = 1 - r["price"] / c["value"] if r.get("price") else None
        if disc is not None:
            hint = c["markt_interessant"] and disc < DEAL and r["price"] <= (med or 0) * c["condition_factor"] * val.HINT_PRICE
            r["rabatt_pct"] = round(disc * 100)
            r["verdict"] = "Alarm ≥35%" if disc >= ALERT else "Deal ≥25%" if disc >= DEAL else "Markt-Hinweis" if hint else "bewertet"
            r["grund"] = f"{round(disc * 100)} % unter Schätzwert" if disc >= 0 else f"{round(-disc * 100)} % über Schätzwert"
        print(f"{r['title'][:40]:40} {eur(r.get('price')):>8} Formel {eur(c['formelwert']):>8} Markt {eur(med):>8} ({n}) -> {r['verdict']}")
    save(CHECKED, data)
    write_bewertungen()


def market_text(c):
    n, med = c.get("comparables") or 0, c.get("comparable_median")
    if not med:
        return f"nur {n} wirklich vergleichbare Privatangebote (mind. {val.MIN_COMPARABLES} nötig) → kein Marktwert"
    t = f"Median von {n} vergleichbaren Privatangeboten × 0,9 = {_e(med)}"
    if c.get("gedeckelt"):
        return t + " → Wert auf Marktniveau gedeckelt"
    if c.get("markt_interessant"):
        return t + " → Markt deutlich höher als Formel: interessant!"
    return t + " → passt zur Formel"


def write_bewertungen():
    """data/BEWERTUNGEN.md: jedes geprüfte Rad mit Begründung bzw. Rechenweg zum Schätzwert."""
    data = load(CHECKED, {})
    rows = sorted(data.values(), key=lambda r: r.get("geprueft", ""), reverse=True)
    rated = [r for r in rows if r.get("calc")]
    out = [r for r in rows if not r.get("calc")]
    L = ["# Bewertungsprotokoll – jedes geprüfte E-Bike", "",
         f"Stand {now()} · {len(rows)} Räder geprüft · {len(rated)} mit Schätzwert · {len(out)} aussortiert", "",
         "**Methode:** Neupreis (UVP aus Spezifikation, sonst geschätzt nach Motor/Marke/Akku) − Kaufrabatt je Modelljahr "
         "→ Alterswertverlust (Restwert 0,75 × 0,87^(Alter−1)) → Privatverkauf −15 % → Kilometer (<2.000 +5 %, ≤7.000 ±0, "
         "≤15.000 −7,5 %, darüber −15 %) → Bosch System 2 −5 % → Zustand/Schäden → Durchsicht −5 % = Formelwert. "
         "Marktcheck: nur private, intakte Räder gleicher Marke, gleicher Radtyp und Motorklasse, Baujahr ±2; ab 8 Vergleichen "
         "gilt Median × 0,9 als Marktwert – Obergrenze, und bei Markt ≥ 1,5 × Formel gibt es einen 💡-Hinweis. "
         "Deal ab 25 %, Alarm ab 35 % unter Schätzwert. Details: BEWERTUNG.xlsx, Blatt 1.", "",
         "## Räder mit Schätzwert (neueste zuerst)", ""]
    for r in rated:
        L += [f"### [{r['title']}]({r['url']}) – {_e(r.get('price'))} · {r['verdict']}", "",
              f"Geprüft {r.get('geprueft')} · {r.get('ort') or '?'} ({r.get('entfernung_km') or '?'} km) · {r.get('zustand') or ''}"
              + (" · **defekt/Unfall**" if r.get("defekt") else ""), ""]
        L += explain_price(r) + [""]
    L += ["## Aussortierte Räder (ohne Schätzwert, mit Grund)", "",
          "| Geprüft | Anzeige | Preis | Grund | erkannt |", "|---|---|---|---|---|"]
    for r in out:
        v = r.get("vision") or {}
        seen = " ".join(str(x) for x in (v.get("marke"), v.get("modell"), v.get("modelljahr"), v.get("motor_hersteller")) if x)
        t = r["title"].replace("|", "/").replace("[", "(").replace("]", ")")[:60]
        L.append(f"| {r.get('geprueft', '')[:16]} | [{t}]({r['url']}) | {_e(r.get('price'))} | {r.get('grund')} | {seen.replace('|', '/')} |")
    with open(os.path.join(ROOT, "BEWERTUNGEN.md"), "w", encoding="utf-8") as f:
        f.write("\n".join(L) + "\n")
    try:
        import excel_report
        excel_report.write(data, now(), os.environ.get("EXCEL_LAYOUT", EXCEL_LAYOUT))
    except Exception as ex:  # Excel darf den Suchlauf nie stoppen
        print("Excel-Bericht fehlgeschlagen:", ex)


def poll_add_topic(state):
    """Hannes can share a willhaben link to topic <TOPIC>-add in the ntfy app -> goes on watchlist."""
    since = state.get("add_since", "12h")
    url = f"{NTFY}/{TOPIC}-add/json?poll=1&since={since}"
    try:
        with urllib.request.urlopen(url, timeout=20) as r:
            lines = r.read().decode().splitlines()
    except Exception as e:
        print("ntfy poll failed:", e)
        return []
    added = []
    for ln in lines:
        try:
            m = json.loads(ln)
        except Exception:
            continue
        if m.get("event") != "message":
            continue
        state["add_since"] = m["id"]
        for ad_id in re.findall(r"(?:-|adId=|\b)(\d{8,11})(?:/|\b)", m.get("message", "") + " " + m.get("click", "")):
            added.append(ad_id)
    return added


def watchlist_ids():
    path = os.path.join(ROOT, "watchlist.txt")
    if not os.path.exists(path):
        return []
    ids = []
    for ln in open(path, encoding="utf-8"):
        ln = ln.split("#")[0].strip()
        m = re.search(r"(\d{8,11})/?$", ln) or re.search(r"(\d{8,11})", ln)
        if m:
            ids.append(m.group(1))
    return list(dict.fromkeys(ids))


def add_to_watchlist(ad_id, label=""):
    path = os.path.join(ROOT, "watchlist.txt")
    if ad_id in watchlist_ids():
        return False
    if not os.path.exists(path):
        with open(path, "w", encoding="utf-8") as f:
            f.write("# Eine Anzeige pro Zeile: Link oder ID. Alles nach # ist Kommentar.\n")
    with open(path, "a", encoding="utf-8") as f:
        f.write(f"{ad_id}  # {label} (hinzugefügt {now()})\n")
    return True


# ---------------------------------------------------------------- search
def run_search():
    state = load(STATE, {"seen": {}})
    seen = state.setdefault("seen", {})
    first_run = not seen and os.environ.get("FORCE_EVAL") != "1"

    for ad_id in ([] if BACKFILL else poll_add_topic(state)):
        if add_to_watchlist(ad_id, "per ntfy"):
            push("Watchlist ✅", f"Anzeige {ad_id} wird jetzt 3x täglich überwacht.", prio="low", tags="eyes")

    new_ads = []
    if BACKFILL:
        since = os.environ.get("BACKFILL_SINCE", "2026-11-25")
        for page in range(1, 8):
            _, ads = wh.search(rows=200, page=page, PRICE_TO=MAX_PRICE)
            new_ads += [a for a in ads if a["id"] in seen and seen[a["id"]][:10] >= since]
            if not ads:
                break
            time.sleep(2)
    for page in (() if BACKFILL else (1, 2)):
        _, ads = wh.search(rows=200, page=page)
        fresh = [a for a in ads if a["id"] not in seen]
        new_ads += fresh
        if len(fresh) < len(ads):  # reached already-known ads
            break
        time.sleep(2)
    # defect listings also by Zustand filter (catches bikes without the word in title)
    _, dz = wh.search(path=wh.EBIKE_CAT + "/a/zustand-defekt-24", rows=100)
    defect_zustand = {a["id"] for a in dz}
    new_ads += [a for a in dz if (a["id"] in seen if BACKFILL else a["id"] not in seen)
                and a["id"] not in {x["id"] for x in new_ads}]

    print(f"{now()}: {len(new_ads)} neue Inserate")
    stats = {"defekt": 0, "deal": 0, "alert": 0}
    for a in new_ads:
        if not BACKFILL:
            seen[a["id"]] = a["published"] or now()
        if first_run and not BACKFILL:
            continue  # first run only learns the current listings
        if ONLY_PRIVATE and a["dealer"]:
            continue
        if a["price"] is None or a["price"] > MAX_PRICE:
            continue
        near = a["km"] is not None and a["km"] <= wh.RADIUS_KM
        if a["km"] is None:
            near = None  # unknown -> decide after detail fetch
        txt = f"{a['title']} {a['snippet']}"
        defect_hint = a["id"] in defect_zustand or is_defect(a)
        bosch_hint = a["price"] is not None and a["price"] <= MAX_PRICE
        if near is False or not (defect_hint or bosch_hint):
            continue
        d = wh.detail(a["url"])
        time.sleep(1)
        if d.get("status") == "geloescht":
            continue
        d["km"] = d.get("km") or a["km"]
        d["location"] = d.get("location") or a["location"]
        if d["km"] is not None and d["km"] > wh.RADIUS_KM:
            continue
        full = f"{d['title']}\n{d['description']}"

        text_ok = val.is_bosch(full) or val.is_brose(full)
        other_motor = bool(OTHER_MOTOR_RE.search(full))
        tyear, thint = val.find_year(full)
        too_old = tyear is not None and tyear < MIN_YEAR and not thint
        vis = None
        if vision.enabled() and not BACKFILL and (text_ok or not other_motor) and not too_old and vision_budget(state):
            vis = vision.analyze(d)
        y = (vis or {}).get("modelljahr") or tyear or thint
        ysrc = "Foto/Spezifikation" if (vis or {}).get("modelljahr") else "Text" if tyear else "Text (Hinweis)" if thint else ""
        try:
            y = int(y) if y else None
        except (TypeError, ValueError):
            y = tyear or thint

        defect = a["id"] in defect_zustand or is_defect(d, d.get("zustand", ""))
        if defect and not BACKFILL:
            stats["defekt"] += 1
            # Hannes 29.11.: push EVERY new defect/accident bike (no model-year limit), dedupe via state["seen"]
            model_d = f"{vis.get('marke')} {vis.get('modell')}" if vis and vis.get("marke") else d["title"]
            push(f"🔧 Defekt-E-Bike: {eur(d['price'])}" + (f" · Bj {y}" if y else ""),
                 f"{model_d}\n{eur(d['price'])} · {d['km']} km entfernt · {d.get('location') or ''}\n"
                 f"{(vis or {}).get('schaeden') or ''}\n{d['url']}".replace("\n\n", "\n"),
                 url=d["url"], tags="wrench", prio="high" if y and y >= MIN_YEAR else "default")
            append_csv("defekt_unfall.csv",
                       ["erfasst", "id", "titel", "preis", "entfernung_km", "laufleistung_km", "ort", "zustand", "link"],
                       [now(), d["id"], d["title"], d["price"], d["km"], val.find_mileage(full) or "",
                        d["location"], d.get("zustand"), d["url"]])

        def rec(verdict, reason, est=None, disc=None, odo=None):
            record_check(d, verdict, reason, year=y, year_src=ysrc, vis=vis, est=est, disc=disc, odo=odo, defect=defect)
        if not (d["price"] and d["price"] <= MAX_PRICE):
            rec("aussortiert", f"Preis über {MAX_PRICE} €")
            continue
        sure = vis and vis.get("sicherheit") in ("hoch", "mittel")
        vm = (vis or {}).get("motor_hersteller") or "unbekannt"
        if sure and vm not in ("Bosch", "Brose", "Specialized", "unbekannt") and not val.is_brose(full):
            rec("aussortiert", f"Motor laut Foto/Spezifikation: {vm}")
            continue  # photos/specs show another drive
        if not (text_ok or vm in ("Bosch", "Brose", "Specialized")):
            rec("aussortiert", "kein Bosch-/Brose-/Specialized-Motor erkennbar" + (" (anderer Motor im Text)" if other_motor else ""))
            continue
        if y is None or y < MIN_YEAR:
            rec("aussortiert", f"Modelljahr {y} vor {MIN_YEAR}" if y else "Modelljahr unbekannt")
            continue
        extra = ""
        if vis:
            extra = (f"\n{vis.get('marke') or ''} {vis.get('modell') or ''} {vm} {vis.get('bosch_linie') or ''} "
                     f"{(str(vis.get('akku_wh')) + ' Wh') if vis.get('akku_wh') else ''}\n{vis.get('schaeden') or ''}")
        try:
            odo = int((vis or {}).get("laufleistung_km") or 0) or None
        except (TypeError, ValueError):
            odo = None
        odo = odo or val.find_mileage(full)
        est = val.estimate(d["title"], d["description"] + extra, d.get("zustand", ""), y,
                           new_price=(vis or {}).get("uvp_eur"), mileage=odo,
                           brand=(vis or {}).get("marke"), model=(vis or {}).get("modell"), ad_id=d["id"])
        if not est["value"]:
            rec("aussortiert", "kein Schätzwert möglich", est=est, odo=odo)
            continue
        disc = 1 - d["price"] / est["value"]
        mv = (est.get("comparable_median") or 0) * est["condition_factor"]
        hint = est.get("markt_interessant") and disc < DEAL and d["price"] <= mv * val.HINT_PRICE
        rec("Alarm ≥35%" if disc >= ALERT else "Deal ≥25%" if disc >= DEAL else "Markt-Hinweis" if hint else "bewertet",
            f"{round(disc * 100)} % unter Schätzwert" if disc >= 0 else f"{round(-disc * 100)} % über Schätzwert",
            est=est, disc=disc, odo=odo)
        if BACKFILL:
            continue
        est["discount"] = disc
        model_txt = f"{vis.get('marke')} {vis.get('modell')}" if vis else ""
        print(f"  {vm if vm != 'unbekannt' else 'Bosch/Brose'} {y}: {d['title'][:50]} {eur(d['price'])} vs {eur(est['value'])} -> {disc:.0%} {model_txt}")
        note = ""
        if vis:
            note = (f"Foto-/Spezifikationsprüfung: {model_txt} ({vis.get('modelljahr') or '?'}), "
                    f"Motor {vis.get('motor_hersteller')} {vis.get('bosch_linie') or ''}, UVP {eur(vis.get('uvp_eur'))}, "
                    f"Sicherheit {vis.get('sicherheit')}, Quelle {vis.get('quelle')}. {vis.get('notiz') or ''} "
                    f"Schäden: {vis.get('schaeden') or '-'}")
        if disc >= DEAL:
            stats["deal"] += 1
            append_csv("deals.csv", DEAL_HEADER, deal_row(d, est, disc, y, odo, model_txt))
            bike_report(d, est, note=("Deal ≥25%. " + note).strip())
            add_to_watchlist(d["id"], f"Deal {round(disc * 100)}%: {d['title'][:40]}")
        if hint:
            push("💡 Könnte interessant sein",
                 f"{model_txt or d['title']}\n{eur(d['price'])} · Formel {eur(est['value'])}, aber {est['comparables']} "
                 f"vergleichbare Privatangebote im Median {eur(est['comparable_median'])}\n"
                 f"Bj {y} · {d['km']} km entfernt – bitte selbst ansehen", url=d["url"], prio="default", tags="bulb")
        if disc >= ALERT:
            stats["alert"] += 1
            push(f"🔥 {round(disc * 100)}% unter Wert!",
                 f"{model_txt or d['title']}\n{eur(d['price'])} statt ~{eur(est['value'])} · {d['km']} km entfernt · "
                 f"Bj {y} · Laufleistung {f'{odo:,} km'.replace(',', '.') if odo else '?'}",
                 url=d["url"])

    # keep state small: forget ids older than ~60 days
    if len(seen) > 30000:
        for k in sorted(seen, key=lambda k: seen[k])[:-20000]:
            seen.pop(k)
    write_bewertungen()
    if BACKFILL:
        print("Nachtrag fertig:", len(load(CHECKED, {})), "geprüfte Räder")
        return
    state["last_search"] = now()
    save(STATE, state)
    print("Ergebnis:", stats, "(Lernlauf)" if first_run else "")


# ---------------------------------------------------------------- watchlist check
def run_watch():
    wstate = load(os.path.join(ROOT, ".watch_state.json"), {})
    ids = watchlist_ids()
    # least recently checked first, so a run cut short by rate limits resumes next time
    ids.sort(key=lambda i: (wstate.get(i) or {}).get("checked", ""))
    deadline = time.time() + 60 * int(os.environ.get("WATCH_MAX_MIN", "20"))
    fails = 0
    print(f"{now()}: prüfe {len(ids)} Watchlist-Anzeigen")
    try:
        _watch_loop(ids, wstate, deadline, fails)
    finally:
        save(os.path.join(ROOT, ".watch_state.json"), wstate)
        write_overview(wstate)


def _watch_loop(ids, wstate, deadline, fails):
    done = 0
    for ad_id in ids:
        if time.time() > deadline or fails >= 3:
            print(f"  Abbruch nach {done} Anzeigen (Zeit/Ratenlimit), Rest beim nächsten Lauf")
            break
        try:
            d = wh.detail(ad_id)
            fails = 0
        except Exception as e:  # rate limit / network: skip this ad, next run retries
            print(f"  {ad_id} übersprungen: {e}")
            fails += 1
            time.sleep(20)
            continue
        done += 1
        time.sleep(2.5)
        cur = {"price": d.get("price"), "status": d.get("status"),
               "desc_hash": hashlib.sha1((d.get("description") or "").encode()).hexdigest()[:10],
               "title": d.get("title") or (wstate.get(ad_id) or {}).get("title", ""),
               "mileage": val.find_mileage(d.get("description") or "") or (wstate.get(ad_id) or {}).get("mileage"),
               "online_seit": d.get("online_seit") or (wstate.get(ad_id) or {}).get("online_seit", ""),
               "ablauf": d.get("ablauf") or (wstate.get(ad_id) or {}).get("ablauf", ""),
               "kategorie": d.get("kategorie") or (wstate.get(ad_id) or {}).get("kategorie", ""),
               "url": d.get("url") or (wstate.get(ad_id) or {}).get("url", ""),
               "expiry_pushed": (wstate.get(ad_id) or {}).get("expiry_pushed", ""),
               "checked": now(),
               "image": ((d.get("images") or [None])[0]) or (wstate.get(ad_id) or {}).get("image", ""),
               "since": (wstate.get(ad_id) or {}).get("since") or now()}
        ensure_thumb(ad_id, cur["image"])
        old = wstate.get(ad_id)
        changes = []
        if old is None:
            changes.append(("neu überwacht", "", f"{eur(cur['price'])}, {cur['status']}"))
        else:
            if cur["status"] == "geloescht":
                cur["price"], cur["desc_hash"] = old.get("price"), old.get("desc_hash")
            if cur["price"] != old.get("price"):
                changes.append(("Preis", eur(old.get("price")), eur(cur["price"])))
            if cur["status"] != old.get("status"):
                changes.append(("Status", old.get("status"), cur["status"]))
            if cur["desc_hash"] != old.get("desc_hash"):
                changes.append(("Beschreibung", "geändert", "geändert"))
        for what, a, b in changes:
            append_csv("watchlist_log.csv", ["zeit", "id", "titel", "änderung", "alt", "neu", "link"],
                       [now(), ad_id, cur["title"], what, a, b, d.get("url", "")])
            print(f"  {ad_id} {what}: {a} -> {b}")
        if changes and d.get("status") != "geloescht":
            note = "; ".join(f"{w}: {a} → {b}" for w, a, b in changes)
            bike_report({**d, "id": ad_id}, note=f"Letzte Änderung {now()}: {note}")
        # push once when the ad runs out tomorrow (Vienna date)
        end = parse_dt(cur["ablauf"])
        tomorrow = (datetime.now(VIE) + timedelta(days=1)).date()
        if end and cur["status"] not in ("geloescht", "verkauft") and end.astimezone(VIE).date() == tomorrow \
                and cur["expiry_pushed"] != cur["ablauf"]:
            push("⏳ Anzeige läuft morgen ab", f"{cur['title'][:60]}\n{eur(cur['price'])} · endet {end.astimezone(VIE):%d.%m. %H:%M}\n{cur['url']}",
                 url=cur["url"], prio="default", tags="hourglass")
            cur["expiry_pushed"] = cur["ablauf"]
        wstate[ad_id] = cur


def parse_dt(v):
    try:
        return datetime.strptime(v, "%Y-%m-%dT%H:%M:%S%z")
    except (TypeError, ValueError):
        return None


def fmt_date(v):
    dt = parse_dt(v)
    if not dt or dt.year > datetime.now().year + 2:
        return "–"
    return dt.astimezone(VIE).strftime("%d.%m.%Y")


def write_overview(wstate):
    lines = ["# Watchlist – aktueller Stand", "", f"Stand: {now()}", "",
             "| ID | Titel | Preis | Laufleistung | Status | Online seit | Läuft ab | Kategorie |",
             "|---|---|---|---|---|---|---|---|"]
    ids = watchlist_ids()
    for k, v in wstate.items():
        if k in ids:
            lines.append(f"| [{k}](fahrraeder/{k}.md) | {v.get('title', '')[:50]} | {eur(v.get('price'))} | "
                         f"{str(v.get('mileage')) + ' km' if v.get('mileage') else '?'} | {v.get('status')} | "
                         f"{fmt_date(v.get('online_seit'))} | {fmt_date(v.get('ablauf'))} | {v.get('kategorie') or ''} |")
    with open(os.path.join(ROOT, "WATCHLIST.md"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    write_watchlist_html(wstate, ids)
    write_watchlist_xlsx(wstate, ids)
    write_watchlist_json(wstate, ids)


STATUS_STYLE = {"verfuegbar": ("verfügbar", "#1f6f54", "#e3f2ec"), "reserviert": ("reserviert", "#8a6100", "#fdf5dd"),
                "verkauft": ("verkauft", "#9b2c2c", "#fde8e8"), "geloescht": ("offline / abgelaufen", "#5f6a63", "#eceeed")}


THUMBS = os.path.join(ROOT, "thumbs")


def ensure_thumb(ad_id, img_url):
    """Small JPEG of the ad photo (160x120), stored in data/thumbs/ so the Drive doc can embed it
    (Google Docs cannot load willhaben image links itself)."""
    path = os.path.join(THUMBS, f"{ad_id}.jpg")
    if not img_url or os.path.exists(path):
        return
    try:
        from io import BytesIO
        from PIL import Image, ImageOps
        req = urllib.request.Request(img_url, headers={"User-Agent": wh.UA, "Referer": "https://www.willhaben.at/"})
        with urllib.request.urlopen(req, timeout=30) as r:
            im = Image.open(BytesIO(r.read())).convert("RGB")
        os.makedirs(THUMBS, exist_ok=True)
        ImageOps.fit(im, (320, 240)).save(path, "JPEG", quality=70, optimize=True)
    except Exception as e:
        print("thumb", ad_id, e)


def _thumb_src(ad_id):
    path = os.path.join(THUMBS, f"{ad_id}.jpg")
    if not os.path.exists(path):
        return None
    import base64
    return "data:image/jpeg;base64," + base64.b64encode(open(path, "rb").read()).decode()


def run_thumbs():
    """Fill missing thumbnails for all watched ads, then rebuild the watchlist page."""
    st = load(os.path.join(ROOT, ".watch_state.json"), {})
    for k, v in st.items():
        if v.get("image") and not os.path.exists(os.path.join(THUMBS, f"{k}.jpg")):
            ensure_thumb(k, v["image"])
            time.sleep(0.5)
    print("thumbs:", len(os.listdir(THUMBS)) if os.path.isdir(THUMBS) else 0)
    write_watchlist_html(st)
    write_watchlist_xlsx(st)
    write_watchlist_json(st)



def _watch_log():
    path = os.path.join(ROOT, "watchlist_log.csv")
    out = {}
    if os.path.exists(path):
        for r in csv.DictReader(open(path, encoding="utf-8"), delimiter=";"):
            out.setdefault(r["id"], []).append(r)
    return out


def write_watchlist_html(wstate, ids=None):
    """Document-style watchlist (one card per ad: photo, facts, change history) -> data/WATCHLIST.html.
    Uploaded to Google Drive as a Google Doc by the evening task."""
    from html import escape as h
    ids = ids or watchlist_ids()
    log = _watch_log()
    rank = {"verfuegbar": 0, "reserviert": 1, "verkauft": 2, "geloescht": 3}
    items = [(k, wstate[k]) for k in ids if k in wstate]
    cutoff = (datetime.now(VIE) - timedelta(hours=24)).strftime("%Y-%m-%d %H:%M")
    fresh = {k for k, rows in log.items() if any(r.get("änderung") == "Status" and r.get("zeit", "") >= cutoff for r in rows)}
    # freshly changed status first (24 h), then available ... offline at the bottom
    items.sort(key=lambda kv: (0 if kv[0] in fresh else 1, rank.get(kv[1].get("status"), 4), kv[1].get("ablauf") or "9999"))
    n = {s: sum(1 for _, v in items if v.get("status") == s) for s in rank}
    soon = [v for _, v in items if v.get("status") == "verfuegbar" and parse_dt(v.get("ablauf"))
            and (parse_dt(v.get("ablauf")).astimezone(VIE).date() - datetime.now(VIE).date()).days in (0, 1, 2)]
    out = [f"<html><head><meta charset='utf-8'><title>Watchlist</title></head>"
           f"<body style='font-family:Arial,sans-serif;color:#1d2420'>",
           "<h1 style='color:#1f6f54'>🚲 Meine willhaben-Watchlist</h1>",
           f"<p style='color:#5f6a63'>Stand {now()} · {len(items)} Anzeigen · {n['verfuegbar']} verfügbar · "
           f"{n['reserviert']} reserviert · {n['verkauft']} verkauft · {n['geloescht']} offline</p>"]
    if soon:
        out.append("<p style='background:#fff1e8;padding:8px'><b>⏳ Läuft bald ab:</b> " +
                   ", ".join(f"{h(v.get('title', '')[:40])} ({fmt_date(v.get('ablauf'))})" for v in soon) + "</p>")
    for k, v in items:
        lab, fg, bg = STATUS_STYLE.get(v.get("status"), (v.get("status") or "?", "#333", "#eee"))
        url = v.get("url") or f"https://www.willhaben.at/iad/object?adId={k}"
        src = _thumb_src(k)
        img = (f"<a href='{h(url)}'><img src='{src}' width='160' height='120'></a>") if src else "<i>kein Foto</i>"
        changes = [r for r in log.get(k, []) if r.get("änderung") != "neu überwacht"]
        hist = "".join(f"<tr><td></td><td style='color:#c2410c;font-size:13px'>↳ {h(r['zeit'])}: "
                       f"<b>{h(r['änderung'])}</b> {h(r['alt'])} → {h(r['neu'])}</td></tr>" for r in changes)
        out.append(
            "<table style='width:100%;border-collapse:collapse;margin:14px 0;border-bottom:1px solid #dde1dc"
            + (";background:#fff4c2" if k in fresh else "") + "'>"
            + (f"<tr><td colspan='2' style='background:#f5c518;color:#1d2420;font-weight:bold;padding:4px 8px'>"
               f"🆕 Status geändert: {h(STATUS_STYLE.get(v.get('status'), (v.get('status') or '?',))[0])}</td></tr>" if k in fresh else "")
            + f"<tr><td style='width:170px;vertical-align:top;padding:6px'>{img}</td>"
            "<td style='vertical-align:top;padding:6px'>"
            f"<a href='{h(url)}' style='font-size:16px;font-weight:bold;color:#1d2420'>{h(v.get('title') or '(nicht mehr abrufbar)')}</a><br>"
            f"<span style='font-size:18px;font-weight:bold'>{eur(v.get('price'))}</span> &nbsp; "
            f"<span style='background:{bg};color:{fg};padding:2px 8px;font-size:12px'>{lab}</span><br>"
            f"<span style='color:#5f6a63;font-size:13px'>{h(v.get('kategorie') or '')}</span><br>"
            f"<span style='font-size:13px'>Online seit <b>{fmt_date(v.get('online_seit'))}</b> · "
            f"läuft ab <b>{fmt_date(v.get('ablauf'))}</b> · überwacht seit <b>{h((v.get('since') or '')[:10]) or '–'}</b>"
            + (f" · {v['mileage']:,} km".replace(",", ".") if v.get("mileage") else "") + "</span>"
            "</td></tr>" + hist + "</table>")
    out.append("</body></html>")
    with open(os.path.join(ROOT, "WATCHLIST.html"), "w", encoding="utf-8") as f:
        f.write("\n".join(out).encode("ascii", "xmlcharrefreplace").decode())  # entities: Google Docs import breaks raw emoji


RAW_THUMB = "https://raw.githubusercontent.com/kahu83/willhab/main/data/thumbs/{}.jpg"


def write_watchlist_xlsx(wstate, ids=None):
    """Sortable watchlist table in document style -> data/WATCHLIST.xlsx (becomes a Google Sheet in Drive).
    Photos via IMAGE() from the public repo, status changes as lines in the last column (rows stay sortable)."""
    try:
        from openpyxl import Workbook
        from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    except ImportError:
        print("openpyxl fehlt - keine WATCHLIST.xlsx"); return
    ids = ids or watchlist_ids()
    log = _watch_log()
    rank = {"verfuegbar": 0, "reserviert": 1, "verkauft": 2, "geloescht": 3}
    cutoff = (datetime.now(VIE) - timedelta(hours=24)).strftime("%Y-%m-%d %H:%M")
    fresh = {k for k, rows in log.items() if any(r.get("änderung") == "Status" and r.get("zeit", "") >= cutoff for r in rows)}
    items = [(k, wstate[k]) for k in ids if k in wstate]
    items.sort(key=lambda kv: (0 if kv[0] in fresh else 1, rank.get(kv[1].get("status"), 4), kv[1].get("ablauf") or "9999"))

    def day(v):
        d = parse_dt(v)
        if not d and v:
            try:
                d = datetime.strptime(v[:16], "%Y-%m-%d %H:%M").replace(tzinfo=VIE)
            except ValueError:
                d = None
        if d and d.year > datetime.now().year + 2:  # dealer ads: no real end date
            d = None
        return d.astimezone(VIE).replace(tzinfo=None, hour=0, minute=0, second=0, microsecond=0) if d else None

    wb = Workbook(); ws = wb.active; ws.title = "Watchlist"
    ws.sheet_view.showGridLines = False
    green, grey, line = "1F6F54", "5F6A63", Side(style="thin", color="DDE1DC")
    ws["B1"] = "Meine willhaben-Watchlist"; ws["B1"].font = Font(name="Arial", size=20, bold=True, color=green)
    n = {s: sum(1 for _, v in items if v.get("status") == s) for s in rank}
    ws["B2"] = (f"Stand {now()} · {len(items)} Anzeigen · {n['verfuegbar']} verfügbar · {n['reserviert']} reserviert · "
                f"{n['verkauft']} verkauft · {n['geloescht']} offline · gelb = Status in den letzten 24 h geändert · "
                "Sortieren: Pfeil im Spaltenkopf")
    ws["B2"].font = Font(name="Arial", size=10, color=grey)
    head = ["Foto", "Artikel", "Preis", "Status", "Kategorie", "Restlaufzeit (Tage)", "Läuft ab", "Online seit",
            "Beobachtet seit", "km", "Änderungen"]
    widths = [22, 46, 11, 19, 30, 12, 12, 12, 13, 9, 46]
    H = 4
    for c, (t, w) in enumerate(zip(head, widths), 1):
        cell = ws.cell(H, c, t)
        cell.font = Font(name="Arial", size=10, bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor=green)
        cell.alignment = Alignment(vertical="center", horizontal="center", wrap_text=True)
        ws.column_dimensions[chr(64 + c)].width = w
    ws.row_dimensions[H].height = 30
    for i, (k, v) in enumerate(items):
        r = H + 1 + i
        st = v.get("status")
        url = v.get("url") or f"https://www.willhaben.at/iad/object?adId={k}"
        title = (v.get("title") or "(nicht mehr abrufbar)").replace('"', "'")
        changes = [r_ for r_ in log.get(k, []) if r_.get("änderung") != "neu überwacht"]
        vals = [f'=_xlfn.IMAGE("{RAW_THUMB.format(k)}")' if os.path.exists(os.path.join(THUMBS, f"{k}.jpg")) else "",
                f'=HYPERLINK("{url}","{title[:120]}")', v.get("price"), STATUS_STYLE.get(st, (st or "?",))[0],
                v.get("kategorie") or "", f'=IF(G{r}="","",MAX(0,G{r}-TODAY()))', day(v.get("ablauf")),
                day(v.get("online_seit")), day(v.get("since")), v.get("mileage") or None,
                "\n".join(f"↳ {c['zeit'][5:16]}: {c['änderung']} {c['alt']} → {c['neu']}" for c in changes)]
        fill = PatternFill("solid", fgColor="FFF4C2") if k in fresh else None
        for c, val_ in enumerate(vals, 1):
            cell = ws.cell(r, c, val_)
            cell.font = Font(name="Arial", size=10, color=grey if st in ("verkauft", "geloescht") else "1D2420",
                             bold=c == 2, underline="single" if c == 2 else None)
            cell.alignment = Alignment(vertical="center", wrap_text=c in (2, 5, 11), horizontal="center" if c in (4, 6, 7, 8, 9, 10) else None)
            cell.border = Border(bottom=line)
            if fill:
                cell.fill = fill
        ws.cell(r, 3).number_format = '#,##0 "€"'
        for c in (7, 8, 9):
            ws.cell(r, c).number_format = "DD.MM.YYYY"
        ws.cell(r, 10).number_format = "#,##0"
        sty = STATUS_STYLE.get(st)
        if sty:
            ws.cell(r, 4).font = Font(name="Arial", size=10, bold=True, color=sty[1][1:])
            if not fill:
                ws.cell(r, 4).fill = PatternFill("solid", fgColor=sty[2][1:])
        ws.row_dimensions[r].height = 80
    ws.auto_filter.ref = f"A{H}:K{H + len(items)}"
    ws.freeze_panes = f"C{H + 1}"
    wb.save(os.path.join(ROOT, "WATCHLIST.xlsx"))



def write_watchlist_json(wstate, ids=None):
    """Data for the sortable watchlist page (Artifact): data/watchlist_view.json."""
    ids = ids or watchlist_ids()
    log = _watch_log()
    cutoff = (datetime.now(VIE) - timedelta(hours=24)).strftime("%Y-%m-%d %H:%M")

    def iso(v):
        d = parse_dt(v)
        if not d and v:
            try:
                d = datetime.strptime(v[:16], "%Y-%m-%d %H:%M").replace(tzinfo=VIE)
            except ValueError:
                d = None
        return d.astimezone(VIE).strftime("%Y-%m-%d") if d and d.year <= datetime.now().year + 2 else None
    rows = []
    for k in ids:
        v = wstate.get(k)
        if not v:
            continue
        ch = [c for c in log.get(k, []) if c.get("änderung") != "neu überwacht"]
        rows.append({"id": k, "title": v.get("title") or "(nicht mehr abrufbar)",
                     "url": v.get("url") or f"https://www.willhaben.at/iad/object?adId={k}",
                     "price": v.get("price"), "status": v.get("status"), "kategorie": v.get("kategorie") or "",
                     "ablauf": iso(v.get("ablauf")), "online": iso(v.get("online_seit")), "since": iso(v.get("since")),
                     "km": v.get("mileage"), "thumb": os.path.exists(os.path.join(THUMBS, f"{k}.jpg")),
                     "fresh": any(c.get("änderung") == "Status" and c.get("zeit", "") >= cutoff for c in ch),
                     "changes": [{"zeit": c["zeit"], "art": c["änderung"], "alt": c["alt"], "neu": c["neu"]} for c in ch]})
    with open(os.path.join(ROOT, "watchlist_view.json"), "w", encoding="utf-8") as f:
        json.dump({"stand": now(), "items": rows}, f, ensure_ascii=False, separators=(",", ":"))



def run_visiontest():
    """Live check of the photo recognition on a few ads (ids in VISION_TEST_IDS)."""
    ids = os.environ.get("VISION_TEST_IDS", "1912186949,926233291,940653622,892824741,905904608").split(",")
    print("Schlüssel vorhanden:", vision.enabled())
    for ad_id in ids:
        d = wh.detail(ad_id.strip())
        if d.get("status") == "geloescht":
            print(ad_id, "gelöscht"); continue
        v = vision.analyze(d)
        y = (v or {}).get("modelljahr")
        est = val.estimate(d["title"], d["description"], d.get("zustand", ""), y or val.find_year(d["title"] + "\n" + d["description"])[0],
                           new_price=(v or {}).get("uvp_eur")) if v else None
        print(f"RESULT|{ad_id}|{d['price']}|{json.dumps(v, ensure_ascii=False)}|{est and est['value']}")


MODELLTEST_BIS = os.environ.get("MODELLTEST_BIS", "2026-12-25")  # Hannes 18.12.: eine Woche täglich
MODELLTEST_N = int(os.environ.get("MODELLTEST_N", "5"))
MODELLTEST_CSV = "modellvergleich.csv"
MODELLTEST_MD = os.path.join(ROOT, "MODELLVERGLEICH.md")
SONNET = "claude-sonnet-5-5"


def _short(v):
    if not v:
        return "–"
    motor = " ".join(x for x in (v.get("motor_hersteller"), v.get("bosch_linie")) if x)
    return (f"{v.get('marke') or '?'} {v.get('modell') or '?'}, Bj. {v.get('modelljahr') or '?'}, {motor or '?'}, "
            f"UVP {eur(v.get('uvp_eur'))}, {v.get('laufleistung_km') or '?'} km")


def run_modelltest():
    """Täglicher Vergleich (bis MODELLTEST_BIS): Fotoprüfungen der letzten 24 h von Haiku nochmal mit Sonnet,
    Opus beurteilt beide. Schreibt data/modellvergleich.csv + data/MODELLVERGLEICH.md, kurzer Push."""
    today = datetime.now(VIE).strftime("%Y-%m-%d")
    if today > MODELLTEST_BIS:
        print("Modellvergleich beendet am", MODELLTEST_BIS)
        return
    if not vision.enabled():
        print("kein API-Schlüssel")
        return
    data = load(CHECKED, {})
    done = {r.split(";")[1] for r in open(os.path.join(ROOT, MODELLTEST_CSV), encoding="utf-8").read().splitlines()[1:]} \
        if os.path.exists(os.path.join(ROOT, MODELLTEST_CSV)) else set()
    since = (datetime.now(VIE) - timedelta(hours=24)).strftime("%Y-%m-%d %H:%M")
    cands = [r for r in data.values() if r.get("vision") and (r.get("geprueft") or "") >= since and r["id"] not in done]
    cands.sort(key=lambda r: (r.get("verdict") == "aussortiert", r.get("geprueft", "")))  # bewertete zuerst
    cands = cands[:MODELLTEST_N]
    print(f"Modellvergleich {today}: {len(cands)} Räder")
    stats = {"A": 0, "B": 0, "gleich": 0}
    lines = []
    for r in cands:
        d = wh.detail(r["id"])
        time.sleep(1)
        if d.get("status") == "geloescht":
            continue
        a = r["vision"]  # Haiku, aus der Suche
        b = vision.analyze(d, model=SONNET)
        if not b:
            continue
        j = vision.judge(d, a, b) or {}
        full = f"{d['title']}\n{d['description']}"
        def val_of(v):
            try:
                return val.rule_value(full, v.get("modelljahr"), d.get("zustand", ""), new_price=v.get("uvp_eur"),
                                      mileage=v.get("laufleistung_km")).get("value")
            except Exception as e:  # noqa: BLE001
                print("rule_value:", e)
                return None
        wa, wb = val_of(a), val_of(b)
        sieger = j.get("sieger", "?")
        stats[sieger] = stats.get(sieger, 0) + 1
        f = j.get("felder") or {}
        append_csv(MODELLTEST_CSV, ["datum", "id", "titel", "preis", "haiku", "sonnet", "wert_haiku", "wert_sonnet",
                                    "sieger", "modell", "modelljahr", "motor", "uvp", "laufleistung", "preisrelevant",
                                    "opus_kommentar", "tokens_sonnet", "tokens_opus"],
                   [today, r["id"], d["title"], d["price"], _short(a), _short(b), wa, wb,
                    {"A": "Haiku", "B": "Sonnet"}.get(sieger, sieger), f.get("modell"), f.get("modelljahr"), f.get("motor"),
                    f.get("uvp"), f.get("laufleistung"), j.get("preisrelevant"), j.get("kommentar"),
                    b.get("_tokens"), j.get("_tokens")])
        name = lambda x: {"A": "Haiku", "B": "Sonnet", None: "?"}.get(x, x)
        lines += [f"### [{d['title']}]({d['url']}) – {eur(d['price'])}",
                  f"- **Haiku:** {_short(a)} → Formelwert {eur(wa)}",
                  f"- **Sonnet:** {_short(b)} → Formelwert {eur(wb)}",
                  f"- **Opus:** Sieger **{name(sieger)}** · Modell {name(f.get('modell'))}, Jahr {name(f.get('modelljahr'))}, "
                  f"Motor {name(f.get('motor'))}, UVP {name(f.get('uvp'))} · preisrelevant: {j.get('preisrelevant', '?')}",
                  f"- {j.get('kommentar', '')}", ""]
    if not lines:
        return
    old = open(MODELLTEST_MD, encoding="utf-8").read() if os.path.exists(MODELLTEST_MD) else \
        "# Modellvergleich Haiku vs. Sonnet (Opus urteilt)\n\nTäglich bis zu 5 Fotoprüfungen, bis " + MODELLTEST_BIS + ".\n\n"
    head, _, rest = old.partition("\n## ")
    block = f"## {today}: Haiku {stats['A']} · Sonnet {stats['B']} · gleich {stats.get('gleich', 0)}\n\n" + "\n".join(lines)
    with open(MODELLTEST_MD, "w", encoding="utf-8") as fh:
        fh.write(head.rstrip() + "\n\n" + block + ("\n## " + rest if rest else ""))
    push("Modellvergleich 🤖", f"Heute {sum(stats.values())} Räder: Haiku {stats['A']}, Sonnet {stats['B']}, gleich {stats.get('gleich', 0)}",
         url="https://github.com/kahu83/willhab/blob/main/data/MODELLVERGLEICH.md", prio="low", tags="robot")


def run_batch():
    """One-off: photo recognition on up to BATCH_N current listings (ignores the daily cap)."""
    from concurrent.futures import ThreadPoolExecutor
    n = int(os.environ.get("BATCH_N", "100"))
    cands = []
    for page in range(1, 8):
        _, ads = wh.search(rows=200, page=page, PRICE_TO=MAX_PRICE)
        for a in ads:
            if a["dealer"] or not a["price"] or a["price"] > MAX_PRICE or a["km"] is None or a["km"] > wh.RADIUS_KM:
                continue
            cands.append(a)
        if not ads:
            break
        time.sleep(1)
    print(f"{len(cands)} Kandidaten (privat, <= {MAX_PRICE} €, <= {wh.RADIUS_KM} km)")
    details = []
    for a in cands:
        if len(details) >= n:
            break
        d = wh.detail(a["url"])
        time.sleep(0.7)
        if d.get("status") == "geloescht":
            continue
        full = f"{d['title']}\n{d['description']}"
        if OTHER_MOTOR_RE.search(full) and not val.is_bosch(full):
            continue  # clearly another motor brand -> skip, saves money
        d["km"] = a["km"]
        details.append(d)
    print(f"{len(details)} Bikes zur Fotoprüfung")
    with ThreadPoolExecutor(max_workers=5) as ex:
        results = list(ex.map(vision.analyze, details))
    rows = []
    for d, v in zip(details, results):
        full = f"{d['title']}\n{d['description']}"
        v = v or {}
        bosch = v.get("motor_hersteller") == "Bosch" or (val.is_bosch(full) and v.get("motor_hersteller") in (None, "unbekannt"))
        y = v.get("modelljahr") or val.find_year(full)[0] or val.find_year(full)[1]
        try:
            y = int(y) if y else None
        except (TypeError, ValueError):
            y = None
        value = disc = None
        if bosch and y and y >= MIN_YEAR:
            extra = f"\n{v.get('marke') or ''} {v.get('modell') or ''} Bosch {v.get('bosch_linie') or ''}"
            est = val.estimate(d["title"], d["description"] + extra, d.get("zustand", ""), y, new_price=v.get("uvp_eur"),
                               mileage=v.get("laufleistung_km") or val.find_mileage(full))
            value = est["value"]
            disc = round((1 - d["price"] / value) * 100) if value else None
        rows.append([d["id"], d["price"], d["km"], v.get("marke"), v.get("modell"), y, v.get("motor_hersteller"),
                     v.get("bosch_linie"), v.get("uvp_eur"), value, disc, v.get("sicherheit"), v.get("schaeden"),
                     d["title"][:60], d["url"]])
    path = os.path.join(ROOT, "fototest_100.csv")
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(["id", "preis", "km", "marke", "modell", "jahr", "motor", "bosch_linie", "uvp", "schaetzwert",
                    "rabatt_%", "sicherheit", "schaeden", "titel", "link"])
        w.writerows(rows)
    ok = sum(1 for r in rows if r[3])
    bosch20 = [r for r in rows if r[9]]
    print(f"BATCH erkannt {ok}/{len(rows)}, Bosch ab 2020: {len(bosch20)}")
    for r in sorted(bosch20, key=lambda r: -(r[10] or -999)):
        print("BATCH|" + "|".join(str(x) for x in r))


def run_odo():
    """Re-read odometer (Tacho) photos for the ids in data/odo_ids.txt -> data/laufleistung_fotos.csv."""
    from concurrent.futures import ThreadPoolExecutor
    ids = [l.strip() for l in open(os.path.join(ROOT, "odo_ids.txt")) if l.strip()]
    details = []
    for i in ids:
        d = wh.detail(i)
        time.sleep(0.7)
        if d.get("status") != "geloescht":
            details.append(d)
    with ThreadPoolExecutor(max_workers=5) as ex:
        res = list(ex.map(vision.read_odometer, details))
    path = os.path.join(ROOT, "laufleistung_fotos.csv")
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(["id", "laufleistung_km", "quelle", "foto_nr", "titel", "link"])
        for d, v in zip(details, res):
            v = v or {}
            w.writerow([d["id"], v.get("laufleistung_km") or "", v.get("quelle") or "", v.get("foto_nr") or "",
                        d["title"][:60], d["url"]])
    found = sum(1 for v in res if v and v.get("laufleistung_km"))
    print(f"ODO {found}/{len(details)} mit Laufleistung ({len(ids) - len(details)} gelöscht)")


# ---------------------------------------------------------------- merkliste
MERKLISTE_URL = wh.BASE + "/iad/myprofile/myfindings"


BIKE_KAT_RE = re.compile(r"^\s*Fahrrad|\bE-Bike|\bFahrr(ä|ae)der\b", re.I)


def is_bike_kategorie(kat):
    """Hannes 18.12.: von der Merkliste nur Fahrräder und Fahrradzubehör (inkl. Teile, Bekleidung, Akkus)."""
    return bool(BIKE_KAT_RE.search(kat or ""))


def _kategorie(ad_id, wstate):
    """Kategorie aus dem Watch-Status, sonst von der Detailseite. None = nicht ermittelbar."""
    kat = (wstate.get(ad_id) or {}).get("kategorie")
    if kat:
        return kat
    try:
        d = wh.detail(ad_id)
        time.sleep(2.5)
    except Exception as e:
        print(f"  {ad_id}: Kategorie nicht lesbar ({e})")
        return None
    return d.get("kategorie") or None


def prune_merkliste(wstate):
    """Entfernt Merkliste-Einträge, die keine Fahrräder/Fahrradzubehör sind, aus watchlist.txt.
    Nur Zeilen mit 'Merkliste' im Kommentar; unbekannte Kategorie (z. B. gelöschte Anzeige) bleibt."""
    path = os.path.join(ROOT, "watchlist.txt")
    if not os.path.exists(path):
        return []
    lines = open(path, encoding="utf-8").read().splitlines()
    keep, removed = [], []
    for ln in lines:
        m = re.match(r"\s*(\d{8,11})\b", ln)
        if m and "Merkliste" in ln:
            kat = _kategorie(m.group(1), wstate)
            if kat and not is_bike_kategorie(kat):
                removed.append((m.group(1), kat))
                continue
        keep.append(ln)
    if removed:
        with open(path, "w", encoding="utf-8") as f:
            f.write("\n".join(keep) + "\n")
        print(f"Merkliste: {len(removed)} Nicht-Fahrrad-Einträge von der Watchlist genommen")
        for ad_id, kat in removed:
            print(f"  - {ad_id} ({kat})")
    return removed


def run_merkliste():
    """1x täglich: Hannes' willhaben-Merkliste (Login-Cookie im Secret WH_COOKIE) lesen,
    neue Anzeigen auf die Watchlist setzen und per Push melden. Liest nur, kauft/kontaktiert nie."""
    cookie = os.environ.get("WH_COOKIE", "").strip()
    if cookie.lower().startswith("cookie:"):
        cookie = cookie[7:].strip()
    if not cookie:
        print("WH_COOKIE fehlt: Merkliste wird nicht gelesen")
        return
    state = load(STATE, {})
    req = urllib.request.Request(MERKLISTE_URL, headers={
        "User-Agent": wh.UA, "Accept-Language": "de-AT,de", "Cookie": cookie})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            final, html = r.geturl(), r.read().decode("utf-8", "replace")
    except Exception as e:
        print("Merkliste nicht erreichbar:", e)
        return
    items = None
    nd = wh._next_data(html) if "/login" not in final else None
    if nd:
        pp = nd.get("props", {}).get("pageProps", {})
        for _ in range(4):  # Verschachtelung pageProps.pageProps.pageProps
            if "currentSavedAds" in pp:
                break
            pp = pp.get("pageProps") or {}
        fl = (pp.get("currentSavedAds") or {}).get("advertFolderItemList") or {}
        if "advertFolderItems" in fl:
            items = fl.get("advertFolderItems") or []
    if items is None:
        today = datetime.now(VIE).strftime("%F")
        print("Merkliste: nicht eingeloggt (Cookie abgelaufen?)")
        if state.get("merkliste_login_warn") != today:
            push("Merkliste: Login abgelaufen", "Bitte neuen willhaben-Cookie als GitHub-Secret WH_COOKIE eintragen.",
                 url="https://github.com/kahu83/willhab/settings/secrets/actions", prio="default", tags="key")
            state["merkliste_login_warn"] = today
            save(STATE, state)
        return
    wstate = load(os.path.join(ROOT, ".watch_state.json"), {})
    ignored = state.setdefault("merkliste_ignoriert", [])
    prune_merkliste(wstate)
    known = set(watchlist_ids())
    new = []
    for it in items:
        ad_id = str(it.get("id") or "")
        if not re.fullmatch(r"\d{6,12}", ad_id) or ad_id in known:
            continue
        if ad_id in ignored:
            continue
        a = wh._attrs(it)
        title = scrub(str(it.get("description") or ""))[:80]
        price = a.get("PRICE") or a.get("PRICE/AMOUNT") or ""
        kat = _kategorie(ad_id, wstate)
        if kat is None:
            continue  # Detailseite gerade nicht erreichbar: morgen nochmal
        if not is_bike_kategorie(kat):
            ignored.append(ad_id)
            print(f"  {ad_id} ignoriert (kein Fahrrad): {kat}")
            continue
        add_to_watchlist(ad_id, f"Merkliste: {title}")
        known.add(ad_id)
        new.append((ad_id, title, price))
        append_csv("merkliste_neu.csv", ["zeit", "id", "titel", "preis", "link"],
                   [now(), ad_id, title, price, f"{wh.BASE}/iad/object?adId={ad_id}"])
    rows = fl.get("rowsFound")
    print(f"Merkliste: {len(items)} Einträge gelesen" + (f" (laut willhaben {rows})" if rows else "")
          + f", {len(new)} neu")
    state["merkliste_checked"] = now()
    state["merkliste_count"] = len(items)
    save(STATE, state)
    if new:
        def pr(p):
            try:
                return eur(float(str(p).replace(",", ".")))
            except ValueError:
                return "?"
        lines = [f"• {t} ({pr(p)})" for _, t, p in new[:8]]
        if len(new) > 8:
            lines.append(f"… und {len(new) - 8} weitere")
        push(f"Merkliste: {len(new)} neu auf der Watchlist", "\n".join(lines),
             url=f"{wh.BASE}/iad/object?adId={new[0][0]}", prio="default", tags="star")


if __name__ == "__main__":
    os.makedirs(ROOT, exist_ok=True)
    cmd = sys.argv[1] if len(sys.argv) > 1 else "search"
    if cmd == "recheck":
        BACKFILL = True
        cmd = "search"
    # Ohne Dauerschleife: Watchlist 1× täglich ab 18 Uhr Wien (vorher die Merkliste), einmal pro Tag,
    # entweder im Watch-Cron (Reserve) oder im ersten Suchlauf danach. Gemeinsamer Stempel data/.watch_slot.
    h_now = datetime.now(VIE).hour
    slot = 18 if h_now >= 18 else None   # Hannes 18.12.: Watchlist nur 1× täglich, fertig vor 19 Uhr
    slot_key = f"{datetime.now(VIE).strftime('%Y-%m-%d')}-{slot}"
    wstamp = os.path.join(ROOT, ".watch_slot")
    need_slot = (slot is not None and not BACKFILL and cmd in ("search", "watch")
                 and (open(wstamp).read().strip() if os.path.exists(wstamp) else "") != slot_key)

    def slot_jobs(with_watch):
        with open(wstamp, "w") as fh:
            fh.write(slot_key)
        if slot == 18:
            try:
                run_merkliste()
            except Exception as e:  # noqa: BLE001
                print("Merkliste fehlgeschlagen:", e)
        if with_watch:
            run_watch()
        try:
            run_tracking()
        except Exception as e:  # noqa: BLE001
            print("Tracking fehlgeschlagen:", e)

    if need_slot and cmd == "watch":
        slot_jobs(with_watch=False)  # watch selbst läuft gleich im Dispatch
    {"search": run_search, "watch": run_watch, "visiontest": run_visiontest, "batch": run_batch, "odo": run_odo, "thumbs": run_thumbs, "bewertungen": write_bewertungen, "revalue": run_revalue, "modelltest": run_modelltest, "tracking": run_tracking, "merkliste": run_merkliste,
     "ping": lambda: push("Willhaben-Roboter 🚲", "Test: Hier kommen deine Schnäppchen-Alarme (≥35% unter Wert) an!",
                          tags="tada")}[cmd]()
    if need_slot and cmd == "search":
        slot_jobs(with_watch=True)
    # Modellvergleich einmal täglich ab 19 Uhr Wien im ersten Suchlauf (GitHubs eigener Zeitplan ist unzuverlässig)
    if cmd == "search" and not BACKFILL and datetime.now(VIE).hour >= 19:
        stamp = os.path.join(ROOT, ".modelltest_stamp")
        today = datetime.now(VIE).strftime("%Y-%m-%d")
        if (open(stamp).read().strip() if os.path.exists(stamp) else "") != today and today <= MODELLTEST_BIS:
            with open(stamp, "w") as fh:
                fh.write(today)
            run_modelltest()
