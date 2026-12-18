"""Identify an e-bike from its photos + spec lookup (Claude Haiku via the user's own API key).

Runs only when ANTHROPIC_API_KEY is set (GitHub secret). Uses a pay-per-use API key,
never a Claude subscription. Daily cap keeps the cost bounded.
"""
import json
import os
import re

MODEL = "claude-haiku-5-5"
MAX_IMAGES = 4

PROMPT = """Du bist ein E-Bike-Experte. Unten ist ein willhaben-Inserat mit Fotos.
Aufgabe:
1. Identifiziere Marke, Modell und Modelljahr aus den FOTOS (Rahmenschriftzug, Motorgehäuse, Display, Akku,
   Rahmenform, Farbe) und dem Text. Verlass dich nicht nur auf die Verkäuferangaben.
2. Bestimme den Motor/Antrieb. Wenn das Modell erkennbar ist, suche mit der Websuche die Herstellerspezifikation
   (max. 1 Suche) und nimm den Antrieb von dort. Bosch-Motoren erkennt man auf Fotos am Bosch-Logo am Motor,
   Intuvia/Kiox/Purion/Nyon-Display, PowerPack/PowerTube-Akku.
3. Neupreis (UVP) des Modells, falls in der Spezifikation/Suche gefunden.
4. Sichtbare Schäden auf den Fotos.
5. Laufleistung (Gesamt-km): vom Display-Foto (ODO/Gesamt) oder aus dem Text. Nicht die Reichweite!

Antworte am Ende NUR mit einem JSON-Block:
```json
{"marke": "...", "modell": "exakte Modellbezeichnung inkl. Variante/Ausstattung, z.B. Reaction Hybrid Pro 625", "modelljahr": 2021 oder null, "motor_hersteller": "Bosch|Shimano|Yamaha|Brose|Specialized|Bafang|Panasonic|andere|unbekannt",
 "bosch_linie": "Active Line|Active Line Plus|Performance Line|Performance Line CX|Performance Line SX|Cargo Line|null",
 "akku_wh": 500 oder null, "laufleistung_km": 5982 oder null, "uvp_eur": 3999 oder null, "schaeden": "kurz oder leer",
 "sicherheit": "hoch|mittel|niedrig", "quelle": "Foto|Spezifikation|Verkäufertext", "notiz": "1 Satz"}
```"""


def enabled():
    return bool(os.environ.get("ANTHROPIC_API_KEY"))


def _ad_content(ad):
    content = []
    for url in (ad.get("images") or [])[:MAX_IMAGES]:
        content.append({"type": "image", "source": {"type": "url", "url": url}})
    content.append({"type": "text", "text": f"Titel: {ad.get('title')}\nPreis: {ad.get('price')} €\n"
                                            f"Zustand: {ad.get('zustand')}\nBeschreibung:\n{(ad.get('description') or '')[:3000]}"})
    return content


def _ask(model, content, prompt, effort="low", searches=1, max_tokens=4000):
    """One request; on a bad image URL retry text-only once. Returns (text, usage) or (None, None)."""
    import anthropic  # installed in the workflow

    client = anthropic.Anthropic(max_retries=2, timeout=300)
    body = content[:-1] + [{"type": "text", "text": f"{prompt}\n\n{content[-1]['text']}"}]
    kw = dict(model=model, max_tokens=max_tokens, output_config={"effort": effort},
              tools=[{"type": "web_search_20250305", "name": "web_search", "max_uses": searches}])
    try:
        resp = client.messages.create(messages=[{"role": "user", "content": body}], **kw)
    except anthropic.BadRequestError as e:
        print(f"{model} bad request, retry without images:", e)
        try:
            resp = client.messages.create(messages=[{"role": "user", "content": [body[-1]]}], **kw)
        except anthropic.APIError as e2:
            print(f"{model} failed:", e2)
            return None, None
    except anthropic.APIError as e:
        print(f"{model} API error:", e)
        return None, None
    if resp.stop_reason == "refusal":
        return None, None
    return "".join(b.text for b in resp.content if getattr(b, "type", "") == "text"), resp.usage


def _json(text, key):
    if not text:
        return None
    m = re.search(r"```json\s*(\{.*?\})\s*```", text, re.S) or re.search(r"(\{.*\"" + key + r"\".*\})", text, re.S)
    if not m:
        print("no JSON in answer")
        return None
    try:
        return json.loads(m.group(1))
    except json.JSONDecodeError:
        print("bad JSON")
        return None


