"""Eigene willhaben-Anzeigen von Hannes: Resonanz (Aufrufe, Merker, Hochschieben/Neustart).

  python bot/meine.py collect   # Stand aller eigenen Anzeigen erfassen + Diagramm-Seite schreiben
  python bot/meine.py html      # nur Diagramm-Seite neu schreiben
  python bot/meine.py explore   # Struktur der Seiten ins Log (Texte geschwärzt, Repo ist öffentlich)

Braucht WH_COOKIE (gleicher Login wie die Merkliste). Liest nur, ändert nichts an den Anzeigen.
Quelle: /iad/myprofile/myadverts -> __NEXT_DATA__ initialUserAdsList.verticalList[].advertDetails[]
(Attribute PAGEVIEWS = Aufrufe, SEEN_BY_USER_FOLDER_MEMBERS = gemerkt; startDate/endDate).
"""
import csv
import html as H
import json
import os
import re
import sys
import urllib.parse
import urllib.request
from datetime import datetime
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(__file__))
import willhaben as wh  # noqa: E402

ROOT = os.path.join(os.path.dirname(__file__), "..", "data")
CSV_PATH = os.path.join(ROOT, "meine_anzeigen.csv")
HTML_PATH = os.path.join(ROOT, "MEINE_ANZEIGEN.html")
HEADER = ["zeit", "id", "titel", "preis", "aufrufe", "gemerkt", "start", "ende", "status"]
VIE = ZoneInfo("Europe/Vienna")
MYADS = "/iad/myprofile/myadverts"
PREVIEW = "https://htmlpreview.github.io/?https://github.com/kahu83/willhab/blob/main/data/MEINE_ANZEIGEN.html"


def cookie():
    c = os.environ.get("WH_COOKIE", "").strip()
    return c[7:].strip() if c.lower().startswith("cookie:") else c


def fetch(path):
    url = path if path.startswith("http") else wh.BASE + path
    req = urllib.request.Request(url, headers={
        "User-Agent": wh.UA, "Accept-Language": "de-AT,de", "Cookie": cookie()})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.geturl(), r.read().decode("utf-8", "replace")


def _user_ads(html):
    nd = wh._next_data(html)
    if not nd:
        return None
    return (nd.get("props", {}).get("pageProps", {}) or {}).get("initialUserAdsList")


def fetch_own_ads():
    """Alle eigenen Anzeigen (folgt den Seiten-Links). None = nicht eingeloggt."""
    todo, seen_pages, ads = [MYADS], set(), {}
    while todo and len(seen_pages) < 15:
        p = todo.pop(0)
        if p in seen_pages:
            continue
        seen_pages.add(p)
        final, html = fetch(p)
        if "/login" in final:
            return None
        ual = _user_ads(html)
        if ual is None:
            if p == MYADS:
                return None
            continue
        for v in ual.get("verticalList") or []:
            for a in v.get("advertDetails") or []:
                ads[str(a.get("id"))] = a
        for link in (ual.get("pagingLinksList") or {}).get("contextLink") or []:
            rel = link.get("relativePath") or link.get("uri") or ""
            if rel and "myadverts" in rel:
                rel = urllib.parse.urlsplit(rel)
                path = rel.path + ("?" + rel.query if rel.query else "")
                if path not in seen_pages:
                    todo.append(path)
    return ads


def _num(v):
    try:
        return int(float(str(v).replace(",", ".")))
    except (TypeError, ValueError):
        return None


def row_for(a, t):
    at = wh._attrs(a)
    return {"zeit": t, "id": str(a.get("id")), "titel": (a.get("description") or "")[:90],
            "preis": _num(at.get("PRICE")), "aufrufe": _num(at.get("PAGEVIEWS")),
            "gemerkt": _num(at.get("SEEN_BY_USER_FOLDER_MEMBERS")),
            "start": (a.get("startDate") or "")[:19], "ende": (a.get("endDate") or "")[:19],
            "status": ((a.get("advertStatus") or {}).get("description") or "")}


def collect():
    if not cookie():
        print("WH_COOKIE fehlt: eigene Anzeigen werden nicht gelesen")
        return
    try:
        ads = fetch_own_ads()
    except Exception as e:
        print("Eigene Anzeigen nicht erreichbar:", e)
        return
    if ads is None:
        print("Eigene Anzeigen: nicht eingeloggt")
        return
    t = datetime.now(VIE).strftime("%Y-%m-%d %H:%M")
    new = not os.path.exists(CSV_PATH)
    os.makedirs(ROOT, exist_ok=True)
    with open(CSV_PATH, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, HEADER, delimiter=";")
        if new:
            w.writeheader()
        for a in ads.values():
            w.writerow(row_for(a, t))
    print(f"Eigene Anzeigen: {len(ads)} erfasst")
    write_html()
    return digest_lines()


