"""Rough market-value estimate for a used Bosch e-bike (EUR).

Two sources, combined:
 1) a rule-based model (Bosch drive line, battery, brand tier, age, condition)
 2) median asking price of comparable working bikes currently on willhaben
The result is a guide, not an appraisal.
"""
import re
import statistics
import time
from datetime import date

import willhaben as wh

THIS_YEAR = date.today().year

# typical new price (EUR) of a complete bike by Bosch drive line (× Markenfaktor ± Akku).
# 20.12.: CX 4300->3300, Performance 3300->2900, Active+ 2800->2600, Active 2500->2300 (Recherche-Test:
# Ersatz-UVPs lagen ~30 % über den belegten Listenpreisen, z. B. Haibike Trekking 9 3.899 statt 5.195 €)
DRIVE_NEW = [
    (r"turbo\s*levo|\blevo\b", "Specialized Turbo Levo (Brose)", 5500),
    (r"turbo\s*(vado|como|tero)|\bvado\b|\bcomo\b|\btero\b", "Specialized Turbo Vado/Como/Tero (Brose)", 3800),
    (r"creo\s*sl|\b(levo|vado)\s*sl\b|\bsl\s*1\.[12]\b", "Specialized SL (SL 1.1)", 4500),
    (r"\bbrose\b|specialized\s*turbo", "Brose", 3500),
    (r"cargo\s*line", "Cargo Line", 5500),
    (r"performance\s*(line\s*)?sx|\bsx\b", "Performance Line SX", 4800),
    (r"\bcx\b|performance\s*(line\s*)?cx|\b(85|100|120)\s*nm", "Performance Line CX", 3300),
    (r"performance\s*(line)?\s*(speed)", "Performance Speed", 4500),
    (r"performance", "Performance Line", 2900),
    (r"active\s*(line)?\s*plus", "Active Line Plus", 2600),
    (r"active", "Active Line", 2300),
]
DEFAULT_DRIVE = ("Bosch (Linie unbekannt)", 3000)

BRAND_TIER = {
    1.35: ["riese", "müller", "mueller", "r&m", "stromer", "moustache", "gazelle", "santa cruz", "orbea"],
    1.15: ["cube", "ktm", "haibike", "scott", "trek", "focus", "giant", "simplon", "kalkhoff",
           "rotwild", "lapierre", "ghost", "flyer", "corratec", "bergamont",
           "centurion", "merida", "winora", "husqvarna", "canyon", "rose", "kona", "felt"],
    0.85: ["prophete", "fischer", "zündapp", "zundapp", "telefunken", "llobe", "rex", "blaupunkt"],
}

GEN_HINT = [  # Bosch drives/components that only exist from ~2020 onwards
    (r"smart\s*system", 2022), (r"\bcx\s*gen\s*4|bosch.{0,30}gen\s*4|4\.\s*gen", 2020), (r"(bosch|performance)[^\n]{0,20}\bsx\b|\bsx\b[^\n]{0,10}(motor|antrieb)", 2023),
    (r"powertube\s*750|750\s*wh", 2021), (r"powertube\s*625|\b625\s*wh|\b625\b", 2020), (r"kiox\s*300|kiox\s*500|purion\s*200|led\s*remote", 2022),
    (r"powertube\s*800|800\s*wh", 2024), (r"\bkiox\b", 2020), (r"nyon\s*\(?20(2[1-9])", 2021),
]

DEFECT_WORDS = ["defekt", "unfall", "sturz", "rahmenbruch", "rahmen gebrochen", "riss", "kaputt",
                "beschädigt", "beschaedigt", "bastler", "fehler", "error", "geht nicht", "funktioniert nicht",
                "ohne akku", "akku fehlt", "ersatzteil", "unfallschaden", "verbogen"]


def is_bosch(text):
    return bool(re.search(r"\bbosch\b", text, re.I))


BROSE_RE = re.compile(r"\bbrose\b|specialized\s*turbo|turbo\s*(levo|vado|como|tero|creo)|specialized\s*(levo|vado|como|tero|creo)|"
                      r"creo\s*sl|\b(levo|vado)\s*sl\b|\bsl\s*1\.[12]\b", re.I)  # Brose + alle Specialized-Motoren (auch SL 1.1)


