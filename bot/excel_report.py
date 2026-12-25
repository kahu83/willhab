"""Excel-Bericht data/BEWERTUNG.xlsx
Blatt 1 "So sucht der Roboter": Vorgehensweise Schritt für Schritt (bei jeder Änderung der Methode hier anpassen!)
Blatt 2 "Bewertung": jedes bewertete Rad mit Foto, Schätzwert und kurzer Begründung
Blatt 3 "Tracking": Beobachtung der bewerteten Räder (verkauft? Preissenkungen?)
Blatt 4 "Watchlist": alle überwachten Anzeigen mit Foto, Status und Änderungen
Blatt 5 "Defekt & Unfall": alle gemeldeten Defekt-/Unfallräder
Blatt 6 "Aussortiert": geprüfte Räder ohne Schätzwert, mit Grund
Paket 4 (18.12.): das ist der EINZIGE Bericht (Drive bekommt nur diese Datei).
"""
import csv
import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
import io
import os
import sys

from openpyxl import Workbook
from openpyxl.drawing.image import Image as XLImage
from openpyxl.formatting.rule import ColorScaleRule
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

sys.path.insert(0, os.path.dirname(__file__))
import tracking  # noqa: E402

TRACK = {}  # id -> Tracking-Eintrag (wird in write() geladen)

ROOT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")
THUMBS = os.path.join(ROOT, "thumbs")

GREEN, GREY, INK, LINE = "1F6F54", "5F6A63", "1D2420", Side(style="thin", color="DDE1DC")
F = "Arial"
VERDICT = {  # Einstufung -> (Text, Schrift, Hintergrund)
    "Alarm ≥35%": ("🔥 Alarm", "FFFFFF", "C0392B"),
    "Deal ≥25%": ("Deal", "FFFFFF", "1F6F54"),
    "Markt-Hinweis": ("💡 Hinweis", "1D2420", "F6C744"),
    "bewertet": ("bewertet", "5F6A63", "EEF0ED"),
}

# ------------------------------------------------------------------ Blatt 1: Vorgehensweise
# >>> Bei jeder Änderung an Suche/Bewertung diese Liste mitändern (Stand-Datum unten). <<<
STAND = "20.12.2026"
VORGEHEN = [
    ("Suche", [
        ("1", "Wann", "Alle 30 Minuten: Home Assistant startet den GitHub-Lauf (GitHub-Zeitplan stündlich als Reserve, Wächter prüft stündlich)."),
        ("2", "Wo", "willhaben › Fahrräder › E-Bikes, neueste zuerst, max. 2 Seiten à 200 Anzeigen. Zusätzlich die Kategorie mit Zustand „defekt“."),
        ("3", "Neu?", "Nur Anzeigen, die der Roboter noch nicht kennt, werden weiter geprüft."),
        ("4", "Umkreis", "Luftlinie vom Standort 4493 Wolfern, max. 170 km (Koordinaten der Anzeige)."),
        ("5", "Defekt/Unfall", "Stichwörter (defekt, Unfall, Motorschaden, Akku tot …) oder Zustand „defekt“ → Blatt „Defekt & Unfall“ + sofort Push (Baujahr ≥ 2018 hohe Priorität)."),
    ]),
    ("Filter", [
        ("6", "Anbieter", "Nur private Verkäufer."),
        ("7", "Preis", "Höchstens 1.500 €."),
        ("8", "Motor", "Bosch, Brose oder Specialized (alle, auch SL 1.1). Erkannt aus Text und Fotos: eine KI-Prüfung pro Anzeige liefert Motor und Modelljahr zusammen (max. 50 Räder/Tag)."),
        ("9", "Modelljahr", "Ab 2018. Aus Text (Baujahr, Modelljahr, Kaufjahr) oder Fotos/Spezifikation; unbekannt → aussortiert."),
    ]),
    ("Bewertung (Schätzwert)", [
        ("10", "Neupreis (UVP)", "Aus der Hersteller-Spezifikation (KI-Prüfung). Sonst geschätzt: Bosch-Linie (Active 2.300 €, Active Plus 2.600 €, Performance 2.900 €, CX 3.300 € …) × Markenfaktor ± Akkugröße (gesenkt am 20.12. nach dem Recherche-Test)."),
        ("11", "Kaufrabatt", "Damals üblicher Rabatt nach Modelljahr: 2019 10 %, 2020/21 5 %, 2022 20 %, 2023 25 %, 2024 15 %."),
        ("12", "Alter", "Restwert Händlerniveau: Jahr 1 −25 %, Jahr 2–3 je −12 %, ab Jahr 4 je −7 %, mindestens 30 % (Hannes 18.12.)."),
        ("13", "Privatverkauf", "−15 % gegenüber Händlerpreis."),
        ("14", "Kilometer", "unter 2.000 km +5 %, bis 7.000 km ±0, bis 15.000 km −7,5 %, darüber −15 %, unbekannt ±0. Über 30.000 km = wohl falsch gelesen → wie unbekannt."),
        ("15", "Motorsystem", "Bosch System 2 (kein Smart System) −5 %."),
        ("16", "Zustand", "Neuwertig +5 %, Akku defekt/fehlt −25 %, Motor defekt −30 % usw."),
        ("17", "Durchsicht", "−5 % pauschal für Service/Durchsicht."),
        ("18", "Ergebnis", "Das Ergebnis ist der Formelwert."),
    ]),
    ("Marktcheck (Vergleich mit willhaben)", [
        ("19", "Vergleichsräder", "Suche auf willhaben nach Marke + Modellfamilie (z. B. Kapoho, Lycan, Macina). Gezählt werden nur: private Anbieter, intakt (kein defekt/Unfall/Bastler), gleiche Marke und Modellfamilie im Titel, bei Modellnummer auch diese (Vado 3.0 ≠ 4.0, Tour CX 510 ≠ 610), gleicher Radtyp (City/Trekking vs. MTB/Fully), gleiche Motorklasse (Active / Performance / CX / Brose) und Smart System ja/nein (wenn erkennbar, sonst wird gezählt), Baujahr erkennbar und ±1 Jahr, nicht die Anzeige selbst."),
        ("20", "Belastbar?", "Erst ab 5 solchen Vergleichsrädern gilt der Markt als belastbar. Marktwert = Median der Angebotspreise × 0,9 (Angebote liegen ~10 % über echten Verkaufspreisen)."),
        ("21", "Obergrenze", "Liegt der Formelwert mehr als 10 % über dem Marktwert, wird auf Marktwert +10 % gedeckelt."),
        ("22", "Hinweis", "Liegt der Marktwert ≥ 1,3 × über dem Formelwert UND der Preis ≥ 25 % unter dem Marktwert → „💡 Könnte interessant sein“ (kommt im Abend-Push)."),
    ]),
    ("Ergebnis & Meldungen", [
        ("23", "Nachrecherche", "Bevor ein Deal, Alarm oder 💡 gemeldet wird: gründliche Websuche (KI, bis 4 Suchen, max. 15 Räder/Tag): richtiges Modell und Jahr, belegte UVP, heutiger Neupreis im Abverkauf, Laufleistung plausibel? Belegte Werte ersetzen die erste Schätzung, der Wert wird neu gerechnet und auf max. 80 % des heutigen Neupreises gedeckelt. Fällt das Rad dann unter die Schwelle, gibt es keine Meldung (Hannes 20.12., nach Test: 3 von 5 Meldungen waren wohl falsch)."),
        ("24", "Rabatt", "Rabatt = 1 − Preis / Schätzwert."),
        ("25", "Deal", "≥ 25 % unter Schätzwert → sofort Push (normale Priorität), automatisch auf die Watchlist."),
        ("26", "Alarm", "≥ 35 % unter Schätzwert → sofort 🔥 Push (hohe Priorität)."),
        ("27", "Protokoll", "Jedes geprüfte Rad landet in dieser Datei (einziger Bericht, liegt auch im Drive-Ordner)."),
        ("28", "Beobachtung", "Jedes bewertete Rad wird verfolgt (Start: die letzten 50): Tage 1–30 täglich, 31–45 alle 2 Tage, dann Ende. Notiert: online seit, Preissenkungen, reserviert, offline. Offline nach „reserviert“ oder vor Tag 40 = wohl verkauft, zum Ablauf = abgelaufen. Gleiches Erstfoto oder gleicher Titel bei ähnlichem Preis = wieder eingestellt: wird verknüpft, behält das ursprüngliche „online seit“ und steht oben (Blatt Tracking, gelb)."),
        ("29", "Watchlist", "1× täglich (ab 18 Uhr, fertig vor 19 Uhr): Preis, Beschreibung, Status aller Watchlist-Anzeigen prüfen, die noch online sind (verkauft/offline = fertig). Blatt „Watchlist“."),
        ("30", "Abend-Push", "Nach dem Watchlist-Lauf ein gesammelter Push: 💡-Hinweise, Watchlist-Änderungen (Preis/Status), „läuft morgen ab“, neue Räder aus der Merkliste. Sofort kommen nur Alarm, Deal und Defekt."),
    ]),
]