def is_active(rows):
    return not re.search(r"verkauft|passiv|gelöscht|abgelaufen", rows[-1]["status"] + rows[-1]["titel"], re.I)


def daily(rows):
    """Letzter Stand je Tag: [(tag, row)]"""
    last = {}
    for r in rows:
        last[r["zeit"][:10]] = r
    return sorted(last.items())


def digest_lines():
    """Für den Abend-Push: je aktive Anzeige Aufrufe/Merker (+Zuwachs zum Vortag) und neue Ereignisse heute."""
    out = []
    today = datetime.now(VIE).strftime("%Y-%m-%d")
    for ad_id, rows in load_rows().items():
        if not is_active(rows) or rows[-1]["zeit"][:10] != today:
            continue
        d = daily(rows)
        cur = d[-1][1]
        prev = d[-2][1] if len(d) > 1 else None
        def delta(k):
            if prev is None or cur[k] is None or prev[k] is None:
                return ""
            return f" ({cur[k] - prev[k]:+d})"
        name = re.sub(r"\s*[|(].*", "", cur["titel"])[:40]
        line = f"{name}: {cur['aufrufe']} Aufrufe{delta('aufrufe')}, {cur['gemerkt']}× gemerkt{delta('gemerkt')}"
        ev = [lbl for w, lbl, _ in events(rows) if w[:10] == today]
        if ev:
            line += " · " + ", ".join(ev)
        out.append((line, f"{wh.BASE}/iad/object?adId={ad_id}"))
    return out


def load_rows():
    if not os.path.exists(CSV_PATH):
        return {}
    by = {}
    for r in csv.DictReader(open(CSV_PATH, encoding="utf-8"), delimiter=";"):
        for k in ("preis", "aufrufe", "gemerkt"):
            r[k] = _num(r.get(k))
        by.setdefault(r["id"], []).append(r)
    for v in by.values():
        v.sort(key=lambda r: r["zeit"])
    return by


def events(rows):
    """Ereignisse: Hochschieben/Neustart (Startdatum springt), Verlängerung, Preis-, Statuswechsel."""
    ev = []
    for prev, cur in zip(rows, rows[1:]):
        if cur["start"] and prev["start"] and cur["start"] > prev["start"]:
            ev.append((cur["zeit"], "nach oben geschoben / neu gestartet", "#d9480f"))
        elif cur["ende"] and prev["ende"] and cur["ende"] > prev["ende"]:
            ev.append((cur["zeit"], "verlängert", "#7048e8"))
        if cur["preis"] is not None and prev["preis"] is not None and cur["preis"] != prev["preis"]:
            ev.append((cur["zeit"], f"Preis {prev['preis']} → {cur['preis']} €", "#1971c2"))
        if cur["status"] != prev["status"]:
            ev.append((cur["zeit"], f"Status: {cur['status']}", "#495057"))
    return ev


def _ts(s):
    return datetime.strptime(s[:16], "%Y-%m-%d %H:%M").timestamp()


