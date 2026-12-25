# Chrono Heist

Ein Zeitschleifen-Rätsel fürs Handy. Du hast ein paar Sekunden, einen Diamanten und keine Komplizen. Also spulst du zurück: Dein letzter Lauf wird zum Klon, hält Schalter, lenkt Drohnen ab oder reicht dir die Beute durchs Gitter.

Das Spiel ist eine einzige HTML-Datei ohne Bibliotheken. Es läuft offline und lässt sich als App auf den Startbildschirm legen (PWA).

## Lokal starten

```powershell
python -m http.server 8123 --bind 127.0.0.1
```

Dann <http://127.0.0.1:8123/> öffnen.

## Testen

```powershell
python -u tests/run_all.py
```

Braucht nur Python 3 und Chrome oder Edge. Der Lauf muss vor jedem Commit mit Exit-Code `0` enden. Screenshots landen in `tests/shots/` (nicht im Repo).

## Live stellen (GitHub Pages)

**Live:** https://saschgoo.github.io/chrono-heist/ (jeder `git push` auf `main` aktualisiert die Seite). Für eine eigene Kopie:

[`deploy.yml`](.github/workflows/deploy.yml) baut bei jedem Push auf `main` den Ordner `www/` und veröffentlicht ihn per HTTPS.

1. Leeres Repository auf GitHub anlegen. Im kostenlosen Tarif muss es öffentlich sein.
2. Dort unter **Settings → Pages → Build and deployment** als Source **GitHub Actions** wählen.
3. Pushen:

   ```powershell
   git remote add origin https://github.com/DEIN-NAME/chrono-heist.git
   ```

   ```powershell
   git push -u origin main
   ```

Nach ein bis zwei Minuten steht das Spiel unter `https://DEIN-NAME.github.io/chrono-heist/`. Den Stand zeigt der Reiter **Actions**. Wurde vor Schritt 2 gepusht, dort den fehlgeschlagenen Lauf einfach neu starten. Der Branch muss `main` heißen: GitHub lässt für Pages sonst je nach Reihenfolge nichts anderes zu.

## Playtest-Feedback einsammeln

Das Spiel zählt pro Level Versuche, Rewinds, Siege, benutzte Gadgets und die Steuerung. Die Zähler enthalten keine Namen, IDs oder Zeitstempel, bleiben auf dem Gerät und werden vom Spiel nie verschickt.

Tester tippen im Menü oder in der Pause auf **Feedback kopieren** und schicken den Text per WhatsApp oder Mail.

Das Spiel selbst überträgt also nichts. GitHub Pages protokolliert als Hoster aber, wie jeder Webserver, die IP-Adressen der Besucher.

## App bauen (Capacitor)

Braucht Node.js sowie Android Studio oder Xcode (nur macOS).

```powershell
npm install
```

```powershell
npx cap add android
```

```powershell
npm run cap:sync
```

```powershell
npm run cap:android
```

`cap:sync` baut `www/` neu und überträgt es in das App-Projekt. Für iOS `npx cap add ios` und `npm run cap:ios` verwenden.

## Mehr

- [`GDD-v2.md`](GDD-v2.md): Spieldesign, Level und Regeln
- [`CLAUDE.md`](CLAUDE.md): Architektur und harte Regeln für Änderungen