def is_brose(text):
    """Brose motors, incl. Specialized Turbo bikes (Specialized 'Turbo' motors are built by Brose)."""
    return bool(BROSE_RE.search(text))


def find_year(text):
    """Model / purchase year from explicit wording only (ignores test/service dates). None if unknown."""
    t = text.lower()
    hits = []
    for m in re.finditer(r"(baujahr|bj\.?|modelljahr|modell|my|jahrgang|gekauft|kaufdatum|erstkauf|kauf)"
                         r"[\s:\-/]*(?:(?:im|in|am|ende|anfang|mitte)\s+)?(?:\d{1,2}[./]\s*)?(?:[a-zä]+\s+)?(20[12]\d)\b", t):
        hits.append(int(m.group(2)))
    for m in re.finditer(r"\bmy\s?'?(\d{2})\b", t):
        hits.append(2000 + int(m.group(1)))
    # a bare year in the ad title (e.g. "KTM Macina 2021") is usually the model year
    first_line = t.split("\n", 1)[0]
    hits += [int(y) for y in re.findall(r"\b(20[12]\d)\b", first_line)]
    hits = [y for y in hits if 2010 <= y <= THIS_YEAR + 1]
    model = [int(y) for y in re.findall(r"(?:modelljahr|modell|\bmy)[\s:\-/]*(20[12]\d)\b", t)]
    if model:
        year = max(model)  # model year is what counts for value
    else:
        year = min(hits) if hits else None   # Baujahr beats later purchase mentions
    hint = None
    for pat, y in GEN_HINT:
        if re.search(pat, t):
            hint = max(hint or 0, y)
    return year, hint


MILEAGE_RE = re.compile(
    r"(?:laufleistung|km[- ]?stand|kilometerstand|kilometer|gefahren|fahrleistung|tacho|gesamt[- ]?km|odo)"
    r"[^0-9\n]{0,25}?(?:ca\.?|zirka|circa|etwa|rund|knapp|nur|ungefähr|~)?\s*(\d{1,3}(?:[.\s']\d{3})+|\d{2,6})\s*(?:km|kilometer)?"
    r"|(?:nur|ca\.?|zirka|circa|etwa|rund|knapp|~)\s*(\d{1,3}(?:[.\s']\d{3})+|\d{2,6})\s*(?:km|kilometer)\b[^.\n]{0,30}?(?:gefahren|gelaufen|laufleistung|am tacho|runter|drauf)"
    r"|(\d{1,3}(?:[.\s']\d{3})+|\d{2,6})\s*(?:km|kilometer)\s*(?:gefahren|gelaufen|laufleistung|am tacho|runter|drauf|km-stand)",
    re.I)


def find_mileage(text):
    """Odometer reading in km from listing text, None if not stated. Ignores range ('Reichweite 100 km')."""
    best = None
    for m in MILEAGE_RE.finditer(text or ""):
        raw = next(g for g in m.groups() if g)
        ctx = text[max(0, m.start() - 25):m.start()].lower()
        if "reichweite" in ctx or "akku" in m.group(0).lower():
            continue
        try:
            km = int(re.sub(r"[.\s']", "", raw))
        except ValueError:
            continue
        if 20 <= km <= 80000:
            best = max(best or 0, km)
    return best


MAX_PLAUSIBLE_KM = 30000  # darüber: wohl falsch gelesen (Hannes 20.12.) -> wie unbekannt behandeln


def plausible_km(km):
    try:
        km = int(km or 0)
    except (TypeError, ValueError):
        return None
    return km if 0 < km <= MAX_PLAUSIBLE_KM else None


def mileage_factor(km, age=None):
    """Wear deduction: up to 2000 km free, then -2.5 % per 1000 km, floor 0.55."""
    km = plausible_km(km)
    if not km or km <= 2000:
        return 1.0
    return max(0.55, 1 - 0.025 * (km - 2000) / 1000)


def drive_line(text):
    for pat, name, price in DRIVE_NEW:
        if re.search(pat, text, re.I):
            return name, price
    return DEFAULT_DRIVE