def svg_chart(rows, ev, w=720, h=256):
    pts = [r for r in rows if r["aufrufe"] is not None]
    if not pts:
        return "<p>Noch keine Daten.</p>"
    L, R, T, B = 48, 48, 16, 46
    t0, t1 = _ts(pts[0]["zeit"]), _ts(pts[-1]["zeit"])
    if t1 - t0 < 3600:
        t0 -= 43200
        t1 += 43200
    vmax = max(r["aufrufe"] for r in pts) or 1
    mmax = max((r["gemerkt"] or 0) for r in pts) or 1
    vmax, mmax = vmax * 1.1, max(mmax * 1.25, 5)
    x = lambda s: L + (_ts(s) - t0) / (t1 - t0) * (w - L - R)  # noqa: E731
    yv = lambda v: T + (1 - v / vmax) * (h - T - B)  # noqa: E731
    ym = lambda v: T + (1 - v / mmax) * (h - T - B)  # noqa: E731
    o = [f'<svg viewBox="0 0 {w} {h}" width="100%" style="max-width:{w}px;font:11px system-ui,sans-serif">']
    for i in range(5):  # Gitter + Achsen
        yy = T + i * (h - T - B) / 4
        o.append(f'<line x1="{L}" x2="{w-R}" y1="{yy:.1f}" y2="{yy:.1f}" stroke="#e9ecef"/>')
        o.append(f'<text x="{L-6}" y="{yy+4:.1f}" text-anchor="end" fill="#2b8a3e">{vmax*(1-i/4):.0f}</text>')
        o.append(f'<text x="{w-R+6}" y="{yy+4:.1f}" fill="#e67700">{mmax*(1-i/4):.0f}</text>')
    days = sorted({r["zeit"][:10] for r in pts})
    step = max(1, len(days) // 8)
    for d in days[::step]:
        xx = x(d + " 12:00") if len(days) > 1 else (L + w - R) / 2
        o.append(f'<text x="{xx:.1f}" y="{h-B+16}" text-anchor="middle" fill="#868e96">{d[8:10]}.{d[5:7]}.</text>')
    for when, label, col in ev:
        xx = x(when)
        o.append(f'<line x1="{xx:.1f}" x2="{xx:.1f}" y1="{T}" y2="{h-B}" stroke="{col}" stroke-dasharray="4 3">'
                 f'<title>{H.escape(when)}: {H.escape(label)}</title></line>')
        o.append(f'<circle cx="{xx:.1f}" cy="{T+4}" r="4" fill="{col}"><title>{H.escape(label)}</title></circle>')
    line = " ".join(f"{x(r['zeit']):.1f},{yv(r['aufrufe']):.1f}" for r in pts)
    o.append(f'<polyline points="{line}" fill="none" stroke="#2b8a3e" stroke-width="2.5"/>')
    mp = [r for r in pts if r["gemerkt"] is not None]
    if mp:
        line = " ".join(f"{x(r['zeit']):.1f},{ym(r['gemerkt']):.1f}" for r in mp)
        o.append(f'<polyline points="{line}" fill="none" stroke="#e67700" stroke-width="2" stroke-dasharray="1 0"/>')
    for r in mp:
        o.append(f'<circle cx="{x(r["zeit"]):.1f}" cy="{ym(r["gemerkt"]):.1f}" r="2.5" fill="#e67700"/>')
    for r in pts:
        o.append(f'<circle cx="{x(r["zeit"]):.1f}" cy="{yv(r["aufrufe"]):.1f}" r="2.5" fill="#2b8a3e">'
                 f'<title>{r["zeit"]}: {r["aufrufe"]} Aufrufe, {r["gemerkt"]} gemerkt</title></circle>')
    o.append(f'<text x="{L}" y="{h-1}" fill="#2b8a3e">— Aufrufe (links)</text>'
             f'<text x="{L+120}" y="{h-1}" fill="#e67700">— gemerkt (rechts)</text>'
             f'<text x="{L+250}" y="{h-1}" fill="#d9480f">┆ hochgeschoben</text>')
    o.append("</svg>")
    return "".join(o)


def _per_day(rows, key):
    """Zuwachs seit dem Vortag (letzter Wert je Tag)."""
    last = {}
    for r in rows:
        if r[key] is not None:
            last[r["zeit"][:10]] = r[key]
    ds = sorted(last)
    return [(d, last[d] - last[p]) for p, d in zip(ds, ds[1:])]


def write_html():
    by = load_rows()
    now = datetime.now(VIE).strftime("%d.%m.%Y %H:%M")
    cards = []
    active = is_active
    order = sorted(by.items(), key=lambda kv: (active(kv[1]), kv[1][-1]["zeit"], kv[1][-1]["aufrufe"] or 0), reverse=True)
    done_rows = []
    latest_time = max((v[-1]["zeit"] for v in by.values()), default="")
    for ad_id, rows in order:
        cur, first = rows[-1], rows[0]
        if not active(rows):
            done_rows.append(f'<tr><td><a href="{wh.BASE}/iad/object?adId={ad_id}">{H.escape(cur["titel"])}</a></td>'
                             f'<td>{H.escape(cur["status"])}</td><td>{cur["aufrufe"] if cur["aufrufe"] is not None else "–"}</td>'
                             f'<td>{cur["gemerkt"] if cur["gemerkt"] is not None else "–"}</td><td>{cur["start"][:10]}</td></tr>')
            continue
        ev = events(rows)
        gone = cur["zeit"] < latest_time
        pd = _per_day(rows, "aufrufe")
        last7 = sum(v for _, v in pd[-7:])
        try:
            age = (datetime.now() - datetime.fromisoformat(cur["start"][:19])).days if cur["start"] else None
        except ValueError:
            age = None
        stats = [("Aufrufe", cur["aufrufe"]), ("gemerkt", cur["gemerkt"]),
                 ("Aufrufe letzte 7 Tage", last7 if pd else "ab morgen"),
                 ("Ø Aufrufe/Tag", f"{cur['aufrufe']/max(age,1):.1f}" if age is not None and cur["aufrufe"] is not None else "–"),
                 ("Merk-Quote", f"{100*cur['gemerkt']/cur['aufrufe']:.1f} %" if cur["aufrufe"] and cur["gemerkt"] is not None else "–"),
                 ("Preis", f"{cur['preis']} €" if cur["preis"] is not None else "–"),
                 ("online seit", f"{age} Tagen" if age is not None else "–")]
        tiles = "".join(f'<div class="t"><b>{H.escape(str(v))}</b><span>{H.escape(k)}</span></div>' for k, v in stats)
        evl = "".join(f'<li><span style="color:{c}">●</span> {H.escape(w[8:10]+"."+w[5:7]+". "+w[11:16])}: {H.escape(lbl)}</li>'
                      for w, lbl, c in reversed(ev)) or "<li>noch keine (nach oben geschoben, Preis, Status)</li>"
        cards.append(
            f'<section class="c{" gone" if gone else ""}"><h2><a href="{wh.BASE}/iad/object?adId={ad_id}">{H.escape(cur["titel"])}</a></h2>'
            f'<div class="sub">{H.escape(cur["status"])}{" · nicht mehr in „Meine Anzeigen“" if gone else ""} · erfasst seit {first["zeit"][:10]}'
            f' · Start {cur["start"][:10]} · Ende {cur["ende"][:10]}</div>'
            f'<div class="tiles">{tiles}</div>{svg_chart(rows, ev)}<ul class="ev">{evl}</ul></section>')
    page = f"""<!doctype html><html lang="de"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Meine Anzeigen – Resonanz</title><style>
body{{font:15px/1.45 system-ui,-apple-system,Segoe UI,sans-serif;color:#212529;background:#f8f9fa;margin:0;padding:16px}}
main{{max-width:780px;margin:auto}}h1{{font-size:24px;margin:8px 0 2px}}.lead{{color:#495057;margin:0 0 16px}}
.c{{background:#fff;border-radius:12px;box-shadow:0 1px 3px #0002;padding:16px 18px;margin:0 0 18px}}.gone{{opacity:.6}}
h2{{font-size:18px;margin:0}}h2 a{{color:#1c7ed6;text-decoration:none}}.sub{{color:#868e96;font-size:13px;margin:2px 0 10px}}
.tiles{{display:grid;grid-template-columns:repeat(auto-fill,minmax(110px,1fr));gap:8px;margin-bottom:8px}}
.t{{background:#f1f3f5;border-radius:8px;padding:8px}}.t b{{display:block;font-size:20px}}.t span{{font-size:12px;color:#495057}}
table{{width:100%;border-collapse:collapse;font-size:13px;margin-top:8px}}td,th{{text-align:left;padding:5px 6px;border-bottom:1px solid #f1f3f5}}td a{{color:#1c7ed6;text-decoration:none}}
.ev{{font-size:13px;color:#495057;padding-left:18px;margin:6px 0 0}}</style></head><body><main>
<h1>&#128200; Meine Anzeigen – Resonanz</h1><p class="lead">Aufrufe, Merker und Hochschieben pro Anzeige · Stand {now} · wird täglich um ca. 18 Uhr ergänzt</p>
{''.join(cards) or '<p>Noch keine aktiven Anzeigen.</p>'}
{('<section class="c"><h2>Verkauft / beendet</h2><table><tr><th>Anzeige</th><th>Status</th><th>Aufrufe</th><th>gemerkt</th><th>Start</th></tr>' + ''.join(done_rows) + '</table></section>') if done_rows else ''}
</main></body></html>"""
    with open(HTML_PATH, "w", encoding="utf-8") as f:
        f.write(page.encode("ascii", "xmlcharrefreplace").decode())


def shape(o, depth=0, maxd=9):
    if depth > maxd:
        return "…"
    if isinstance(o, dict):
        return {k: shape(v, depth + 1, maxd) for k, v in list(o.items())[:60]}
    if isinstance(o, list):
        return [shape(o[0], depth + 1, maxd), f"... {len(o)} items"] if o else []
    if isinstance(o, str):
        return f"str({len(o)})"
    return o


def explore():
    final, html = fetch(MYADS)
    ual = _user_ads(html) or {}
    print(final.replace(wh.BASE, ""), "| total:", ual.get("totalNumberOfAdvertDetails"))
    print("paging:", json.dumps(shape(ual.get("pagingLinksList")), ensure_ascii=False)[:1500])
    for v in ual.get("verticalList") or []:
        for a in (v.get("advertDetails") or [])[:1]:
            print(json.dumps(shape(a, maxd=6), ensure_ascii=False)[:4000])


if __name__ == "__main__":
    {"collect": collect, "html": write_html, "explore": explore}[sys.argv[1] if len(sys.argv) > 1 else "collect"]()