def _font(**kw):
    kw.setdefault("name", F)
    kw.setdefault("size", 10)
    kw.setdefault("color", INK)
    return Font(**kw)


def sheet_method(ws):
    ws.title = "So sucht der Roboter"
    _print(ws)
    ws.sheet_view.showGridLines = False
    ws.column_dimensions["A"].width = 3
    ws.column_dimensions["B"].width = 5
    ws.column_dimensions["C"].width = 18
    ws.column_dimensions["D"].width = 100
    ws["B1"] = "So sucht und bewertet der Roboter"
    ws["B1"].font = _font(size=20, bold=True, color=GREEN)
    ws["B2"] = f"Stand der Methode: {STAND} · wird bei jeder Änderung angepasst"
    ws["B2"].font = _font(color=GREY)
    r = 4
    for block, steps in VORGEHEN:
        ws.cell(r, 2, block).font = _font(size=13, bold=True, color="FFFFFF")
        for c in (2, 3, 4):
            ws.cell(r, c).fill = PatternFill("solid", fgColor=GREEN)
        ws.row_dimensions[r].height = 22
        r += 1
        for nr, what, how in steps:
            ws.cell(r, 2, nr).font = _font(bold=True, color=GREEN)
            ws.cell(r, 3, what).font = _font(bold=True)
            ws.cell(r, 4, how).font = _font()
            for c in (2, 3, 4):
                ws.cell(r, c).alignment = Alignment(vertical="top", wrap_text=True)
                ws.cell(r, c).border = Border(bottom=LINE)
            ws.row_dimensions[r].height = 15 * max(1, -(-len(how) // 105))
            r += 1
        r += 1


# ------------------------------------------------------------------ helpers
def _img(ad_id, w):
    p = os.path.join(THUMBS, f"{ad_id}.jpg")
    if not os.path.exists(p):
        return None
    from PIL import Image
    im = Image.open(p).convert("RGB")
    h = round(im.height * w / im.width)
    im = im.resize((w * 2, h * 2))
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=80)
    buf.seek(0)
    x = XLImage(buf)
    x.width, x.height = w, h
    return x


def eur(x):
    return "–" if x is None else f"{x:,.0f} €".replace(",", ".")


def model_of(r):
    v = r.get("vision") or {}
    m = " ".join(x for x in (v.get("marke"), (v.get("modell") or "").split(" (")[0]) if x and x != "unbekannt")
    return m or r.get("title", "")


def motor_of(r):
    d = (r.get("calc") or {}).get("drive") or ""
    return d.replace(" (Linie unbekannt)", "").replace("Performance Line", "Perf.")


def short_reason(r):
    c = r.get("calc") or {}
    parts = [f"UVP {eur(c.get('uvp'))} ({'Spez.' if c.get('uvp_quelle') == 'Spezifikation' else 'geschätzt'})",
             f"Rabatt −{c.get('kaufrabatt_pct')} %", f"Alter {c.get('age')} J. −{c.get('altersabschlag_pct')} %", "privat −15 %"]
    if c.get("km_abschlag_pct"):
        parts.append(f"km {c['km_abschlag_pct']:+g} %")
    if c.get("system_abschlag_pct"):
        parts.append("System 2 −5 %")
    if c.get("condition_factor") not in (None, 1, 1.0):
        parts.append(f"Zustand ×{c['condition_factor']}")
    parts.append(f"Durchsicht −5 % = Formel {eur(c.get('formelwert', c.get('value')))}")
    txt = " → ".join(parts)
    rs = c.get("recherche")
    if rs:
        txt += (f"\n🔎 Recherche: {rs.get('modell') or '?'} {rs.get('modelljahr') or ''}, UVP {eur(rs.get('uvp_eur'))}"
                + (f", neu heute {eur(rs.get('neupreis_heute_eur'))}" if rs.get("neupreis_heute_eur") else "")
                + f" → vorher {eur(rs.get('wert_vorher'))}, jetzt {eur(c.get('value'))}"
                + (" (gedeckelt: max. 80 % vom Neupreis heute)" if c.get("neupreis_gedeckelt") else ""))
    return txt


def market_short(c):
    if c.get("comparable_median"):
        s = f"Markt {eur(c['comparable_median'])} aus {c['comparables']} Vergleichen"
        if c.get("gedeckelt"):
            s += " → gedeckelt"
        elif c.get("markt_interessant"):
            s += " → Markt deutlich höher!"
        return s
    return f"Markt: zu wenig Vergleiche ({c.get('comparables') or 0})"


def _head(ws, row, heads, widths):
    for c, (t, w) in enumerate(zip(heads, widths), 1):
        cell = ws.cell(row, c, t)
        cell.font = _font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor=GREEN)
        cell.alignment = Alignment(vertical="center", horizontal="center", wrap_text=True)
        ws.column_dimensions[get_column_letter(c)].width = w
    ws.row_dimensions[row].height = 30