def brand_factor(text):
    t = text.lower()
    for f, names in BRAND_TIER.items():
        for n in names:  # whole words only ("rose" must not match "Brose", "rex" not "Rexx...")
            if re.search(r"(?<![a-zäöüß])" + re.escape(n) + r"(?![a-zäöüß])", t):
                return f, n
    return 1.0, None


def battery_wh(text):
    m = re.findall(r"(\d{3})\s*wh", text.lower())
    return max(int(x) for x in m) if m else None


def condition(text, zustand=""):
    t = text.lower()
    z = (zustand or "").lower()
    factor, notes = 1.0, []
    if "neuwertig" in z or "neu" == z:
        factor = 1.05
    t = re.sub(r"(von|aus) einem anderen\s+(e-?)?(rad|bike)[^.]*", "", t)
    if "akku" in t and any(w in t for w in ["akku defekt", "ohne akku", "akku fehlt", "akku kaputt", "akku tot"]):
        factor -= 0.25
        notes.append("Akku defekt/fehlt (-25%)")
    if re.search(r"motor\s*(ist\s*)?(defekt|kaputt)|motorschaden", t):
        factor -= 0.30
        notes.append("Motor defekt (-30%)")
    if re.search(r"rahmen(bruch|\s*gebrochen|\s*riss)|riss\s*im\s*rahmen", re.sub(r"anderen\s+(e-?)?(rad|bike)[^.]*", "", t)):
        factor -= 0.45
        notes.append("Rahmenschaden (-45%)")
    if not notes and ("defekt" in z or any(w in t for w in DEFECT_WORDS)):
        factor -= 0.20
        notes.append("Defekt/Unfall allgemein (-20%)")
    return max(factor, 0.2), notes


# --- Preisbildung nach dem Dossier "Gebrauchte E-Bikes 2020–2023" (5 Schritte) ---
# 1) echter Neupreis = UVP minus damals üblicher Kaufrabatt
KAUFRABATT = {2019: 0.10, 2020: 0.05, 2021: 0.05, 2022: 0.20, 2023: 0.25, 2024: 0.15}
PRIVAT_ABSCHLAG = 0.15          # 3) privat 10-20 % unter Händlerniveau -> Mitte
SMART_RE = re.compile(r"smart\s*system|kiox\s*[35]00|purion\s*[24]00|led\s*remote|system\s*remote|cx\s*gen\s*5|\bsx\b", re.I)


SERVICE_PCT = 0.05   # Durchsicht/Service pauschal 5 % (Hannes 17.12.)


def age_keep(age):
    """Restwert-Anteil nach Alter (Hannes 18.12.): J1 −25 %, J2–3 je −12 %, ab J4 je −7 %, Untergrenze 30 %."""
    if age < 1:
        return 0.85
    keep = 0.75 * 0.88 ** min(age - 1, 2) * 0.93 ** max(age - 3, 0)
    return max(0.30, keep)


def km_adjust(km):
    """4) Kilometer-Korrektur (Anteil). Über 30.000 km = wohl Lesefehler -> neutral."""
    km = plausible_km(km)
    if not km:
        return 0.0               # unbekannt: neutral
    if km < 2000:
        return 0.05
    if km <= 7000:
        return 0.0
    if km <= 15000:
        return -0.075
    return -0.15


def estimated_uvp(drive, brand, wh_):
    """Ersatz-UVP für gespeicherte Bewertungen neu rechnen (revalue nach Änderung der Linienpreise)."""
    price = next((p for _, n, p in DRIVE_NEW if n == drive), DEFAULT_DRIVE[1])
    bf = next((f for f, names in BRAND_TIER.items() if brand in names), 1.0) if brand else 1.0
    return round(price * bf + (250 if wh_ and wh_ >= 625 else -250 if wh_ and wh_ <= 400 else 0))