def analyze(ad, model=MODEL):
    """ad: dict from willhaben.detail(). Returns parsed dict or None."""
    if not enabled():
        return None
    text, u = _ask(model, _ad_content(ad), PROMPT)
    out = _json(text, "marke")
    if not out:
        return None
    out["_tokens"] = f"{u.input_tokens}/{u.output_tokens}"
    print(f"  vision[{model}]: {out.get('marke')} {out.get('modell')} {out.get('modelljahr')} "
          f"{out.get('motor_hersteller')} {out.get('bosch_linie')} ({out.get('sicherheit')}, {out['_tokens']} tok)")
    return out


JUDGE_MODEL = "claude-opus-5-5"
JUDGE_PROMPT = """Du bist Gutachter für gebrauchte E-Bikes. Zwei KI-Modelle (A und B) haben dasselbe willhaben-Inserat
ausgewertet (Fotos + Text, je max. 1 Websuche). Prüfe selbst anhand der Fotos, des Textes und bei Bedarf mit
max. 2 Websuchen, welches Ergebnis richtiger ist. Wichtig für den Preis sind vor allem: Marke/Modell, Modelljahr,
Motor (Hersteller + Linie), UVP, Laufleistung.

Ergebnis A:
{a}

Ergebnis B:
{b}

Antworte am Ende NUR mit einem JSON-Block:
```json
{{"felder": {{"modell": "A|B|beide|keiner", "modelljahr": "A|B|beide|keiner", "motor": "A|B|beide|keiner",
  "uvp": "A|B|beide|keiner", "laufleistung": "A|B|beide|keiner"}},
 "richtig": {{"modell": "...", "modelljahr": 2021 oder null, "motor": "...", "uvp_eur": 3999 oder null}},
 "sieger": "A|B|gleich", "preisrelevant": "ja|nein", "kommentar": "1-2 Sätze, was der Unterschied ist und ob er den Schätzwert ändert"}}
```"""


def judge(ad, a, b):
    """Opus compares two vision results (a = Haiku, b = Sonnet). Returns dict or None."""
    if not enabled():
        return None
    clean = lambda r: json.dumps({k: v for k, v in (r or {}).items() if not k.startswith("_")}, ensure_ascii=False)
    prompt = JUDGE_PROMPT.format(a=clean(a), b=clean(b))
    text, u = _ask(JUDGE_MODEL, _ad_content(ad), prompt, effort="medium", searches=2, max_tokens=8000)
    out = _json(text, "sieger")
    if out:
        out["_tokens"] = f"{u.input_tokens}/{u.output_tokens}"
    return out


ODO_PROMPT = """Schau dir die Fotos dieses E-Bike-Inserats an. Ist auf einem Foto ein Display/Tacho mit der
Gesamt-Kilometerleistung (ODO, Gesamt, Total) zu sehen? Lies den Wert ab. Nicht die Reichweite, nicht Tages-km (TRIP).
Wenn kein Foto es zeigt, nimm die Laufleistung aus dem Text, sonst null.
Antworte NUR mit JSON: {"laufleistung_km": 1234 oder null, "quelle": "Foto|Text|keine", "foto_nr": 1 oder null}"""


def read_odometer(ad, max_images=10):
    """Cheap pass: only the odometer reading, no web search."""
    if not enabled():
        return None
    import anthropic
    client = anthropic.Anthropic(max_retries=2, timeout=120)
    content = [{"type": "image", "source": {"type": "url", "url": u}} for u in (ad.get("images") or [])[:max_images]]
    content.append({"type": "text", "text": f"{ODO_PROMPT}\n\nTitel: {ad.get('title')}\nBeschreibung:\n{(ad.get('description') or '')[:2000]}"})
    try:
        resp = client.messages.create(model=MODEL, max_tokens=300, output_config={"effort": "low"},
                                      messages=[{"role": "user", "content": content}])
    except anthropic.APIError as e:
        print("odo error", ad.get("id"), e)
        return None
    txt = "".join(getattr(b, "text", "") for b in resp.content)
    m = re.search(r"\{.*\}", txt, re.S)
    try:
        return json.loads(m.group(0)) if m else None
    except ValueError:
        return None