def _print(ws):
    ws.page_setup.orientation = "landscape"
    ws.page_setup.paperSize = ws.PAPERSIZE_A4
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.page_setup.fitToWidth, ws.page_setup.fitToHeight = 1, 0


def _title(ws, text, sub):
    _print(ws)
    ws.sheet_view.showGridLines = False
    ws["B1"] = text
    ws["B1"].font = _font(size=20, bold=True, color=GREEN)
    ws["B2"] = sub
    ws["B2"].font = _font(color=GREY)


def _badge(cell, verdict):
    t, fg, bg = VERDICT.get(verdict, (verdict, INK, "FFFFFF"))
    cell.value = t
    cell.font = _font(bold=True, color=fg)
    cell.fill = PatternFill("solid", fgColor=bg)
    cell.alignment = Alignment(horizontal="center", vertical="center")


def _sorted(rated):
    order = {"Alarm ≥35%": 0, "Deal ≥25%": 1, "Markt-Hinweis": 2, "bewertet": 3}
    return sorted(rated, key=lambda r: (order.get(r["verdict"], 4), -(r.get("rabatt_pct") or -999), r.get("geprueft", "")))


# ------------------------------------------------------------------ Variante A: Kompakte Liste
def sheet_list(ws, rated, sub):
    ws.title = "Bewertung"
    _title(ws, "Bewertete E-Bikes", sub)
    H = 4
    heads = ["Foto", "Rad", "Bj", "km", "Motor", "Preis", "Schätzwert", "Unter Wert", "Einstufung", "Wie kommt der Wert zustande?",
             "Beobachtung"]
    _head(ws, H, heads, [19, 38, 7, 9, 14, 10, 11, 10, 13, 62, 34])
    rows = _sorted(rated)
    rows.sort(key=lambda r: not (TRACK.get(r["id"]) or {}).get("wieder_eingestellt_von"))  # wieder eingestellte oben
    for i, r in enumerate(rows):
        row, c = H + 1 + i, r["calc"]
        vals = [None, None, c.get("year"), r.get("laufleistung_km"), motor_of(r), r.get("price"), c.get("value"),
                (r.get("rabatt_pct") or 0) / 100, None, f"{short_reason(r)}\n{market_short(c)}"]
        for col, v in enumerate(vals, 1):
            cell = ws.cell(row, col, v)
            cell.font = _font()
            cell.alignment = Alignment(vertical="center", wrap_text=col in (2, 5, 10), horizontal="center" if col in (3, 4, 8) else None)
            cell.border = Border(bottom=LINE)
        t = ws.cell(row, 2, f'=HYPERLINK("{r["url"]}","{model_of(r).replace(chr(34), "")}")')
        t.font = _font(bold=True, underline="single", color=GREEN)
        t.alignment = Alignment(vertical="center", wrap_text=True)
        ws.cell(row, 10).font = _font(size=9, color=GREY)
        tr = TRACK.get(r["id"])
        oc = ws.cell(row, 11, tracking.short(tr) if tr else "–")
        oc.font = _font(size=9, bold=bool(tr and tr.get("wieder_eingestellt_von")))
        oc.alignment = Alignment(vertical="center", wrap_text=True)
        oc.border = Border(bottom=LINE)
        ws.cell(row, 6).number_format = ws.cell(row, 7).number_format = '#,##0 "€"'
        ws.cell(row, 7).font = _font(bold=True)
        ws.cell(row, 4).number_format = "#,##0"
        ws.cell(row, 8).number_format = "0 %"
        _badge(ws.cell(row, 9), r["verdict"])
        ws.row_dimensions[row].height = 78
        im = _img(r["id"], 130)
        if im:
            ws.add_image(im, f"A{row}")
    last = H + len(rated)
    ws.conditional_formatting.add(f"H{H + 1}:H{last}", ColorScaleRule(start_type="num", start_value=-0.3, start_color="F4C7C3",
                                                                     mid_type="num", mid_value=0, mid_color="FFFFFF",
                                                                     end_type="num", end_value=0.45, end_color="7BC8A4"))
    ws.auto_filter.ref = f"A{H}:K{last}"
    ws.freeze_panes = f"C{H + 1}"


