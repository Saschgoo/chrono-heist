# Chrono Heist: Game-Design v2.3

Stand: 25.12.2026. Vollständig synchron mit `index.html`, `sw.js` (`chrono-heist-v8`), `manifest.webmanifest`, `capacitor.config.json` (`webDir: "www"`) und `tests/run_all.py`.

## Urteil

Der Kern ist stark: Mit sich selbst zusammenzuarbeiten versteht man sofort. Die früher angenommene „leere Marktlücke“ gibt es aber nicht. Jetzt ist der Baukasten **vollständig & getestet** – der nächste entscheidende Schritt sind **echte fremde Handy-Spieler**, bevor noch mehr Zeit in neue Features fließt.

## Konkurrenz-Überblick

| Spiel | Plattform | Umfang | Überschneidung |
|---|---|---|---|
| [Loop Heist](https://cogconnected.com/2026/10/loop-heist-browser-demo-turns-your-recorded-moves-into-a-heist-partner/) | Android, Browser-Demo | 63 Rätsel, bis 3 frühere Ichs, gratis mit Werbung | Fast identisch: Dieb, Rewind, Druckplatte |
| [5 Seconds Ago](https://apps.apple.com/app/id6817868165) | iPhone | 50 Rätsel, bis 5 Echos, Werbung entfernen 2,99 $ | Gleiche Mechanik mit 5 Sekunden |
| [Loophole: The Prison Break](https://store.steampowered.com/app/4323880) | Steam (Windows) | 20 Level, weitere 10 angekündigt | Klone, Wachen, Ausbruch |
| [Time Twin](https://apps.apple.com/us/app/time-twin/id6458592570) | iPhone, iPad | unbekannt | Klon-Rätsel |

Hinweis zum Namen: „Chrono Heist“ ist durch einen Jam-Prototypen (2015) vorbelastet. Vor einem App-Store-Eintrag umbenennen und Markenrecherche machen.

## Der eigene Dreh & 9 Mechaniken

1. **Übergabe (`=`).** Der Diamant wandert durch Gitter zum jüngeren Ich (`HAND = 98 px`).
2. **Köder.** Von der Drohne erwischt? Der Lauf lässt sich als Köder behalten und fesselt ihren schmalen Blickkegel.
3. **Eigentor (`t` mit `inv: true`).** Rote Schalter schalten Laser *ein* – wer im ersten Lauf drüberläuft, legt sich selbst eine Falle.
4. **Zeit-Zellen (`+`).** Verlängern die laufende Schleife um `+3 s` (`CELL_BONUS = 180`), auch durch Klone einsammelbar.
5. **Teleporter-Paare (`1↔2`).** Mit `WARP_CD = 28` & Verlassen-Lock gegen Ping-Pong; 0 Drift bei Klon-Wiedergabe.
6. **Zeit-Schalter (`links[k].hold`).** Hält Türen/Laser nach dem Loslassen noch `hold` Ticks offen (mit Ablauf-Ring & Tick-Ton).

## Spielregeln (Deterministische Engine)

- 60 Ticks pro Sekunde, variable Rundenzeit pro Level (`time`, Standard 15 s / 900 Ticks). Keine Uhr, kein Zufall in `<script id="sim">`.
- `resetWorldToTickZero()` ist die einzige Stelle, an der Weltzustand entsteht.
- Reihenfolge je Tick: Klone → Spieler (inkl. `movePlayer` mit exploit-freier Kantenhilfe & Teleporter) → Schalter → Türen/Laser (inkl. `hold`) → Laser/Schild → Drohnen/Schild → Beute/`+`/Diamant → Sieg.
- Drei unabhängige Sterne: **Entkommen**, **alle Beute**, **Par-Klonzahl** + **Gold-Zielzeit (`⚡` Blitz-Coup)**.

## Inhalt (25 Level)

### Kampagne (18 Level in 5 Kapiteln)
| Kapitel | Level | Fokus |
|---|---|---|
| 1 · Der Einstieg | 1–3 | Laufen, Schalter/Tür, Schichtwechsel |
| 2 · Tricks & Täuschung | 4–7 | Drohnen-Köder, 2 Schlüssel, *Durchgereicht* (Übergabe in Ruhe), Gitter-Übergabe (`8 s`) |
| 3 · Hochsicherheit | 8–11 | Eigentor-Falle, Kettenreaktion, *Stafette* (Diamant über zwei Gitter), Der große Coup (`11 s`) |
| 4 · Meisterklasse | 12–14 | Kreuzfeuer, Ablenkung, Meisterstück |
| 5 · Chrono-Labor | 15–18 | Zeitgewinn (`7 s + 2×3 s`), *Kurzschluss* (Teleporter + Zeit-Schalter, ohne Klon), Quanten-Sprung (`1↔2`, `hold`), Zeitherr (alle 9 Mechaniken) |

Kursiv: die drei Flow-Level aus v2.3. Sie nehmen je einer neuen Mechanik den Druck, bevor sie im nächsten Level mit anderen zusammenkommt.

### Tages-Coups (7 exklusive Level)
`DAILY_LEVELS`: 8-Sekunden-Staffel, Doppel-Falle, Doppelblick, Schleusen-Staffel, Blitz-Coup, Zeit-Kurier, Warp-Staffel (rotieren deterministisch per Datum + Streak).

## Einstieg, Spielgefühl & Heist-Serie (v2.3)

- **Einstieg:** Erstspieler sehen Titel, einen Satz und einen Startknopf. Level 1 und 2 erklären sich über je einen kurzen Hinweis zur richtigen Zeit. Nach dem ersten Klon öffnet sich der Rest, mit einem Gratis-Dreh im Tages-Tresor.
- **Sieg:** Portal-Zeitlupe, dann Stern für Stern mit steigendem Ton, zuletzt der Blitz-Coup. Bis 1,00 s daneben heißt es „Nur 0,18 s zu Gold. Jetzt knacken!“ und der Knopf wird zu „Gold holen“.
- **Scheitern:** Neustart in 0,25 s, nach Lasertreffer 0,45 s. Eine neue Eingabe überspringt das Zurückspulen. Läuft die Zeit mit dem Diamanten kurz vor dem Portal ab, zeigt das Spiel, wie wenig gefehlt hat.
- **Gefühl:** Hitstop, Kamerastoß und Funkenspur zum Portal beim Diamanten; der Klon löst sich nach dem Rewind sichtbar aus dir; mit Diamant wird die Musik treibender. Bei `prefers-reduced-motion` ohne Bewegungseffekte.
- **Heist-Serie 🔥:** saubere Siege (3 Sterne in einem Lauf) hintereinander, jedes Level einmal pro Tag. Bonus: 1 ◆ bei 3 und 6, 2 ◆ bei 10 und dann alle 5. Fehlversuche kosten nichts; ein unsauberer Sieg lässt die Serie wackeln, sauber nachgespielt ist sie gerettet.

## Steuerung, UX & Retention (v2.1 / v2.2)

- **Barrieren:** 3D-Wände mit Beton-Schraffur & Schatten, massive Chrom-Gitterstäbe (`=`), Panzer-Türen mit Warnstreifen/Schloss-Medaillon/grüner Schwelle, intensive Laser mit Wander-Knoten & grüner Aus-Linie.
- **Steuerung:** Direkter Daumen-Stick (`deadzone=5`, `max=26`, `recenter=36`) + umschaltbares 4-Wege-Steuerkreuz (`#dpad`, auch auf Desktop/Tablet mit reservierter Zone) + Tastatur (`WASD`/Pfeile/`Space`/`R`/`Backspace`/`F`/`P`/`Esc`).
- **Einstieg & Tools:** 3-Schritt-Anleitung auf Wunsch (`#tutModal` / `?`), gezieltes Klon-Löschen (`#cloneBar`), Ready-Timeline-Scrubber, Bestzeit-Geist (`save.ghost`), 8 Trophäen, eingebauter visueller **Tresor-Editor** (Codec v1/v2).
- **Live-Replay-Links (`#r=…`):** Siegesläufe lassen sich als URL-Link teilen und direkt im **Replay-Kino (`#watchBar`)** abspielen (`Nochmal` / `Selbst knacken!`).
- **Tages-Tresor (`#vaultModal`):** 3 tägliche Quests → Tokens `◆` (inkl. `+1 ◆`/Tag gratis) → **Slot-Automat** (mind. 1 Gadget garantiert) & **3×2-Memory** (3 Fehler frei + Perfekt-Bonus & Trostpreis) → 4 Taktik-Gadgets (`Chrono +3s`, `Phasen-Schild`, `Taktik-Spur`, `Zeitlupe 0,5×`). Fairness: `pure = !runUsedGadget` schützt 3. Stern, `⚡` Blitz-Coup & Bestzeit/Ghost.

## Tests & Verifikation

```powershell
python -u tests/run_all.py
```
Prüft Statik/PWA/Capacitor, `tests/test.html` (140+ Prüfungen), `tests/personas.html` (30+ inkl. Schild, Determinismus & L-Ecken-Regression), `tests/ui.html` (alle 25 Level mit 7/7 Sternen & Gold), `390×844`, `360×640`, Desktop-D-Pad (`1024×768`), Slot/Memory-Abbruch-Safety, Live-Replay-Links, Einstieg, Sieges-Ablauf, Heist-Serie, Neustart-Tempo und reduzierte Bewegung.

## Nächste Schritte

1. **Mit 5–10 echten Handy-Spielern testen** (Live-Link über GitHub Pages / Netlify, ohne Erklärung zuschauen).
2. **Loop Heist und 5 Seconds Ago selbst spielen** und ehrlich vergleichen.
3. Nach echtem Feedback: weitere Level (18 → ~25), Namenswechsel & Markenprüfung.
4. Erst danach Capacitor-App-Build (`npm run cap:sync`) und Monetarisierung.
