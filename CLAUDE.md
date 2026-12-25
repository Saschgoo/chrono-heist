# CLAUDE.md — Chrono Heist (v2.2)

Dieses Dokument fasst die Architektur, Pflicht-Tests und harten Invarianten zusammen, damit Änderungen an **Chrono Heist** fehlerfrei bleiben. Sprache der App & Kommunikation: **Deutsch**.

## Projektübersicht & Dateien
- `index.html` — Gesamtes Spiel als Single-File-Web-App (offline-first, 0 externe CDNs/Bibliotheken):
  - `<script id="sim">`: Pure deterministische 60-Hz-Logik (`Sim`, `LEVELS[0..14]`, `DAILY_LEVELS[0..6]`, `Bot`, `findPath`, `runPlan`).
  - Zweiter `<script>`-Block: Canvas-Renderer, Web-Audio-Synth, Stick/D-Pad-Steuerung, Start-Anleitung (`#tutModal`), Tages-Tresor (`#vaultModal`: Slot, 3×2-Memory, 3 Quests, 4 Taktik-Gadgets), Tresor-Editor (Codec v1/v2), Bestzeit-Geist, 8 Trophäen, Live-Replay-Links (`#r=…` / `#watchBar`).
- `sw.js` — Offline-Service-Worker (`CACHE = 'chrono-heist-v7'`).
- `manifest.webmanifest` & `icons/` — PWA-Manifest (getrennte `any` & `maskable` Icons) + SVG/PNG-Icons.
- `scripts/sync_www.py` — Kopiert ausschließlich Produktions-Assets (`index.html`, `sw.js`, `manifest.webmanifest`, `icons/`) nach `www/` (in `.gitignore`).
- `capacitor.config.json` — `"webDir": "www"` (niemals auf `"."` zurücksetzen!).
- `tests/` — `test.html` (Logik & Beweiser), `personas.html` (KI-Personas & Regressionen), `ui.html` (UI-Bot für alle 22 Level), `run_all.py` (vollautomatischer Headless-Chrome-E2E-Runner).
- `.github/workflows/deploy.yml` — Baut `www/` per `sync_www.py` und veröffentlicht es auf GitHub Pages (Push auf `main`/`master`).
- `README.md` — Start, Test, Live-Schaltung, Capacitor.
- `GDD-v2.md` — Aktuelles Game-Design-Dokument (Stand v2.2).

## Pflicht-Test-Gate
Vor jedem Commit / Release **muss** der komplette Suite-Lauf grün sein:
```powershell
python -u tests/run_all.py
```
Erwartung: Exit-Code `0`, `0` JS-Exceptions, `0` Console-Errors über Statik, `test.html`, `personas.html`, alle 22 `ui.html`-Level (`7/7` Sterne + Gold), `390×844` & `360×640` Ergonomie, Desktop-D-Pad (`1024×768`) sowie Slot/Memory/Replay-E2E.

Lokal starten (PowerShell):
```powershell
python -m http.server 8123 --bind 127.0.0.1
```

## Harte Invarianten & Tabus
1. **`<script id="sim">` bleibt 100 % pur:** Kein DOM, kein `Math.random()`, keine Uhrzeit (`Date`/`performance.now`), kein ES `import`/`export`. `tests/test.html` und `tests/personas.html` laden diesen Block per `DOMParser` + `new Function(...)`.
2. **Test-Hook-Zeile niemals verändern:** Die exakte Zeichenkette `menu();requestAnimationFrame(t` in `index.html` wird von `tests/ui.html` per String-Replace eingehakt.
3. **Solver-Grenzen in `tests/test.html`:** `soloPossible()` und `duoPossible()` tracken max. **1 `hold > 0`-Gerät** und max. **3 Zeit-Zellen (`+`)** pro Level; `duoPossible()` ignoriert Drohnen. Neue Level innerhalb dieser Grenzen halten oder den Beweiser gleichzeitig erweitern.
4. **Feste Level-Indizes:** `tests/test.html` (`LEVELS[0,1,5,8,12]` inkl. 13-Zeichen-Patch für `LEVELS[8]`), `tests/personas.html` und `index.html` (`li === 1` L2-Rewind-Puls) verweisen auf feste Indizes. Neue Kampagnen-Level nur hinten anhängen oder alle Indizes synchron anpassen.
5. **Teleporter-Regel in `sol`:** Niemals eine Teleporter-Kachel (`1` oder `2`) direkt als Wegpunkt in `sol` eintragen (der Spieler warpt bei `< 18 px` weg, bevor `Bot` `< 3 px` erreicht). Immer einen Zielpunkt *hinter* dem Teleporter angeben.
6. **Fairness-Regel für Gadgets:** `pure = !runUsedGadget` (pro Klon via `usedGadget` gespeichert). Mit Gadget ist ein Level schaffbar (Sterne 1 & 2), aber **3. Stern (Par), Blitz-Coup (`⚡`) und Bestzeit/Ghost** bleiben reinen Läufen vorbehalten.
7. **Sicherheit & Offline-First:** Kein `eval()`, keine externen Font-CDNs, keine `innerHTML`-Zuweisungen mit User-Input (Codecs `decodeLevelCode` v1/v2 & `decodeReplayCode` r1 strikt validiert).
8. **PWA & Mobile:** Bei Asset-Änderungen `CACHE` in `sw.js` erhöhen. Vor `npx cap sync` immer `python scripts/sync_www.py` laufen lassen. Alle Touch-Targets `>= 44 px`, `prefers-reduced-motion` (`calm`) respektieren.

## Wichtige Detail-Verträge
- `spinSlot()` nutzt `pendingSlotPrize` + `flushSlotPrize()` in `clearSlotTimers()` → 0 Token-Verlust beim Schließen mitten im Dreh.
- `flipMemCard()` nutzt `memMismatch` + `resolveMemMismatch()` in `clearMemTimer()` → keine eingefrorenen Karten beim Schließen.
- `resize()` reserviert `thumbZone` auch auf Desktop/Tablet (`W > 520`), sobald `save.ctrl === 'dpad'`.
- `body.dpad-on #toast` verschiebt Toasts über das Steuerkreuz.
- `draw()` trennt Teleporter-Sprünge (`> T * 1.5`) sowohl in `tracePts` als auch in der Klon-Vorschau (`drawSeg`).

- **Playtest-Zähler (`save.pt`):** nur anonyme Zähler pro Level über `ptBump()`; der Bericht verlässt das Gerät ausschließlich über „Feedback kopieren“. Kein `fetch`, keine IDs, keine Zeitstempel.
- `tests/run_all.py` startet seine Teile parallel in eigenen Browsern (`CHRONO_TEST_WORKERS=1` = nacheinander). Während des Laufs keine Dateien ändern.

## Empfohlene nächste Schritte
1. **Echte Spielertests zuerst:** Live deployen (z. B. GitHub Pages / Netlify) und 5–10 fremde Handy-Nutzer ohne Erklärung spielen lassen (vergleichen mit `Loop Heist` & `5 Seconds Ago`).
2. **Kein Feature-Bloat vor Feedback:** Erst nach echtem Feedback entscheiden über: progressives Freischalten von Tresor/Daily nach Level 2–3, Atem-Level (15 → ~25), Umbenennung/Markenprüfung vor App-Store-Release (`Chrono Heist` ist vorbelastet) und native Capacitor-Builds.