# ------------------------------------------------------------------ Blatt Tracking
def sheet_tracking(ws, checked):
    ws.title = "Tracking"
    act = sum(1 for e in TRACK.values() if e.get("aktiv"))
    _title(ws, "Beobachtung: Wie schnell verkaufen sich die Räder?",
           f"{len(TRACK)} Räder, davon {act} aktiv · Tage 1–30 täglich, 31–45 alle 2 Tage · offline vor Tag 40 = wohl verkauft")
    H = 4
    heads = ["Foto", "Rad", "Einstufung\nBewertung", "Unter\nWert", "Preis\nStart", "Preis\njetzt", "Senkungen", "Summe",
             "Online seit", "Tage\nonline", "Status", "Status seit", "Ergebnis"]
    _head(ws, H, heads, [19, 34, 13, 8, 10, 10, 12, 8, 11, 8, 12, 11, 30])
    ws.row_dimensions[H].height = 32
    order = sorted(TRACK.values(), key=lambda e: e.get("erfasst", ""), reverse=True)
    order.sort(key=lambda e: (not e.get("wieder_eingestellt_von"), not e.get("aktiv")))  # wieder eingestellt, aktiv, beendet
    for i, e in enumerate(order):
        row, s_, r = H + 1 + i, tracking.summary(e), checked.get(e["id"]) or {}
        vals = [None, None, None, (r.get("rabatt_pct") or 0) / 100 if r.get("rabatt_pct") is not None else None,
                s_["preis_start"], s_["preis_jetzt"], s_["senkungen"], s_["senkung_pct"] / 100,
                s_["online_seit"].strftime("%d.%m.%Y") if s_["online_seit"] else "?", s_["tage_online"],
                e.get("status"), (e.get("status_seit") or "")[8:10] + "." + (e.get("status_seit") or "")[5:7] + ".",
                ("🔁 wieder eingestellt · " if e.get("wieder_eingestellt_von") else "") + (e.get("einstufung") or ("läuft" if e.get("aktiv") else ""))]
        for col, v in enumerate(vals, 1):
            cell = ws.cell(row, col, v)
            cell.font = _font()
            cell.alignment = Alignment(vertical="center", wrap_text=col in (2, 13), horizontal="center" if 4 <= col <= 12 else None)
            cell.border = Border(bottom=LINE)
        name = (model_of(r) if r else e.get("titel", "")).replace(chr(34), "")
        t = ws.cell(row, 2, f'=HYPERLINK("{e.get("url") or r.get("url", "")}","{name}")')
        t.font = _font(bold=True, underline="single", color=GREEN)
        t.alignment = Alignment(vertical="center", wrap_text=True)
        if r.get("verdict"):
            _badge(ws.cell(row, 3), r["verdict"])
        for col in (5, 6):
            ws.cell(row, col).number_format = '#,##0 "€"'
        ws.cell(row, 4).number_format = ws.cell(row, 8).number_format = "0 %"
        if e.get("wieder_eingestellt_von"):
            for col in range(2, 14):
                ws.cell(row, col).fill = PatternFill("solid", fgColor="FFF4C2")
        ws.row_dimensions[row].height = 60
        im = _img(e["id"], 100)
        if im:
            ws.add_image(im, f"A{row}")
    ws.auto_filter.ref = f"A{H}:M{H + len(TRACK)}"
    ws.freeze_panes = f"C{H + 1}"


