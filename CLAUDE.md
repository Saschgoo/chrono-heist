# CLAUDE.md — Chrono Heist (v2.3)

Dieses Dokument fasst die Architektur, Pflicht-Tests und harten Invarianten zusammen, damit Änderungen an **Chrono Heist** fehlerfrei bleiben. Sprache der App & Kommunikation: **Deutsch**.

## Projektübersicht & Dateien
- `index.html` — Gesamtes Spiel als Single-File-Web-App (offline-first, 0 externe CDNs/Bibliotheken):
  - `<script id="sim">`: Pure deterministische 60-Hz-Logik (`Sim`, `LEVELS[0..17]`, `DAILY_LEVELS[0..6]`, `Bot`, `findPath`, `runPlan`).
  - Zweiter `<script>`-Block: Canvas-Renderer, Web-Audio-Synth, Stick/D-Pad-Steuerung, Einsteiger-Modus (`rookie()`, `#coach`), Anleitung auf Wunsch (`#tutModal`), Heist-Serie (`save.heat`), Tages-Tresor (`#vaultModal`: Slot, 3×2-Memory, 3 Quests, 4 Taktik-Gadgets), Tresor-Editor (Codec v1/v2), Bestzeit-Geist, 8 Trophäen, Live-Replay-Links (`#r=…` / `#watchBar`).
- `sw.js` — Offline-Service-Worker (`CACHE = 'chrono-heist-v9'`).
- `manifest.webmanifest` & `icons/` — PWA-Manifest (getrennte `any` & `maskable` Icons) + SVG/PNG-Icons.
- `scripts/sync_www.py` — Kopiert ausschließlich Produktions-Assets (`index.html`, `sw.js`, `manifest.webmanifest`, `icons/`) nach `www/` (in `.gitignore`).
- `capacitor.config.json` — `"webDir": "www"` (niemals auf `"."` zurücksetzen!).
- `tests/` — `test.html` (Logik & Beweiser), `personas.html` (KI-Personas & Regressionen), `ui.html` (UI-Bot für alle 25 Level), `run_all.py` (vollautomatischer Headless-Chrome-E2E-Runner).
- `.github/workflows/deploy.yml` — Baut `www/` per `sync_www.py` und veröffentlicht es auf GitHub Pages (Push auf `main`/`master`).
- `README.md` — Start, Test, Live-Schaltung, Capacitor.
- `GDD-v2.md` — Aktuelles Game-Design-Dokument (Stand v2.3).

## Pflicht-Test-Gate
Vor jedem Commit / Release **muss** der komplette Suite-Lauf grün sein:
```powershell
python -u tests/run_all.py
```
Erwartung: Exit-Code `0`, `0` JS-Exceptions, `0` Console-Errors über Statik, `test.html`, `personas.html`, alle 25 `ui.html`-Level (`7/7` Sterne + Gold), `390×844` & `360×640` Ergonomie, Desktop-D-Pad (`1024×768`), Einstieg/Game-Feel/Serie (`job_flow`, auch mit `prefers-reduced-motion`) sowie Slot/Memory/Replay-E2E.

Lokal starten (PowerShell):
```powershell
python -m http.server 8123 --bind 127.0.0.1
```

## Harte Invarianten & Tabus
1. **`<script id="sim">` bleibt 100 % pur:** Kein DOM, kein `Math.random()`, keine Uhrzeit (`Date`/`performance.now`), kein ES `import`/`export`. `tests/test.html` und `tests/personas.html` laden diesen Block per `DOMParser` + `new Function(...)`.
2. **Test-Hook-Zeile niemals verändern:** Die exakte Zeichenkette `menu();requestAnimationFrame(t` in `index.html` wird von `tests/ui.html` per String-Replace eingehakt.
3. **Solver-Grenzen in `tests/test.html`:** `soloPossible()` und `duoPossible()` tracken max. **1 `hold > 0`-Gerät** und max. **3 Zeit-Zellen (`+`)** pro Level; `duoPossible()` ignoriert Drohnen. Neue Level innerhalb dieser Grenzen halten oder den Beweiser gleichzeitig erweitern.
4. **Feste Level-Indizes:** `tests/test.html` (`LEVELS[0,1,5,8,12]` inkl. 13-Zeichen-Patch für `LEVELS[8]`), `tests/personas.html` und `index.html` (`li === 1` L2-Rewind-Puls) verweisen auf feste Indizes. Neue Kampagnen-Level nur hinten anhängen. **Index ≠ Levelnummer:** Die Spielreihenfolge steht in `CHAPTERS[].idxs` (→ `ORDER`), angezeigt wird `lvNo(i)`, weiter geht es mit `nextLv(i)`. Spielstände, Replays und Tests nutzen immer den Index; die Flow-Level sind Index 15–17 (im Spiel Level 6, 10, 16).
5. **Teleporter-Regel in `sol`:** Niemals eine Teleporter-Kachel (`1` oder `2`) direkt als Wegpunkt in `sol` eintragen (der Spieler warpt bei `< 18 px` weg, bevor `Bot` `< 3 px` erreicht). Immer einen Zielpunkt *hinter* dem Teleporter angeben.
6. **Fairness-Regel für Gadgets:** `pure = !runUsedGadget` (pro Klon via `usedGadget` gespeichert). Mit Gadget ist ein Level schaffbar (Sterne 1 & 2), aber **3. Stern (Par), Blitz-Coup (`⚡`) und Bestzeit/Ghost** bleiben reinen Läufen vorbehalten.
7. **Sicherheit & Offline-First:** Kein `eval()`, keine externen Font-CDNs, keine `innerHTML`-Zuweisungen mit User-Input (Codecs `decodeLevelCode` v1/v2 & `decodeReplayCode` r1 strikt validiert).
8. **PWA & Mobile:** Bei Asset-Änderungen `CACHE` in `sw.js` erhöhen. Vor `npx cap sync` immer `python scripts/sync_www.py` laufen lassen. Alle Touch-Targets `>= 44 px`, `prefers-reduced-motion` (`calm`) respektieren.