def rule_value(text, year, zustand="", new_price=None, mileage=None):
    drive, line_price = drive_line(text)
    bf, brand = brand_factor(text)
    wh_ = battery_wh(text)
    try:
        np_ = float(new_price) if new_price else None
    except (TypeError, ValueError):
        np_ = None
    if np_ and 800 <= np_ <= 15000:
        uvp, uvp_src = np_, "Spezifikation"
    else:
        uvp = line_price * bf + (250 if wh_ and wh_ >= 625 else -250 if wh_ and wh_ <= 400 else 0)
        uvp_src = "geschätzt"
    y = year or THIS_YEAR - 4
    kr = KAUFRABATT.get(y, 0.10)
    street = uvp * (1 - kr)
    age = max(0, THIS_YEAR - y)
    keep = age_keep(age)                                          # 2) Restwert-Kurve (Händlerniveau)
    dealer = street * keep
    private = dealer * (1 - PRIVAT_ABSCHLAG)
    km = mileage if mileage else find_mileage(text)
    km_pct = km_adjust(km)
    sys_pct = -0.05 if is_bosch(text) and not SMART_RE.search(text) else 0.0   # Bosch System 2
    cf, notes = condition(text, zustand)
    before = private * (1 + km_pct) * (1 + sys_pct) * cf
    service = round(before * SERVICE_PCT)
    value = before - service
    return {
        "mileage": km, "drive": drive, "brand": brand, "battery_wh": wh_, "age": age, "year": y,
        "uvp": round(uvp), "uvp_quelle": uvp_src, "kaufrabatt_pct": round(kr * 100), "strassenpreis": round(street),
        "altersabschlag_pct": round((1 - keep) * 100), "haendlerwert": round(dealer),
        "privatabschlag_pct": round(PRIVAT_ABSCHLAG * 100), "km_abschlag_pct": round(km_pct * 100, 1),
        "system_abschlag_pct": round(sys_pct * 100), "service_pct": round(SERVICE_PCT * 100), "servicekosten": service,
        "intact_value": round(private), "condition_factor": round(cf, 2), "condition_notes": notes,
        "value": max(50, round(value)),
    }


GENERIC = {"bike", "ebike", "e-bike", "fahrrad", "defekt", "unfall", "bosch", "verkaufe", "elektro", "elektrofahrrad",
           "mit", "und", "brose", "für", "zoll", "herren", "damen", "motor", "akku", "neu", "gebraucht", "top",
           "zustand", "sehr", "gut", "unbekannt", "vermutlich", "variante", "nicht", "erkennbar", "line", "active",
           "performance", "city", "trekking", "e-trekkingrad", "tiefeinsteiger", "rahmen", "größe", "groesse",
           # Radtyp-Wörter sind kein Modellname (sonst wird aus "E-MTB Centurion Backfire" das Modell "mtb")
           "mtb", "emtb", "fully", "hardtail", "mountainbike", "e-mountainbike", "enduro", "trail", "pedelec", "turbo"}
MTB_RE = re.compile(r"\bmtb\b|e-?mtb|mountain|fully|\bfs\b|hardtail|enduro|\btrail\b|\bpro\s*mtb|\bsx\b|"
                    # bekannte E-MTB-Modellnamen (stehen oft ohne "MTB" im Titel)
                    r"backfire|numinis|no\s*pogo|lhasa|kapoho|lycan|chacana|prowler|\blevo\b|\brail\b|powerfly|xyron|cairon|"
                    r"ransom|genius|\bstrike\b|sduro|allmtn|alltrail|reaction\s*hybrid|stereo\s*hybrid|moterra|trance\s*e|"
                    r"\bheckler\b|\bvala\b|\bwild\b|rise\s*h|\bfathom\s*e|hybrid\s*(hard|full)nine|copperhead|sam\s*evo", re.I)
MIN_COMPARABLES = 5   # erst ab so vielen echten Vergleichen gilt der Median als belastbar (Hannes 18.12.)
MAX_DETAIL_FETCH = 6  # höchstens so viele Vergleichsanzeigen ganz lesen (willhaben 429)
YEAR_TOL = 1          # Vergleichsräder: Baujahr ±1
CAP_FACTOR = 1.10     # Formel höchstens Marktwert +10 %
HINT_FACTOR = 1.30    # 💡 wenn Markt ≥ 1,3 × Formel …
HINT_PRICE = 0.75     # … und Preis ≥ 25 % unter Markt
SYS2_RE = re.compile(r"intuvia|nyon\s*\(?20(1[4-9]|20)|purion(?!\s*[24]00)|kiox(?!\s*[35]00)|\bgen\s*[234]\b|cx\s*gen\s*4|powerpack", re.I)