# ------------------------------------------------------------------ Variante B: Karten
def sheet_cards(ws, rated, sub):
    ws.title = "Bewertung"
    _title(ws, "Bewertete E-Bikes", sub)
    for col, w in zip("ABCDEFGH", [2, 30, 2, 16, 22, 16, 22, 2]):
        ws.column_dimensions[col].width = w
    r0 = 4
    for r in _sorted(rated):
        c = r["calc"]
        _, fg, bg = VERDICT.get(r["verdict"], ("", INK, "EEF0ED"))
        # Kopfzeile
        ws.merge_cells(start_row=r0, start_column=4, end_row=r0, end_column=7)
        h = ws.cell(r0, 4, f'=HYPERLINK("{r["url"]}","{model_of(r).replace(chr(34), "")}  ·  {eur(r.get("price"))}  ·  {VERDICT.get(r["verdict"], (r["verdict"],))[0]}")')
        h.font = _font(size=12, bold=True, color=fg if bg != "EEF0ED" else GREEN)
        for col in range(2, 8):
            ws.cell(r0, col).fill = PatternFill("solid", fgColor=bg)
        ws.row_dimensions[r0].height = 26
        h.alignment = Alignment(vertical="center")
        facts = [("Preis", eur(r.get("price")), "Schätzwert", eur(c.get("value"))),
                 ("Unter Wert", f"{r.get('rabatt_pct')} %", "Markt", eur(c.get("comparable_median")) + (f" ({c.get('comparables')})" if c.get("comparable_median") else "")),
                 ("Baujahr", str(c.get("year") or "?"), "Laufleistung", f"{r['laufleistung_km']:,} km".replace(",", ".") if r.get("laufleistung_km") else "?"),
                 ("Motor", motor_of(r), "Ort", f"{r.get('ort') or '?'} ({round(r.get('entfernung_km') or 0)} km)")]
        for j, (k1, v1, k2, v2) in enumerate(facts):
            rr = r0 + 1 + j
            for col, v, bold in ((4, k1, False), (5, v1, True), (6, k2, False), (7, v2, True)):
                cell = ws.cell(rr, col, v)
                cell.font = _font(bold=bold, color=INK if bold else GREY, size=11 if bold else 9)
                cell.alignment = Alignment(vertical="center")
            ws.row_dimensions[rr].height = 20
        rr = r0 + 5
        ws.merge_cells(start_row=rr, start_column=4, end_row=rr, end_column=7)
        ws.cell(rr, 4, f"{short_reason(r)}  ·  {market_short(c)}").font = _font(size=9, color=GREY)
        ws.cell(rr, 4).alignment = Alignment(wrap_text=True, vertical="top")
        ws.row_dimensions[rr].height = 34
        for col in range(2, 8):
            ws.cell(rr, col).border = Border(bottom=Side(style="medium", color="C9CFC9"))
        im = _img(r["id"], 190)
        if im:
            ws.add_image(im, f"B{r0}")
        r0 += 7


# ------------------------------------------------------------------ Variante C: Rechenweg-Spalten (Ampel)
def sheet_steps(ws, rated, sub):
    ws.title = "Bewertung"
    _title(ws, "Bewertete E-Bikes – Rechenweg auf einen Blick", sub)
    H = 4
    heads = ["Foto", "Rad", "Bj", "UVP", "nach Rabatt\n& Alter", "privat", "Formel\n(km, System,\nZustand, −5 %)",
             "Markt\n(Vergleiche)", "Schätz-\nwert", "Preis", "Unter\nWert", "Einstufung"]
    _head(ws, H, heads, [19, 34, 7, 10, 11, 10, 13, 13, 11, 10, 9, 13])
    ws.row_dimensions[H].height = 48
    for i, r in enumerate(_sorted(rated)):
        row, c = H + 1 + i, r["calc"]
        mk = f"{eur(c['comparable_median'])}\n({c['comparables']})" if c.get("comparable_median") else f"–\n({c.get('comparables') or 0})"
        vals = [None, None, c.get("year"), c.get("uvp"), c.get("haendlerwert"), c.get("intact_value"),
                c.get("formelwert", c.get("value")), mk, c.get("value"), r.get("price"), (r.get("rabatt_pct") or 0) / 100, None]
        for col, v in enumerate(vals, 1):
            cell = ws.cell(row, col, v)
            cell.font = _font()
            cell.alignment = Alignment(vertical="center", horizontal="center" if col > 2 else None, wrap_text=True)
            cell.border = Border(bottom=LINE)
            if 4 <= col <= 10 and col != 8:
                cell.number_format = '#,##0 "€"'
        t = ws.cell(row, 2, f'=HYPERLINK("{r["url"]}","{model_of(r).replace(chr(34), "")}")')
        t.font = _font(bold=True, underline="single", color=GREEN)
        t.alignment = Alignment(vertical="center", wrap_text=True)
        for col in (4, 5, 6, 7):
            ws.cell(row, col).font = _font(color=GREY)
        ws.cell(row, 9).font = _font(bold=True, size=11)
        ws.cell(row, 9).fill = PatternFill("solid", fgColor="EAF4EF")
        ws.cell(row, 11).number_format = "0 %"
        ws.cell(row, 11).font = _font(bold=True)
        if c.get("markt_interessant"):
            ws.cell(row, 8).fill = PatternFill("solid", fgColor="FFF4C2")
        _badge(ws.cell(row, 12), r["verdict"])
        ws.row_dimensions[row].height = 78
        im = _img(r["id"], 130)
        if im:
            ws.add_image(im, f"A{row}")
    last = H + len(rated)
    ws.conditional_formatting.add(f"K{H + 1}:K{last}", ColorScaleRule(start_type="num", start_value=-0.3, start_color="F4C7C3",
                                                                     mid_type="num", mid_value=0, mid_color="FFFFFF",
                                                                     end_type="num", end_value=0.45, end_color="7BC8A4"))
    ws.auto_filter.ref = f"A{H}:L{last}"
    ws.freeze_panes = f"C{H + 1}"


VARIANTS = {"A": sheet_list, "B": sheet_cards, "C": sheet_steps}


VIE = ZoneInfo("Europe/Vienna")
W_STATUS = {"verfuegbar": ("verfügbar", "1F6F54", "E3F2EC"), "reserviert": ("reserviert", "8A6100", "FDF5DD"),
            "verkauft": ("verkauft", "9B2C2C", "FDE8E8"), "geloescht": ("offline", "5F6A63", "ECEEED")}