## Wichtige Detail-Verträge
- `spinSlot()` nutzt `pendingSlotPrize` + `flushSlotPrize()` in `clearSlotTimers()` → 0 Token-Verlust beim Schließen mitten im Dreh.
- `flipMemCard()` nutzt `memMismatch` + `resolveMemMismatch()` in `clearMemTimer()` → keine eingefrorenen Karten beim Schließen.
- `resize()` reserviert `thumbZone` auch auf Desktop/Tablet (`W > 520`), sobald `save.ctrl === 'dpad'`.
- `resize()` rückt die Karte bei vorhandenen Gadgets so weit nach unten, dass `#gadgetBar` höchstens die obere Mauerreihe verdeckt.
- `body.dpad-on #toast` verschiebt Toasts über das Steuerkreuz.
- `draw()` trennt Teleporter-Sprünge (`> T * 1.5`) sowohl in `tracePts` als auch in der Klon-Vorschau (`drawSeg`).

- **Einsteiger-Modus:** Solange `rookie()` gilt (Level 2 nie gewonnen, kein Tages-Coup), zeigt das Menü nur `#startBtn`. Quests, Trophäen und Serie melden sich erst danach. `#coach` darf das Portal nie verdecken.
- **Heist-Serie (`updateHeat`):** zählt nur Siege mit `m===7` (3 Sterne in einem Lauf, also `pure`), jedes Level einmal pro Tag. Scheitern kostet nie etwas; nach einem unsauberen Sieg ist die Serie `risk` und im selben Level rettbar. Bonus-Token: 3, 6, 10, dann alle 5.
- **Tageswechsel:** `rollHeat()` leert die Tagesliste und hebt ein Wackeln wegen des gestrigen Tages-Coups auf. Die Tagesserie rechnet ab dem Tag des Coups (`dayBefore(dk)`), nicht ab der Uhr. Tages-Replays anderer Tage starten als Training (`loadCustom`) und zählen nie als heutiger Coup.
- **Vorschau-Läufe:** Ist `sim.pl.gone`, darf keine Drohne den Spieler erwischen, und jede `while(tmp.tick<…)`-Schleife braucht `&&!tmp.over`, sonst friert die Seite ein.
- **Sieges-Ablauf:** `won` (Portal-Zeitlupe, `wonT`) → nach 820 ms `result` → Sterne und Töne gestaffelt über `--d` / `resTimers`. Alle Timer gehören in `resTimers` und werden in `clearResTimers()` gelöscht. Die Klasse `#goldBadge.on` muss sofort stehen (`tests/ui.html` liest sie).
- **Juice ist reine Anzeige:** `punch`, `motes`, `spawn`, `glowG`, `wonT` ändern nie `Sim`. Bei `calm` bleiben Kamerastoß, Funkenspur und Klon-Versatz aus.
- **Neustart:** `rewind(next, quick)` braucht 15 Ticks (Fehlversuch) bzw. 30 (Klon); eine neue Eingabe springt per `skipRewind()` sofort zum Start.
- **Playtest-Zähler (`save.pt`):** nur anonyme Zähler pro Level über `ptBump()`; der Bericht verlässt das Gerät ausschließlich über „Feedback kopieren“. Kein `fetch`, keine IDs, keine Zeitstempel.
- `tests/run_all.py` startet seine Teile parallel in eigenen Browsern (`CHRONO_TEST_WORKERS=1` = nacheinander). Während des Laufs keine Dateien ändern. Ein Argument startet nur passende Teile (`python -u tests/run_all.py "Einstieg"`); für Commits zählt nur der Volltest.

## Empfohlene nächste Schritte
1. **Echte Spielertests zuerst:** Live deployen (z. B. GitHub Pages / Netlify) und 5–10 fremde Handy-Nutzer ohne Erklärung spielen lassen (vergleichen mit `Loop Heist` & `5 Seconds Ago`).
2. **Kein Feature-Bloat vor Feedback:** Erst nach echtem Feedback entscheiden über: weitere Level (18 → ~25), Umbenennung/Markenprüfung vor App-Store-Release (`Chrono Heist` ist vorbelastet) und native Capacitor-Builds.