def bike_type(text):
    return "MTB" if MTB_RE.search(text) else "City/Trekking"


def drive_class(text):
    """Grobe Motorklasse für den Vergleich; None = nicht erkennbar."""
    name, _ = drive_line(text)
    if name == DEFAULT_DRIVE[0]:
        return None
    if "Brose" in name or "Specialized" in name:
        return "Brose"   # Brose und Specialized-Motoren (inkl. SL) als eine Klasse
    if name.startswith("Active"):
        return "Active"
    if name in ("Performance Line CX", "Performance Line SX", "Cargo Line"):
        return "CX"
    return "Performance"


def smart_class(text):
    """Bosch Smart System ja/nein; None = nicht erkennbar (dann wird nicht gefiltert)."""
    if SMART_RE.search(text):
        return "smart"
    if SYS2_RE.search(text):
        return "system2"
    return None


BATTERY_NUMS = {"250", "300", "320", "360", "400", "418", "430", "500", "504", "522", "530", "540", "545", "600",
                "625", "630", "700", "710", "720", "750", "756", "800", "850", "900", "1000", "1125", "1250"}


def model_number(text):
    """Modellnummer/Ausstattungsstufe aus der Modellbezeichnung, z. B. 'Turbo Vado 3.0' -> '3.0',
    'Macina Tour CX 510' -> '510'. Akku-Größen und Jahreszahlen zählen nicht."""
    for m in re.finditer(r"(?<![\d.])(\d\.\d|\d{3})(?![\d.])(?!\s*wh)", text.lower()):
        n = m.group(1)
        if n not in BATTERY_NUMS:
            return n
    return None