def _load_json(name, default):
    import json
    try:
        return json.load(open(os.path.join(ROOT, name), encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _csv(name):
    p = os.path.join(ROOT, name)
    return list(csv.DictReader(open(p, encoding="utf-8"), delimiter=";")) if os.path.exists(p) else []


def _watch_ids():
    p = os.path.join(ROOT, "watchlist.txt")
    ids = []
    for ln in (open(p, encoding="utf-8") if os.path.exists(p) else []):
        ln = ln.split("#")[0].strip()
        m = re.search(r"(\d{8,11})/?$", ln) or re.search(r"(\d{8,11})", ln)
        if m:
            ids.append(m.group(1))
    return list(dict.fromkeys(ids))


def _day(v):
    """willhaben-Zeit (2026-12-05T19:29:40+0100) oder Roboter-Zeit (2026-12-05 19:29) -> Datum; Händler-Fantasiedaten -> None."""
    if not v:
        return None
    for fmt, n in (("%Y-%m-%dT%H:%M:%S%z", 24), ("%Y-%m-%d %H:%M", 16)):
        try:
            d = datetime.strptime(v[:n], fmt)
            break
        except ValueError:
            d = None
    if not d or d.year > datetime.now().year + 2:
        return None
    if d.tzinfo:
        d = d.astimezone(VIE)
    return d.replace(tzinfo=None, hour=0, minute=0, second=0, microsecond=0)


def watch_items():
    st, log = _load_json(".watch_state.json", {}), {}
    for r in _csv("watchlist_log.csv"):
        log.setdefault(r["id"], []).append(r)
    cutoff = (datetime.now(VIE) - timedelta(hours=24)).strftime("%Y-%m-%d %H:%M")
    fresh = {k for k, rows in log.items() if any(r.get("änderung") in ("Status", "Preis") and r.get("zeit", "") >= cutoff for r in rows)}
    rank = {"verfuegbar": 0, "reserviert": 1, "verkauft": 2, "geloescht": 3}
    items = [(k, st[k]) for k in _watch_ids() if k in st]
    items.sort(key=lambda kv: (0 if kv[0] in fresh else 1, rank.get(kv[1].get("status"), 4), kv[1].get("ablauf") or "9999"))
    return items, log, fresh


def sheet_watch(ws):
    ws.title = "Watchlist"
    items, log, fresh = watch_items()
    n = {s_: sum(1 for _, v in items if v.get("status") == s_) for s_ in W_STATUS}
    _title(ws, "Meine Watchlist", f"{len(items)} Anzeigen · {n['verfuegbar']} verfügbar · {n['reserviert']} reserviert · "
                                  f"{n['verkauft']} verkauft · {n['geloescht']} offline · gelb = in den letzten 24 h geändert · "
                                  "geprüft 1× täglich (nur was noch online ist)")
    H = 4
    _head(ws, H, ["Foto", "Anzeige", "Preis", "Status", "Kategorie", "Läuft ab", "Online seit", "Beobachtet seit", "Laufleistung",
                  "Änderungen"], [19, 40, 10, 12, 26, 11, 11, 12, 13, 46])
    for i, (k, v) in enumerate(items):
        row, st = H + 1 + i, v.get("status")
        url = v.get("url") or f"https://www.willhaben.at/iad/object?adId={k}"
        title = (v.get("title") or "(nicht mehr abrufbar)").replace('"', "'")[:120]
        ch = [c for c in log.get(k, []) if c.get("änderung") != "neu überwacht"]
        vals = [None, f'=HYPERLINK("{url}","{title}")', v.get("price"), W_STATUS.get(st, (st or "?",))[0],
                v.get("kategorie") or "", _day(v.get("ablauf")), _day(v.get("online_seit")), _day(v.get("since")),
                v.get("mileage") or None,
                "\n".join(f"{c['zeit'][8:10]}.{c['zeit'][5:7]}. {c['änderung']}: {c['alt']} → {c['neu']}" for c in ch[-6:])]
        off = st in ("verkauft", "geloescht")
        for col, val in enumerate(vals, 1):
            cell = ws.cell(row, col, val)
            cell.font = _font(color=GREY if off else INK, size=9 if col in (5, 10) else 10)
            cell.alignment = Alignment(vertical="center", wrap_text=col in (2, 5, 10), horizontal="center" if col in (4, 6, 7, 8, 9) else None)
            cell.border = Border(bottom=LINE)
            if k in fresh:
                cell.fill = PatternFill("solid", fgColor="FFF4C2")
        ws.cell(row, 2).font = _font(bold=True, underline="single", color=GREY if off else GREEN)
        ws.cell(row, 3).number_format = '#,##0 "€"'
        for col in (6, 7, 8):
            ws.cell(row, col).number_format = "DD.MM.YYYY"
        ws.cell(row, 9).number_format = '#,##0 "km"'
        sty = W_STATUS.get(st)
        if sty:
            ws.cell(row, 4).font = _font(bold=True, color=sty[1])
            if k not in fresh:
                ws.cell(row, 4).fill = PatternFill("solid", fgColor=sty[2])
        ws.row_dimensions[row].height = 60
        im = _img(k, 100)
        if im:
            ws.add_image(im, f"A{row}")
    ws.auto_filter.ref = f"A{H}:J{H + len(items)}"
    ws.freeze_panes = f"C{H + 1}"


def sheet_defekt(ws, checked):
    ws.title = "Defekt & Unfall"
    rows = list(reversed(_csv("defekt_unfall.csv")))
    _title(ws, "Defekt- und Unfallräder", f"{len(rows)} gemeldet (jedes kam sofort als Push) · neueste zuerst · "
                                          "Bj aus der Prüfung, wenn bekannt")
    H = 4
    _head(ws, H, ["Gemeldet", "Anzeige", "Preis", "Bj", "km entfernt", "Laufleistung", "Ort", "Zustand"],
          [15, 52, 10, 7, 11, 13, 24, 14])
    for i, r in enumerate(rows):
        row, c = H + 1 + i, checked.get(r.get("id")) or {}
        y = (c.get("calc") or {}).get("year") or (c.get("vision") or {}).get("modelljahr")

        def num(x):
            try:
                return float(x) if x not in (None, "") else None
            except ValueError:
                return None
        vals = [r.get("erfasst"), f'=HYPERLINK("{r.get("link", "")}","{(r.get("titel") or "")[:90].replace(chr(34), "")}")',
                num(r.get("preis")), y, num(r.get("entfernung_km")), num(r.get("laufleistung_km")), r.get("ort"), r.get("zustand")]
        for col, val in enumerate(vals, 1):
            cell = ws.cell(row, col, val)
            cell.font = _font(color=GREEN if col == 2 else INK, underline="single" if col == 2 else None)
            cell.alignment = Alignment(vertical="center", horizontal="center" if col in (4, 5, 6) else None)
            cell.border = Border(bottom=LINE)
        ws.cell(row, 3).number_format = '#,##0 "€"'
        ws.cell(row, 5).number_format = "0"
        ws.cell(row, 6).number_format = '#,##0 "km"'
    ws.auto_filter.ref = f"A{H}:H{H + len(rows)}"
    ws.freeze_panes = f"A{H + 1}"


def sheet_out(ws, out):
    ws.title = "Aussortiert"
    _title(ws, "Geprüft, aber aussortiert", f"{len(out)} Räder · Grund in Spalte E")
    H = 4
    _head(ws, H, ["Geprüft", "Anzeige", "Preis", "km entfernt", "Grund", "Erkannt (Foto/Spezifikation)"], [16, 50, 10, 11, 34, 50])
    for i, r in enumerate(out):
        row = H + 1 + i
        v = r.get("vision") or {}
        seen = " ".join(str(x) for x in (v.get("marke"), v.get("modell"), v.get("modelljahr"), v.get("motor_hersteller")) if x)
        vals = [r.get("geprueft", "")[:16], f'=HYPERLINK("{r["url"]}","{r["title"][:90].replace(chr(34), "")}")',
                r.get("price"), r.get("entfernung_km"), r.get("grund"), seen]
        for col, val in enumerate(vals, 1):
            cell = ws.cell(row, col, val)
            cell.font = _font(color=GREEN if col == 2 else INK, underline="single" if col == 2 else None)
            cell.border = Border(bottom=LINE)
        ws.cell(row, 3).number_format = '#,##0 "€"'
    ws.auto_filter.ref = f"A{H}:F{H + len(out)}"
    ws.freeze_panes = f"A{H + 1}"


def sheet_tage(ws):
    """Hannes 20.12.: geprüfte Bikes pro Tag (aus data/tageszaehler.csv, nur abgeschlossene Tage)."""
    import tageszaehler
    today = datetime.now(VIE).strftime("%Y-%m-%d")
    rows = [r for r in tageszaehler.rows() if r.get("datum", "") < today][::-1]
    ws.title = "Tageszähler"
    _title(ws, "Geprüfte Bikes pro Tag", f"{len(rows)} Tage · jede Anzeige zählt pro Tag einmal · neuester Tag oben")
    H = 4
    heads = ["Datum", "Geprüft", "Bewertet", "Aussortiert", "Defekt", "Alarm", "Deal", "💡 Hinweis"]
    _head(ws, H, heads, [14, 10, 10, 12, 10, 9, 9, 11])
    for i, r in enumerate(rows):
        row = H + 1 + i
        vals = [r.get("datum")] + [int(r.get(k) or 0) for k in tageszaehler.HEADER[1:]]
        for col, v in enumerate(vals, 1):
            cell = ws.cell(row, col, v)
            cell.font = _font(bold=col == 2)
            cell.border = Border(bottom=LINE)
    ws.freeze_panes = f"A{H + 1}"


def sheet_meine(ws):
    """Hannes 18.12.: Resonanz der eigenen Anzeigen – je aktive Anzeige Kennzahlen, Tagesverlauf und Diagramm."""
    from openpyxl.chart import LineChart, Reference
    import meine
    ws.title = "Meine Anzeigen"
    by = meine.load_rows()
    _title(ws, "Meine Anzeigen – Resonanz", "Aufrufe und Merker je Tag (Stand ca. 18 Uhr) · Ereignisse: "
           "nach oben geschoben / verlängert / Preis / Status · Klick auf den Namen öffnet die Anzeige")
    row = 4
    act = sorted(((k, v) for k, v in by.items() if meine.is_active(v)), key=lambda kv: -(kv[1][-1]["aufrufe"] or 0))
    if not act:
        ws.cell(row, 2, "Noch keine aktiven Anzeigen erfasst.").font = _font(color=GREY)
        row += 2
    for ad_id, rows in act:
        cur = rows[-1]
        c = ws.cell(row, 2, cur["titel"])
        c.hyperlink = f"https://www.willhaben.at/iad/object?adId={ad_id}"
        c.font = _font(size=14, bold=True, color=GREEN, underline="single")
        rate = f"{100 * cur['gemerkt'] / cur['aufrufe']:.1f} %" if cur["aufrufe"] and cur["gemerkt"] is not None else "–"
        ws.cell(row + 1, 2, f"{cur['aufrufe']} Aufrufe · {cur['gemerkt']}× gemerkt · Merk-Quote {rate} · "
                            f"{cur['preis']} € · {cur['status']} · Start {cur['start'][:10]} · Ende {cur['ende'][:10]}"
                ).font = _font(color=GREY)
        top = row + 3
        _head(ws, top, ["Tag", "Aufrufe", "gemerkt", "Preis €", "Ereignis"], [12, 10, 10, 9, 34])
        evs = {}
        for w, lbl, _ in meine.events(rows):
            evs.setdefault(w[:10], []).append(lbl)
        d = meine.daily(rows)
        for i, (day, r) in enumerate(d, 1):
            vals = [f"{day[8:10]}.{day[5:7]}.", r["aufrufe"], r["gemerkt"], r["preis"], ", ".join(evs.get(day, []))]
            for j, v in enumerate(vals, 1):
                cell = ws.cell(top + i, j, v)
                cell.border = Border(bottom=LINE)
                if j == 5 and v:
                    cell.font = _font(bold=True, color="D9480F")
        last = top + len(d)
        ch = LineChart()
        ch.title, ch.height, ch.width = None, 7, 16
        ch.y_axis.title, ch.legend.position = "Aufrufe", "b"
        ch.add_data(Reference(ws, min_col=2, min_row=top, max_row=last), titles_from_data=True)
        ch.set_categories(Reference(ws, min_col=1, min_row=top + 1, max_row=last))
        ch2 = LineChart()
        ch2.add_data(Reference(ws, min_col=3, min_row=top, max_row=last), titles_from_data=True)
        for sr in ch.series + ch2.series:
            sr.smooth = False
        ch2.y_axis.axId, ch2.y_axis.title, ch2.y_axis.crosses = 200, "gemerkt", "max"
        ch += ch2
        ws.add_chart(ch, f"G{top}")
        row = max(last, row + 15) + 3
    done = [(k, v[-1]) for k, v in by.items() if not meine.is_active(v)]
    if done:
        ws.cell(row, 1, "Verkauft / beendet").font = _font(size=14, bold=True)
        _head(ws, row + 1, ["Start", "Aufrufe", "gemerkt", "Preis €", "Anzeige"], [12, 10, 10, 9, 34])
        for i, (ad_id, r) in enumerate(sorted(done, key=lambda x: -(x[1]["aufrufe"] or 0)), row + 2):
            for j, v in enumerate([r["start"][:10], r["aufrufe"], r["gemerkt"], r["preis"], r["titel"]], 1):
                ws.cell(i, j, v).border = Border(bottom=LINE)
            ws.cell(i, 5).hyperlink = f"https://www.willhaben.at/iad/object?adId={ad_id}"


def write(checked, now_txt, variant="A", path=None):
    TRACK.clear()
    TRACK.update(tracking.load() or {})
    rows = sorted(checked.values(), key=lambda r: r.get("geprueft", ""), reverse=True)
    rated = [r for r in rows if r.get("calc")]
    out = [r for r in rows if not r.get("calc")]
    if not path:
        # nur neu schreiben, wenn sich bewertete Räder geändert haben oder ein neuer Tag ist (Repo klein halten)
        import hashlib
        import json
        extra = [_load_json(".watch_state.json", {}), len(_csv("defekt_unfall.csv")), len(_csv("watchlist_log.csv")), _watch_ids(),
                 len(_csv("meine_anzeigen.csv")), len(_csv("tageszaehler.csv"))]
        key = hashlib.sha1(json.dumps([variant, now_txt[:10], STAND, TRACK, extra] + [(r["id"], r["verdict"], r["calc"].get("value"))
                                                                             for r in rated], default=str).encode()).hexdigest()
        stamp = os.path.join(ROOT, ".excel_stamp")
        target = os.path.join(ROOT, "BEWERTUNG.xlsx")
        if os.path.exists(target) and os.path.exists(stamp) and open(stamp).read().strip() == key:
            return
        open(stamp, "w").write(key)
    n = {k: sum(1 for r in rated if r["verdict"] == k) for k in VERDICT}
    sub = (f"Stand {now_txt} · {len(rated)} bewertet · {n['Alarm ≥35%']} Alarm · {n['Deal ≥25%']} Deals · "
           f"{n['Markt-Hinweis']} Hinweise · Klick auf den Namen öffnet die Anzeige · Rechenweg: Blatt 1")
    wb = Workbook()
    sheet_method(wb.active)
    VARIANTS[variant](wb.create_sheet(), rated, sub)
    if TRACK:
        sheet_tracking(wb.create_sheet(), checked)
    sheet_watch(wb.create_sheet())
    sheet_defekt(wb.create_sheet(), checked)
    sheet_out(wb.create_sheet(), out)
    sheet_meine(wb.create_sheet())
    try:
        sheet_tage(wb.create_sheet())
    except Exception as e:  # noqa: BLE001
        print("Blatt Tageszähler fehlgeschlagen:", e)
    wb.active = 1
    wb.save(path or os.path.join(ROOT, "BEWERTUNG.xlsx"))


if __name__ == "__main__":
    import json
    data = json.load(open(os.path.join(ROOT, "geprueft.json"), encoding="utf-8"))
    v = sys.argv[1] if len(sys.argv) > 1 else "A"
    write(data, "Vorschau", v, sys.argv[2] if len(sys.argv) > 2 else None)
