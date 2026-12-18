# Willhaben E-Bike Roboter 🚲

Läuft komplett in der Cloud (GitHub Actions), der Laptop kann aus sein. Home Assistant startet die Suche alle 30 Minuten
(GitHub-Zeitplan stündlich als Reserve).

**Was er macht**
- Alle 30 Min: neue E-Bikes auf willhaben, nur Privatverkäufer, bis 1.500 €, max. 170 km um 4493 Wolfern.
  - Defekt / Unfall / Bastler → `data/defekt_unfall.csv` + sofort Push
  - Bosch-, Brose- oder Specialized-Motor, ab Modelljahr 2018 → Wert schätzen
    - ≥25 % unter Wert (Deal) → sofort Push + automatisch auf die Watchlist
    - ≥35 % unter Wert (Alarm) → sofort 🔥 Push
- 1× täglich ab 18 Uhr: Merkliste übernehmen, Watchlist prüfen (nur was noch online ist), bewertete Räder beobachten
  (Tracking), danach **ein** Abend-Push mit 💡-Hinweisen, Watchlist-Änderungen, „läuft morgen ab“ und neuen Merkliste-Rädern.

**Bericht**: eine Datei, `data/BEWERTUNG.xlsx` (Vorgehensweise, Bewertung, Tracking, Watchlist, Defekt & Unfall, Aussortiert).
Jeden Abend auch im Drive-Ordner „Willhaben E-Bike Check“.

**Anzeige auf die Watchlist setzen**
- In der ntfy-App den willhaben-Link an das Thema `wh-ebike-zzee721a6z-add` senden, oder
- `data/watchlist.txt` auf GitHub bearbeiten (eine Zeile pro Link).

Der Roboter liest nur öffentliche Seiten als Gast (Login nur für die eigene Merkliste). Er kauft nichts und kontaktiert niemanden.