def comparable_median(ad_title, year, motor="bosch", text="", brand=None, model=None, exclude_id=None):
    """Median der Angebotspreise WIRKLICH vergleichbarer Räder:
    privat, intakt, gleiche Marke im Titel, gleicher Radtyp (City/Trekking vs. MTB),
    gleiche Modellfamilie (erstes Modellwort, z. B. Kapoho/Lycan/Macina), gleiche Motorklasse und
    Smart System ja/nein (wenn erkennbar), Baujahr ±1.
    Rückgabe: (median×0,9 oder None, Anzahl, Liste der Vergleiche)."""
    full = f"{ad_title} {text}"
    brand = (brand or brand_factor(full)[1] or "").lower().strip()
    if brand in ("unbekannt", "none"):
        brand = ""
    words = [w for w in re.findall(r"[a-zA-ZäöüÄÖÜ0-9.]{3,}", f"{model or ''} {ad_title}".lower())
             if w not in GENERIC and w != brand and not re.fullmatch(r"20\d\d|\d+wh", w)]
    if not brand:  # ohne Marke kein fairer Vergleich
        return None, 0, []
    my_type, my_drive, my_smart = bike_type(full), drive_class(full), smart_class(full)
    if brand == "bosch":   # Akku/Motor als Einzelteil, kein ganzes Rad
        return None, 0, []
    model_num = model_number(f"{model or ''} {ad_title}")
    found, unsure, exact, seen, details = [], [], [], set(), 0
    model_word = words[0] if words else None
    variant = words[1] if len(words) > 1 and words[1] not in (brand, model_word) else None
    # Pass 1: Marke + Modellfamilie (ohne Motor-Stichwort – viele Inserate nennen "Bosch" nicht im Titel).
    #         Gleiches Modell ist der stärkste Hinweis: fehlendes Baujahr ist hier als Auffüllung erlaubt.
    # Pass 2: nur Marke + Motor, dann streng (Radtyp gleich, Baujahr muss erkennbar sein).
    passes = ([("model", [brand, model_word])] if model_word else []) + [("brand", [brand, motor])]
    for mode, kw in passes:
        for zpath in ("/a/zustand-gebraucht-23", "/a/zustand-neuwertig-2546"):
            try:
                _, ads = wh.search(path=wh.EBIKE_CAT + zpath, rows=90, keyword=" ".join(kw))
            except Exception:
                continue
            for a in ads:
                if a["id"] in seen or a["id"] == exclude_id:
                    continue
                seen.add(a["id"])
                p, t = a["price"], f"{a['title']} {a['snippet']}"
                tl = t.lower()
                if (a.get("dealer") or not p or p < 300 or p > 12000
                        or any(w in tl for w in ("defekt", "unfall", "bastler", "ersatzteil", "suche "))
                        or brand not in tl):
                    continue
                if bike_type(t) != my_type:
                    continue
                if mode == "model" and model_word not in tl:
                    continue
                if mode == "model" and model_num and not re.search(r"(?<![\d.])" + re.escape(model_num) + r"(?![\d])", tl):
                    continue  # 20.12.: Vado 3.0 ≠ Vado 4.0, Tour CX 510 ≠ 610
                if mode == "brand" and brand not in a["title"].lower():
                    continue
                dc = drive_class(t)
                if my_drive and dc and dc != my_drive:
                    continue
                sc = smart_class(t)
                if my_smart and sc and sc != my_smart:
                    continue
                y, hint = find_year(tl)
                if year and not y and mode == "model" and details < MAX_DETAIL_FETCH:
                    # Jahr steht nicht im Kurztext -> einmal die ganze Anzeige lesen
                    details += 1
                    try:
                        dd = wh.detail(a["url"])
                        y, hint = find_year(f"{a['title']}\n{dd.get('description') or ''}")
                        time.sleep(1)
                    except Exception:
                        pass
                if year:
                    # Baujahr ±1; Technik-Hinweise (625/750 Wh, Smart System …) schließen deutlich neuere Räder aus.
                    # Ohne erkennbares Jahr nur bei gleicher Modellfamilie (Pass 1).
                    if (y and abs(y - year) > YEAR_TOL) or (hint and hint > year + YEAR_TOL) \
                            or (not y and mode != "model"):
                        continue
                c = {"preis": p, "titel": a["title"][:70], "jahr": y, "link": a["url"]}
                (found if y or not year else unsure).append(c)
                if mode == "model" and variant and variant in tl and (y or not year):
                    exact.append(c)
        if len(found) >= MIN_COMPARABLES:
            break
    if len(exact) >= MIN_COMPARABLES:
        found = exact        # genug Räder derselben Variante (z. B. "Vado 3.0", "Macina Touring") -> nur diese
    elif len(found) < MIN_COMPARABLES:
        found += unsure      # gleiche Modellfamilie ohne erkennbares Baujahr nur als Auffüllung
    if len(found) < MIN_COMPARABLES:
        return None, len(found), found
    # Angebotspreise liegen ~10 % über echten Verkaufspreisen
    return round(statistics.median(f["preis"] for f in found) * 0.9), len(found), found


def estimate(title, text, zustand="", year=None, new_price=None, mileage=None, brand=None, model=None, ad_id=None):
    full = f"{title}\n{text}"
    r = rule_value(full, year, zustand, new_price=new_price, mileage=mileage)
    med, n, comps = comparable_median(title, year, "specialized" if is_brose(full) and not is_bosch(full) else "bosch",
                                      text=text, brand=brand, model=model, exclude_id=ad_id)
    r["formelwert"] = r["value"]
    r["comparables"], r["comparable_median"], r["gedeckelt"] = n, med, False
    r["vergleiche"] = sorted(comps, key=lambda c: c["preis"])[:15]
    r["markt_interessant"] = False
    if med:
        mv = med * r["condition_factor"]
        # 5) Marktcheck: Formel höchstens Marktwert +10 %
        if r["value"] > mv * CAP_FACTOR:
            r["value"] = round(mv * CAP_FACTOR)
            r["gedeckelt"] = True
        # Formel deutlich unter belastbarem Markt -> Hinweis "könnte interessant sein"
        elif mv >= r["value"] * HINT_FACTOR:
            r["markt_interessant"] = True
    return r
