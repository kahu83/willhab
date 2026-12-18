"""Eigene willhaben-Anzeigen von Hannes: Resonanz (Aufrufe, Merker, Hochschieben).

  python bot/meine.py explore   # Struktur der Seiten ins Log (Texte geschwärzt, Repo ist öffentlich)

Braucht WH_COOKIE (gleicher Login wie die Merkliste). Liest nur.
"""
import json
import os
import re
import sys
import urllib.request

sys.path.insert(0, os.path.dirname(__file__))
import willhaben as wh  # noqa: E402

CANDIDATES = ["/iad/myprofile/myadverts", "/iad/myprofile/adverts", "/iad/myprofile/myads",
              "/iad/myprofile/meine-anzeigen", "/iad/myprofile"]


def cookie():
    c = os.environ.get("WH_COOKIE", "").strip()
    return c[7:].strip() if c.lower().startswith("cookie:") else c


def fetch(path, accept="text/html"):
    req = urllib.request.Request(wh.BASE + path if path.startswith("/") else path, headers={
        "User-Agent": wh.UA, "Accept-Language": "de-AT,de", "Cookie": cookie(), "Accept": accept})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.status, r.geturl(), r.read().decode("utf-8", "replace")


def shape(o, depth=0, maxd=9):
    """Struktur ohne Texte: Strings -> 'str(len)', Zahlen bleiben (nur Zählwerte/IDs)."""
    if depth > maxd:
        return "…"
    if isinstance(o, dict):
        return {k: shape(v, depth + 1, maxd) for k, v in list(o.items())[:60]}
    if isinstance(o, list):
        return [shape(o[0], depth + 1, maxd), f"... {len(o)} items"] if o else []
    if isinstance(o, str):
        if re.fullmatch(r"\d{4}-\d\d-\d\dT[\d:.]+Z?|\d{4}-\d\d-\d\d", o):
            return "date"
        return f"str({len(o)})"
    return o


INTEREST = re.compile(r"view|visit|watch|count|bump|push|statist|merk|aufruf|click|favo|saved|impress|top|upsell|"
                      r"product|refresh|renew|hochsch", re.I)


def interesting(o, path=""):
    out = []
    if isinstance(o, dict):
        for k, v in o.items():
            p = f"{path}.{k}"
            if INTEREST.search(k) and not isinstance(v, (dict, list)):
                out.append((p, v if isinstance(v, (int, float, bool)) or v is None else shape(v)))
            out += interesting(v, p)
    elif isinstance(o, list):
        for i, v in enumerate(o[:3]):
            out += interesting(v, f"{path}[{i}]")
    return out


def explore():
    if not cookie():
        print("WH_COOKIE fehlt")
        return
    for p in CANDIDATES:
        try:
            st, final, html = fetch(p)
        except Exception as e:
            print(f"{p}: Fehler {e}")
            continue
        nd = wh._next_data(html)
        print(f"\n=== {p} -> {st} {final.replace(wh.BASE, '')} next_data={'ja' if nd else 'nein'} len={len(html)}")
        if not nd:
            continue
        pp = nd.get("props", {}).get("pageProps", {})
        print("pageProps-Struktur:", json.dumps(shape(pp, maxd=7), ensure_ascii=False)[:6000])
        for k, v in interesting(pp)[:80]:
            print("  *", k, "=", v)
        ual = pp.get("initialUserAdsList") or {}
        for v in ual.get("verticalList") or []:
            ads = v.get("advertDetails") or []
            print(f"vertical {v.get('verticalId')}: {len(ads)} Anzeigen")
            if ads:
                print("Anzeige-Struktur:", json.dumps(shape(ads[0], maxd=6), ensure_ascii=False)[:5000])
                for a in ads[:3]:
                    print("  Attribute:", [(x.get("name"), x.get("values") if re.fullmatch(r"[\d.,-]*", "".join(x.get("values") or [])) else "…")
                                           for x in (a.get("attributes") or {}).get("attribute", [])])
        print("Scripts:", sorted(set(re.findall(r'src="([^"]+\.js)"', html)))[:60])
        apis = sorted(set(re.findall(r'"(/(?:webapi|restapi|iad)/[^"?]{3,80})', html)))
        print("API-Pfade in der Seite:", apis[:40])


if __name__ == "__main__":
    {"explore": explore}[sys.argv[1] if len(sys.argv) > 1 else "explore"]()
