#!/usr/bin/env python3
"""Vollautomatischer End-to-End-, Editor- & Ergonomie-Testläufer für Chrono Heist.

Die Teile laufen parallel in je einem eigenen Browser mit eigenem Profil; die Ausgabe
erscheint gesammelt pro Teil. CHRONO_TEST_WORKERS=1 schaltet auf nacheinander um.
"""
import base64
import concurrent.futures
import functools
import hashlib
import http.server
import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SHOT_DIR = os.path.join(ROOT, "tests", "shots")
UI_SHARDS = 8
CHROME_CANDIDATES = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
]


_out = threading.local()


def say(text, flush=True):
    """Sammelt die Zeilen eines parallelen Teils, damit sie am Stück erscheinen."""
    buf = getattr(_out, "buf", None)
    if buf is None:
        print(text, flush=flush)
    else:
        buf.append(text)


def find_chrome():
    for p in CHROME_CANDIDATES:
        if os.path.exists(p):
            return p
    for name in ("chrome", "chromium", "google-chrome", "msedge"):
        p = shutil.which(name)
        if p:
            return p
    raise RuntimeError("Kein Chrome/Edge-Browser gefunden.")


def free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format, *args):
        pass


class QuietServer(http.server.ThreadingHTTPServer):
    request_queue_size = 128  # Standard 5 ist zu knapp, wenn viele Browser gleichzeitig laden

    def handle_error(self, request, client_address):
        # Schließt der Browser eine Verbindung mitten im Laden, ist das kein Testfehler.
        if not isinstance(sys.exc_info()[1], ConnectionError):
            super().handle_error(request, client_address)


class SimpleWS:
    def __init__(self, ws_url, timeout=120):
        u = urllib.parse.urlparse(ws_url)
        host = u.hostname or "127.0.0.1"
        port = u.port or 80
        path = u.path + ("?" + u.query if u.query else "")
        self.sock = socket.create_connection((host, port), timeout=timeout)
        self.sock.settimeout(timeout)
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        req = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            f"Upgrade: websocket\r\n"
            f"Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            f"Sec-WebSocket-Version: 13\r\n\r\n"
        )
        self.sock.sendall(req.encode("ascii"))
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise RuntimeError("WebSocket-Handshake abgebrochen")
            buf += chunk
        header, self.extra = buf.split(b"\r\n\r\n", 1)
        expected = base64.b64encode(
            hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode("ascii")).digest()
        ).decode("ascii")
        if "101" not in header.decode("latin-1") or expected not in header.decode("latin-1"):
            raise RuntimeError("Ungültige WebSocket-Antwort")

    def _recv_exact(self, n):
        while len(self.extra) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise RuntimeError("WebSocket-Verbindung geschlossen")
            self.extra += chunk
        out = self.extra[:n]
        self.extra = self.extra[n:]
        return out

    def send_text(self, text):
        data = text.encode("utf-8")
        mask = os.urandom(4)
        length = len(data)
        hdr = bytearray([0x81])
        if length < 126:
            hdr.append(0x80 | length)
        elif length < 65536:
            hdr.append(0x80 | 126)
            hdr.extend(struct.pack("!H", length))
        else:
            hdr.append(0x80 | 127)
            hdr.extend(struct.pack("!Q", length))
        hdr.extend(mask)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
        self.sock.sendall(bytes(hdr) + masked)

    def recv_text(self):
        chunks = []
        while True:
            b1, b2 = self._recv_exact(2)
            fin = (b1 & 0x80) != 0
            opcode = b1 & 0x0F
            masked = (b2 & 0x80) != 0
            length = b2 & 0x7F
            if length == 126:
                length = struct.unpack("!H", self._recv_exact(2))[0]
            elif length == 127:
                length = struct.unpack("!Q", self._recv_exact(8))[0]
            mask = self._recv_exact(4) if masked else None
            payload = self._recv_exact(length)
            if mask:
                payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
            if opcode == 0x8:
                raise RuntimeError("WebSocket vom Server geschlossen")
            if opcode == 0x9:
                pong = bytearray([0x8A, 0x80 | len(payload)]) + os.urandom(4)
                mp = pong[2:6]
                pong.extend(bytes(b ^ mp[i % 4] for i, b in enumerate(payload)))
                self.sock.sendall(bytes(pong))
                continue
            if opcode == 0xA:
                continue
            chunks.append(payload)
            if fin:
                return b"".join(chunks).decode("utf-8")

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass


class CDPClient:
    def __init__(self, ws_url):
        self.ws = SimpleWS(ws_url, timeout=180)
        self.next_id = 1
        self.errors = []

    def call(self, method, params=None):
        cid = self.next_id
        self.next_id += 1
        msg = {"id": cid, "method": method}
        if params:
            msg["params"] = params
        self.ws.send_text(json.dumps(msg))
        while True:
            raw = json.loads(self.ws.recv_text())
            if raw.get("id") == cid:
                if "error" in raw:
                    raise RuntimeError(f"CDP-Fehler in {method}: {raw['error']}")
                return raw.get("result", {})
            self._handle_event(raw)

    def _handle_event(self, ev):
        m = ev.get("method")
        if m == "Runtime.exceptionThrown":
            det = ev.get("params", {}).get("exceptionDetails", {})
            txt = det.get("exception", {}).get("description") or det.get("text") or str(det)
            self.errors.append(f"JS-Exception: {txt}")
        elif m == "Runtime.consoleAPICalled":
            p = ev.get("params", {})
            if p.get("type") == "error":
                args = [str(a.get("value", a.get("description", ""))) for a in p.get("args", [])]
                self.errors.append(f"Console-Error: {' '.join(args)}")

    def eval_js(self, expr, await_promise=False):
        r = self.call(
            "Runtime.evaluate",
            {"expression": expr, "returnByValue": True, "awaitPromise": await_promise},
        )
        if "exceptionDetails" in r:
            det = r["exceptionDetails"]
            raise RuntimeError(f"JS eval Fehler: {det.get('exception', {}).get('description') or det}")
        return r.get("result", {}).get("value")

    def navigate(self, url):
        self.call("Page.navigate", {"url": url})
        time.sleep(0.35)

    def screenshot(self, filename):
        os.makedirs(SHOT_DIR, exist_ok=True)
        res = self.call("Page.captureScreenshot", {"format": "png"})
        out = os.path.join(SHOT_DIR, filename)
        with open(out, "wb") as f:
            f.write(base64.b64decode(res["data"]))
        say(f"OK     Screenshot gespeichert: {out}", flush=True)

    def close(self):
        self.ws.close()


def png_size(path):
    with open(path, "rb") as f:
        data = f.read(24)
    if len(data) < 24 or data[:8] != b"\x89PNG\r\n\x1a\n" or data[12:16] != b"IHDR":
        return None
    return struct.unpack("!II", data[16:24])


def check_static():
    say("\n=== 1. Statische App- & Asset-Prüfung (v2.0) ===", flush=True)
    errs = []
    with open(os.path.join(ROOT, "index.html"), "r", encoding="utf-8") as f:
        html = f.read()
    with open(os.path.join(ROOT, "sw.js"), "r", encoding="utf-8") as f:
        sw = f.read()
    with open(os.path.join(ROOT, "capacitor.config.json"), "r", encoding="utf-8") as f:
        cap = json.load(f)
    with open(os.path.join(ROOT, "manifest.webmanifest"), "r", encoding="utf-8") as f:
        man = json.load(f)
    texts = {}
    for rel in (".github/workflows/deploy.yml", "README.md", ".gitignore"):
        p = os.path.join(ROOT, *rel.split("/"))
        texts[rel] = open(p, "r", encoding="utf-8").read() if os.path.isfile(p) else ""
    wf, readme = texts[".github/workflows/deploy.yml"], texts["README.md"]
    sim_src = html.split('<script id="sim">')[1].split("</script>")[0]
    checks = [
        ("deploy.yml baut www/ per sync_www.py & veröffentlicht nur www/", "run: python scripts/sync_www.py" in wf and "path: www\n" in wf and "actions/upload-pages-artifact@" in wf and "actions/deploy-pages@" in wf),
        ("deploy.yml: Pages-Rechte, Umgebung & main/master-Trigger", all(k in wf for k in ("pages: write", "id-token: write", "name: github-pages", "branches: [main, master]"))),
        ("deploy.yml baut vor dem Hochladen", 0 < wf.find("sync_www.py") < wf.find("actions/upload-pages-artifact@") < wf.find("actions/deploy-pages@")),
        ("README: Start, Test, Pages & Capacitor beschrieben", all(k in readme for k in ("python -m http.server 8123 --bind 127.0.0.1", "python -u tests/run_all.py", "GitHub Actions", "npm run cap:sync"))),
        ("Feedback-Funktion vorhanden & sendet nichts", all(k in html for k in ('id="fbBtn"', 'id="pFb"', "buildFeedbackReport")) and not any(k in html for k in ("fetch(", "XMLHttpRequest", "sendBeacon", "WebSocket"))),
        ("Sim-Block pur (kein DOM, Zufall, Uhr, Module)", not any(k in sim_src for k in ("document.", "window.", "Math.random", "Date.", "new Date", "performance.", "import ", "export "))),
        ("Testbilder bleiben außerhalb des Repos", "tests/shots/" in texts[".gitignore"]),
        ("v2.3 Einstieg, Serie & Inszenierung", all(k in html for k in ('id="startBtn"', 'id="coach"', 'id="heatBtn"', 'id="giftBtn"', "updateHeat", "cloneWave", "starPop"))),
        ("Bewegungsreduktion schaltet neue CSS-Animationen ab", "#coach.pop,#result .card,#goals .on svg,#goldBadge.on,.btn.hot{animation:none}" in html),
        ("Keine Google-Fonts-Referenz", "fonts.googleapis.com" not in html),
        ("viewport-fit=cover vorhanden", "viewport-fit=cover" in html),
        ("sw.js registriert & v9 Cache", "sw.js" in html and "chrono-heist-v9" in sw),
        ("Capacitor Haptics/Preferences Bridge", "Preferences" in html and "Haptics" in html),
        ("Capacitor webDir == 'www'", cap.get("webDir") == "www"),
        ("manifest ohne kombiniertes 'any maskable'", all(ic.get("purpose") != "any maskable" for ic in man.get("icons", []))),
        ("meta name='claude:search' aktuell (kein 'Neun Level')", "Neun Level" not in html),
        ("ui.html Hook-Zeile erhalten", "menu();requestAnimationFrame(t" in html),
        ("HAND=98 & CELL_BONUS=180 & WARP_CD=28", "HAND=98" in html and "CELL_BONUS=180" in html and "WARP_CD=28" in html),
        ("5 Kapitel (Kapitel 5 · Chrono-Labor)", "Kapitel 5 · Chrono-Labor" in html),
        ("8 Trophäen (ACHIEVEMENTS)", "const ACHIEVEMENTS=[" in html and "chrono_lord" in html),
        ("Bestzeit-Geist (save.ghost)", "save.ghost" in html and "getGhostPos" in html),
        ("Visueller Editor (#edCv/#edPal)", "id=\"edCv\"" in html and "buildEditorLevel" in html),
        ("v2.1 Anleitung, D-Pad & Schild", "id=\"tutModal\"" in html and "id=\"dpad\"" in html and "shieldInv" in html),
        ("v2.1 Tages-Tresor (Slot/Memory/Quests/Gadgets)", "id=\"vaultModal\"" in html and "id=\"reel0\"" in html and "id=\"memGrid\"" in html and "id=\"gadgetBar\"" in html and "const GADGETS=[" in html and "ensureVaultToday" in html),
        ("v2.2 Live-Replay-Codec & #watchBar", "encodeReplayCode" in html and "decodeReplayCode" in html and "id=\"watchBar\"" in html and "flushSlotPrize" in html and "resolveMemMismatch" in html),
        ("CLAUDE.md, .gitignore & scripts/sync_www.py vorhanden", all(os.path.isfile(os.path.join(ROOT, p)) for p in ("CLAUDE.md", ".gitignore", os.path.join("scripts", "sync_www.py")))),
        ("Gold-Bestzeiten >= 25", html.count("gold:") >= 25),
        ("Kein unsicheres eval( in index.html", "eval(" not in html),
    ]
    for label, ok in checks:
        say(f"{'OK    ' if ok else 'FEHLER'} {label}", flush=True)
        if not ok:
            errs.append(label)

    for rel in ("manifest.webmanifest", "capacitor.config.json", "package.json"):
        try:
            with open(os.path.join(ROOT, rel), "r", encoding="utf-8") as f:
                json.load(f)
            say(f"OK     {rel} ist valides JSON", flush=True)
        except Exception as e:
            say(f"FEHLER {rel}: {e}", flush=True)
            errs.append(rel)

    for rel, expected in ((os.path.join("icons", "icon-192.png"), (192, 192)), (os.path.join("icons", "icon-512.png"), (512, 512))):
        sz = png_size(os.path.join(ROOT, rel)) if os.path.isfile(os.path.join(ROOT, rel)) else None
        ok = sz == expected
        say(f"{'OK    ' if ok else 'FEHLER'} {rel} PNG {sz} == {expected}", flush=True)
        if not ok:
            errs.append(f"{rel} ({sz})")
    return errs


def check_www_build():
    """Baut www/ und vergleicht den Inhalt bytegenau mit den Quellen (genau das landet auf GitHub Pages)."""
    subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "sync_www.py")], check=True, stdout=subprocess.DEVNULL)
    www = os.path.join(ROOT, "www")
    got = sorted(os.path.relpath(os.path.join(d, f), www).replace(os.sep, "/") for d, _, fs in os.walk(www) for f in fs)
    want = sorted(["index.html", "sw.js", "manifest.webmanifest"] + ["icons/" + f for f in os.listdir(os.path.join(ROOT, "icons"))])
    same = got == want and all(open(os.path.join(www, f), "rb").read() == open(os.path.join(ROOT, f), "rb").read() for f in want)
    say(f"{'OK    ' if same else 'FEHLER'} www/ enthält genau die Produktions-Dateien ({len(got)})")
    return [] if same else [f"www/ weicht ab: {got}"]


def wait_for_done(cdp, label, timeout=180):
    t0 = time.time()
    while time.time() - t0 < timeout:
        done = cdp.eval_js("window.done || null")
        if done is not None:
            errs = []
            for ok, msg in done:
                say(f"{'OK    ' if ok else 'FEHLER'} {msg}", flush=True)
                if not ok:
                    errs.append(msg)
            return errs
        if cdp.errors:
            raise RuntimeError(f"Browser-Fehler in {label}: {cdp.errors}")
        time.sleep(0.25)
    raise RuntimeError(f"Timeout beim Warten auf window.done in {label}")


def run_viewport_audit(cdp, base, width, height, dpr, capture_shots=False):
    label = f"{width}x{height}"
    thumb_min = 64 if width >= 390 else 48
    say(f"\n=== 5. E2E-, Editor- & Ergonomie-Audit (/index.html, {label}) ===", flush=True)
    cdp.call("Emulation.setDeviceMetricsOverride", {"width": width, "height": height, "deviceScaleFactor": dpr, "mobile": True})
    cdp.navigate(f"{base}/index.html")
    # Spielstand nach dem Einstieg: Der Erstspieler-Blick hat mit job_flow einen eigenen Teil.
    cdp.eval_js("""localStorage.setItem('chrono-heist-1', JSON.stringify({stars:{0:7,1:3},best:{0:300},pt:{c0:{a:1,w:1,s:1}},heat:{n:2,best:2}}));""")
    cdp.navigate(f"{base}/index.html")
    for _ in range(50):
        if cdp.eval_js("document.querySelectorAll('#lv button[data-i]').length === 18"):
            break
        time.sleep(0.1)

    if capture_shots:
        time.sleep(0.35)
        cdp.screenshot("menu_v21.png")

    checks = cdp.eval_js(
        f"""(async () => {{
          const out = [];
          const ok = (c, m) => out.push([!!c, m]);
          const sleep = ms => new Promise(r => setTimeout(r, ms));
          const W = {width}, H = {height};

          ok(document.querySelectorAll('#lv .ch').length === 5, '[{label}] 5 Kapitel-Blöcke sichtbar');
          ok(document.querySelectorAll('#lv button[data-i]').length === 18, '[{label}] 18 Level-Buttons');
          ok(document.getElementById('progPill').textContent.includes('5/54 ★'), '[{label}] Fortschritts-Pill zeigt 5/54 ★');
          ok(document.documentElement.scrollWidth <= W + 1, '[{label}] Kein horizontaler Überlauf im Menü');
          const menuIn = document.querySelector('#menu .in').getBoundingClientRect();
          ok(menuIn.top >= -1 && menuIn.bottom <= H + 1, '[{label}] Menü passt komplett in Viewport (' + Math.round(menuIn.top) + '..' + Math.round(menuIn.bottom) + ')');
          const dR = document.getElementById('dailyBtn').getBoundingClientRect();
          const vR = document.getElementById('vaultBtn').getBoundingClientRect();
          ok(dR.right <= vR.left + 1 && vR.right <= W + 1 && dR.height >= 48 && vR.height >= 48, '[{label}] Daily- & Tresor-Button sauber nebeneinander');
          const ar = document.getElementById('achBtn').getBoundingClientRect();
          const ir = document.getElementById('importBtn').getBoundingClientRect();
          const hr = document.getElementById('helpBtn').getBoundingClientRect();
          ok(ar.width >= 44 && ar.height >= 44 && ar.right <= W + 1, '[{label}] Trophäen-Button >= 44x44px (' + Math.round(ar.width) + 'x' + Math.round(ar.height) + ')');
          ok(ir.width >= 44 && ir.height >= 44 && ir.right <= W + 1, '[{label}] Code-Button >= 44x44px (' + Math.round(ir.width) + 'x' + Math.round(ir.height) + ')');
          const fr = document.getElementById('fbBtn').getBoundingClientRect();
          ok(fr.width >= 44 && fr.height >= 44 && fr.bottom <= H + 1, '[{label}] Feedback-Knopf im Menü >= 44px (' + Math.round(fr.width) + 'x' + Math.round(fr.height) + ')');
          ok(hr.width >= 44 && hr.height >= 44 && hr.right <= W + 1, '[{label}] Hilfe-Button (?) >= 44x44px (' + Math.round(hr.width) + 'x' + Math.round(hr.height) + ')');

          // Trophäen-Modal öffnen & Overflow prüfen
          document.getElementById('achBtn').click(); await sleep(60);
          ok(document.querySelectorAll('#achGrid .ach-item').length === 8, '[{label}] Trophäen-Modal zeigt 8 Trophäen');
          ok(document.querySelector('#achModal .card').getBoundingClientRect().top >= -1, '[{label}] Trophäen-Modal passt in Viewport');
          document.getElementById('achClose').click(); await sleep(40);

          // Tages-Tresor Modal Ergonomie (Slot, Memory, Quests)
          document.getElementById('vaultBtn').click(); await sleep(60);
          const vCard = document.querySelector('#vaultModal .card').getBoundingClientRect();
          ok(vCard.top >= -1 && vCard.bottom <= H + 1, '[{label}] Tresor-Modal (Slot) passt in Viewport (' + Math.round(vCard.top) + '..' + Math.round(vCard.bottom) + ')');
          ok(document.getElementById('vaultTok').textContent.includes('1'), '[{label}] Gratis Tages-Token vorhanden');
          document.getElementById('vTabMem').click(); await sleep(50);
          const mCard = document.querySelector('#vaultModal .card').getBoundingClientRect();
          ok(mCard.top >= -1 && mCard.bottom <= H + 1 && document.querySelectorAll('#memGrid .mcard').length === 6, '[{label}] Tresor-Modal (Memory 3x2) passt in Viewport');
          document.getElementById('vTabQuest').click(); await sleep(50);
          ok(document.querySelectorAll('#questList .qitem').length === 3, '[{label}] Tresor zeigt 3 Tages-Quests');
          document.getElementById('vaultClose').click(); await sleep(40);

          // Editor-Tab öffnen & Ergonomie prüfen
          document.getElementById('importBtn').click(); await sleep(50);
          document.getElementById('tabBuild').click(); await sleep(80);
          const edCard = document.querySelector('#importModal .card').getBoundingClientRect();
          ok(edCard.top >= -1 && edCard.bottom <= H + 1, '[{label}] Editor-Modal passt in Viewport (' + Math.round(edCard.top) + '..' + Math.round(edCard.bottom) + ')');
          const tabB = document.getElementById('tabBuild').getBoundingClientRect();
          const playB = document.getElementById('edPlay').getBoundingClientRect();
          ok(tabB.height >= 44 && playB.height >= 44, '[{label}] Editor-Tabs & Buttons >= 44px');
          ok(document.querySelectorAll('#edPal button[data-tool]').length === 17, '[{label}] Editor-Palette zeigt alle 17 Werkzeuge');
          document.getElementById('tabLoad').click(); document.getElementById('importCancel').click(); await sleep(40);

          // Anleitung gibt es nur noch auf Wunsch über „?“
          document.getElementById('helpBtn').click(); await sleep(80);
          const tutOpen = !document.getElementById('tutModal').hidden;
          const tutCard = document.querySelector('#tutModal .card').getBoundingClientRect();
          ok(tutOpen && tutCard.top >= -1 && tutCard.bottom <= H + 1, '[{label}] Anleitung öffnet über „?“ & passt in Viewport (' + Math.round(tutCard.top) + '..' + Math.round(tutCard.bottom) + ')');
          document.getElementById('tutGo').click(); await sleep(90);
          ok(document.getElementById('tutModal').hidden && !document.getElementById('menu').hidden, '[{label}] Anleitung schließt zurück ins Menü');
          const cut = [...document.querySelectorAll('#lv button > span:first-child')].filter(s => s.scrollWidth > s.parentElement.clientWidth - 14 || s.getBoundingClientRect().right > s.parentElement.getBoundingClientRect().right).map(s => s.textContent);
          ok(!cut.length, '[{label}] Kein Levelname abgeschnitten ' + cut.join(', '));
          const small = ['dailyBtn', 'vaultBtn'].filter(id => document.querySelector('#' + id + ' b').scrollWidth > document.querySelector('#' + id + ' b').clientWidth);
          ok(!small.length, '[{label}] Tages-Coup- & Tresor-Titel vollständig ' + small.join(', '));
          const hb = document.getElementById('heatBtn').getBoundingClientRect();
          ok(hb.width >= 44 && hb.height >= 44 && document.getElementById('heatPill').textContent === '🔥 2', '[{label}] Serien-Flamme sichtbar & >= 44px');
          document.getElementById('lv').querySelector('button[data-i="1"]').click(); await sleep(90);
          ok(document.getElementById('menu').hidden && document.getElementById('tutModal').hidden && !document.getElementById('stage').dataset.scale.startsWith('0.0'), '[{label}] Level startet direkt ohne Textfenster');

          const stEl = document.getElementById('stage'), stR = stEl.getBoundingClientRect();
          const mb = Number(stEl.dataset.mapBottom || 0), sc = Number(stEl.dataset.scale || 1);
          ok(stR.height - mb >= {thumb_min} - 1, '[{label}] Daumen-Freiraum >= {thumb_min}px (' + Math.round(stR.height - mb) + 'px)');
          ok(40 * sc >= 20, '[{label}] Kachelgröße >= 20px (' + (40 * sc).toFixed(1) + 'px)');
          const t0 = document.getElementById('time').textContent; // Taste halten, bis die Uhr wirklich läuft (nicht auf eine feste Zeit wetten)
          window.dispatchEvent(new KeyboardEvent('keydown', {{code: 'ArrowUp'}}));
          for (let k = 0; k < 200 && document.getElementById('time').textContent === t0; k++) await sleep(25);
          window.dispatchEvent(new KeyboardEvent('keyup', {{code: 'ArrowUp'}}));

          // Pause -> Steuerung auf Steuerkreuz wechseln -> D-Pad prüfen -> zurück auf Stick
          document.getElementById('bMenu').click(); await sleep(60);
          const pCard = document.querySelector('#pause .card').getBoundingClientRect();
          const gBtn = document.getElementById('pGhost').getBoundingClientRect();
          ok(pCard.top >= -1 && pCard.bottom <= H + 1 && gBtn.height >= 44 && document.getElementById('pFb').getBoundingClientRect().height >= 44, '[{label}] Pause-Card inkl. Geist-Toggle & Feedback passt in Viewport');
          document.getElementById('pCtrl').click(); await sleep(40);
          document.getElementById('pResume').click(); await sleep(60);
          const dpVis = !document.getElementById('dpad').hidden;
          const dpBtns = [...document.querySelectorAll('#dpad .dp')].map(b => b.getBoundingClientRect());
          ok(dpVis && dpBtns.every(r => r.width >= 40 && r.height >= 38 && r.bottom <= H + 1), '[{label}] Steuerkreuz sichtbar & ergonomisch im Viewport');
          document.getElementById('bMenu').click(); await sleep(40);
          document.getElementById('pCtrl').click(); await sleep(40);
          document.getElementById('pMenu').click(); await sleep(80);
          ok(document.documentElement.scrollWidth <= W + 1, '[{label}] Kein horizontaler Überlauf');
          return out;
        }})()""",
        await_promise=True,
    )

    extra = []
    if capture_shots:
        cdp.navigate(f"{base}/tests/ui.html")
        for _ in range(60):
            if cdp.eval_js("typeof window.playLevel === 'function'"):
                break
            time.sleep(0.15)

        # Screenshot: Erststart-Anleitung
        cdp.eval_js("EV('menu(); openTutModal();')", await_promise=True)
        time.sleep(0.12)
        cdp.screenshot("tutorial_v21.png")
        cdp.eval_js("EV('closeTutModal();')")

        # Slot-Automat testen & Screenshot vault_slot_v21.png
        slot_res = cdp.eval_js(
            """(async () => {
              EV('ensureVaultToday(); save.vault.tokens = Math.max(1, save.vault.tokens); openVaultModal("slot");');
              const tokBefore = EV('save.vault.tokens');
              const gBefore = EV('totalGadgets()');
              document.getElementById('slotSpin').click();
              await new Promise(r => setTimeout(r, 1100));
              return { tokAfter: EV('save.vault.tokens'), tokBefore, gAfter: EV('totalGadgets()'), gBefore, msg: document.getElementById('slotMsg').textContent };
            })()""",
            await_promise=True,
        )
        cdp.screenshot("vault_slot_v21.png")
        extra.append([
            slot_res["tokAfter"] == slot_res["tokBefore"] - 1 and slot_res["gAfter"] > slot_res["gBefore"],
            f"Slot-Automat dreht, zieht 1 Token & vergibt Gadget(s) ({slot_res['gBefore']}->{slot_res['gAfter']}, '{slot_res['msg']}')",
        ])

        # Karten-Memory testen & Screenshot vault_memory_v21.png
        mem_res = cdp.eval_js(
            """(async () => {
              EV('save.vault.tokens = 1; setVaultTab("mem");');
              document.getElementById('memStart').click();
              await new Promise(r => setTimeout(r, 80));
              const cards = document.querySelectorAll('#memGrid .mcard');
              const i0 = 0;
              const matchIdx = EV('memState.cards.findIndex((c,i) => i !== 0 && c.id === memState.cards[0].id)');
              cards[i0].click(); await new Promise(r => setTimeout(r, 60));
              cards[matchIdx].click(); await new Promise(r => setTimeout(r, 100));
              return { matched: EV('memState.matched'), count: cards.length, msg: document.getElementById('memMsg').textContent };
            })()""",
            await_promise=True,
        )
        cdp.screenshot("vault_memory_v21.png")
        extra.append([
            mem_res["count"] == 6 and mem_res["matched"] == 1,
            f"Tresor-Memory 3×2 deckt Karten auf & erkennt Paar ('{mem_res['msg']}')",
        ])
        cdp.eval_js("document.getElementById('vaultClose').click();")

        # Editor-Flow & v2 Re-Import / v1 Backcompat / XSS-Fuzz / Achievements / Ghost
        extra2 = cdp.eval_js(
            """(async () => {
              const out = [];
              const ok = (c, m) => out.push([!!c, m]);
              EV('menu()');
              document.getElementById('importBtn').click();
              document.getElementById('tabBuild').click();
              await new Promise(r => setTimeout(r, 80));
              EV('ed.tool="+"; edPaintCell(2,3,true); ed.tool="1"; edPaintCell(2,7,true); ed.tool="2"; edPaintCell(6,3,true); ed.hold=true; $("edHold").classList.add("on"); ed.tool="A"; edPaintCell(4,4,true); ed.tool="a"; edPaintCell(2,8,true);');
              await new Promise(r => setTimeout(r, 80));

              const built = EV('buildEditorLevel()');
              ok(!built.err && built.code.length > 10, 'Editor exportiert validen v2-Code');
              const dec2 = EV('decodeLevelCode("#c=' + built.code + '")');
              ok(!!dec2.level && dec2.level.map.join('').includes('+') && dec2.level.map.join('').includes('1') && dec2.level.map.join('').includes('2') && dec2.level.links.A.hold === 120, 'v2 Re-Import erhält +, 1, 2 und hold:120');

              const v1Code = EV('encodeLevelCode(LEVELS[0])');
              const dec1 = EV('decodeLevelCode("#c=' + v1Code + '")');
              ok(!!dec1.level && dec1.level.name === EV('LEVELS[0].name'), 'v1-Code bleibt 100% abwärtskompatibel');

              const bad1 = EV('decodeLevelCode("#c=kaputt")');
              const bad2 = EV('decodeLevelCode("#c=<script>alert(1)<\\\\/script>")');
              const halfWarp = EV('decodeLevelCode(b64uEncode(new TextEncoder().encode(JSON.stringify({v:2,n:"X",th:4,t:10,p:0,c:1,m:["#####","#P1D#","#.S.#","#...#","#####"],l:{},d:[]}))))');
              ok(!!bad1.err && !!bad2.err && !!halfWarp.err, 'XSS-/Fuzz- & halbe Teleporter-Codes sauber abgewiesen');

              document.getElementById('edPlay').click();
              await new Promise(r => setTimeout(r, 80));
              ok(EV('levelKind === "custom" && mode === "ready"'), 'Editor „Testen“ startet Custom-Tresor');
              ok(EV('!!save.ach.vault_architect'), 'Trophäe „Tresor-Architekt“ freigeschaltet');

              await playLevel(0);
              const gJson = EV('JSON.stringify(save.ghost[0] || [])');
              ok(gJson.length > 20 && gJson.length < 2048, 'Bestzeit-Geist gespeichert (' + gJson.length + ' Bytes < 2048)');
              ok(EV('!!save.ach.first_heist && !!save.ach.perfect_crew && !!save.ach.blitz'), 'Trophäen first_heist, perfect_crew & blitz freigeschaltet');

              // Tages-Quest „Erster Bruch heute“ (q_win) ist nach L1-Sieg abholbar!
              EV('menu(); openVaultModal("quest");');
              const claimBtn = document.querySelector('#questList button[data-qid="q_win"]');
              const tokPreClaim = EV('save.vault.tokens');
              if (claimBtn) claimBtn.click();
              ok(!!claimBtn && EV('save.vault.tokens') === tokPreClaim + 1, 'Tages-Quest q_win nach Sieg abholbar (+1 Token)');
              document.getElementById('vaultClose').click();

              // Gadget-Leiste, Verbrauch & Fairness-Regel beim Sieg prüfen
              EV('save.inv.time = 2; save.inv.shield = 1; load(0);');
              await new Promise(r => setTimeout(r, 60));
              const gbVis = !document.getElementById('gadgetBar').hidden;
              document.querySelector('#gadgetBar button[data-gid="time"]').click();
              const armedOk = EV('armedGadget === "time"');
              EV('armed = true; input = () => [0, -1];');
              await new Promise(r => setTimeout(r, 140));
              EV('input = () => [0, 0];');
              ok(gbVis && armedOk && EV('activeGadget === "time" && save.inv.time === 1 && sim.limit === L.loop + CELL_BONUS'), 'Gadget-Gürtel aktiviert Chrono +3s & verbraucht genau 1 Ladung');

              // Fairness-Test: Daily-Sieg mit Gadget darf KEIN ⚡ Blitz-Coup / 3. Stern vergeben
              EV('delete save.daily.done[todayKey()]; save.inv.shield = 1; loadDaily(0);');
              EV('runUsedGadget = true; sim.got = sim.got.map(() => true); sim.tick = 180; win();');
              await new Promise(r => setTimeout(r, 980));
              const gbCls = document.getElementById('goldBadge').className;
              const dBest = EV('(save.daily.done[todayKey()] && save.daily.done[todayKey()].best) || 0');
              const dStars = EV('(save.daily.done[todayKey()] && save.daily.done[todayKey()].stars) || 0');
              ok(gbCls === 'gadget' && dStars === 3 && dBest >= 1e9, 'Fairness: Gadget-Sieg sperrt 3. Stern & Blitz-Coup (stars=' + dStars + ', best=' + dBest + ')');

              // Ghost-Toggle im Pause-Menü
              EV('load(0)');
              const beforeG = EV('save.showGhost');
              EV('openPause()'); document.getElementById('pGhost').click();
              ok(EV('save.showGhost') === !beforeG, 'Pause-Toggle schaltet Bestzeit-Geist um');
              document.getElementById('pGhost').click(); document.getElementById('pResume').click();

              return out;
            })()""",
            await_promise=True,
        )
        extra.extend(extra2)

        # Screenshot: Level 15 („Zeitherr“) mit neuen klaren Barrieren & Gadget-Gürtel
        cdp.eval_js(
            """(async () => {
              EV('save.inv.time = 2; save.inv.shield = 1; save.inv.trace = 1; save.ctrl = "stick"; load(14);');
              await new Promise(r => setTimeout(r, 150));
            })()""",
            await_promise=True,
        )
        cdp.screenshot("gameplay_barriers_v21.png")

        # Screenshot: Level 12 mit aktivem Steuerkreuz (D-Pad)
        cdp.eval_js(
            """(async () => {
              EV('save.ctrl = "dpad"; load(11); updateCtrlUI();');
              await new Promise(r => setTimeout(r, 150));
            })()""",
            await_promise=True,
        )
        cdp.screenshot("dpad_v21.png")

        # Playtest-Feedback: Zähler, Bericht, Zwischenablage (abgefangen, damit die echte unberührt bleibt) & Normalisierung
        fb = cdp.eval_js(
            """(async () => {
              const out = [], ok = (c, m) => out.push([!!c, m]);
              let clip = null, fail = false;
              Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText: t => fail ? Promise.reject(new Error('zu')) : (clip = t, Promise.resolve()) } });
              EV('save.pt = {}; save.ctrl = "stick"; menu();');
              document.getElementById('fbBtn').click(); await new Promise(r => setTimeout(r, 30));
              ok(clip === null, 'Feedback: ohne Spielrunde wird nichts kopiert');
              await playLevel(1);
              const row = EV('JSON.stringify(save.pt)');
              ok(row === '{"c1":{"a":2,"r":1,"w":1,"g":0,"s":2,"d":0}}', 'Feedback: Zähler nach Level 2 exakt (' + row + ')');
              EV('menu()'); document.getElementById('fbBtn').click(); await new Promise(r => setTimeout(r, 30));
              ok(clip && clip.includes('L2 Zu zweit: 2 Versuche, 1 Rewind, 1 Sieg'), 'Feedback: lesbarer Bericht in der Zwischenablage');
              ok(clip.length < 1500 && !/http|@|\\d{4}-\\d\\d/.test(clip), 'Feedback: kompakt, ohne Links, Adressen oder Datum (' + clip.length + ' Zeichen)');
              const real = document.execCommand; let used = ''; fail = true;
              document.execCommand = c => { used = document.activeElement.value; return c === 'copy'; };
              await EV('copyFeedback()'); document.execCommand = real;
              ok(used === clip && !document.querySelector('body > textarea'), 'Feedback: Ersatzweg ohne Clipboard-Rechte');
              EV('save.pt = {c1:{a:3.7,w:-4,boese:9}, "<img>":{a:1}, d2:5}; normalizeSave();');
              ok(EV('JSON.stringify(save.pt)') === '{"c1":{"a":3,"r":0,"w":0,"g":0,"s":0,"d":0}}', 'Feedback: kaputter Spielstand wird bereinigt');
              EV('save.pt = {}'); delete navigator.clipboard;
              return out;
            })()""",
            await_promise=True,
        )
        extra.extend(fb)

        # v2.2 Regression: Slot-Mid-Spin-Close (0 Token-Verlust) & Memory-Mid-Mismatch-Close (kein Freeze)
        reg_v22 = cdp.eval_js(
            """(async () => {
              const out = [];
              const ok = (c, m) => out.push([!!c, m]);

              EV('save.ctrl = "stick"; menu(); save.vault.tokens = 1; openVaultModal("slot");');
              const gBefore = EV('totalGadgets()');
              document.getElementById('slotSpin').click();
              await new Promise(r => setTimeout(r, 50));
              document.getElementById('vaultClose').click();
              await new Promise(r => setTimeout(r, 60));
              ok(EV('totalGadgets()') > gBefore && EV('save.vault.tokens === 0'), 'v2.2 Slot-Mid-Spin-Close schreibt Gewinn trotzdem gut (kein Token-Verlust)');

              EV('clearMemTimer(); memState = {active:false,cards:[],open:[],tries:0,matched:0,lock:false,won:[]}; save.vault.tokens = 1; openVaultModal("mem"); renderMemGrid(); renderVaultUI();');
              document.getElementById('memStart').click();
              await new Promise(r => setTimeout(r, 60));
              const misIdx = EV('memState.cards.findIndex((c,i) => i !== 0 && c.id !== memState.cards[0].id)');
              const grid = document.getElementById('memGrid');
              grid.children[0].click(); await new Promise(r => setTimeout(r, 40));
              grid.children[misIdx].click(); await new Promise(r => setTimeout(r, 40));
              document.getElementById('vaultClose').click();
              await new Promise(r => setTimeout(r, 40));
              EV('openVaultModal("mem");');
              ok(EV('!memState.lock && !memState.cards[0].open && !memState.cards[' + misIdx + '].open'), 'v2.2 Memory-Mid-Mismatch-Close klappt Karten sauber zurück');
              document.getElementById('vaultClose').click();
              return out;
            })()""",
            await_promise=True,
        )
        extra.extend(reg_v22)

        # v2.2 Result-Card Screenshot (2-Zeilen-Buttons inkl. Replay-Link) & Live-Replay-Link (#r=...)
        cdp.eval_js("playLevel(1).then(() => new Promise(r => setTimeout(r, 250)))", await_promise=True)
        cdp.screenshot("result_v22.png")
        rp_info = cdp.eval_js(
            """(async () => {
              const code = EV('encodeReplayCode(lastResult)');
              const dec = EV('decodeReplayCode("#r=' + code + '")');
              const bad = EV('decodeReplayCode("#r=kaputt")');
              if (dec.replay) { EV('startReplayWatch(' + JSON.stringify(dec.replay) + ')'); EV('rp = 40; A = B = replay[40];'); }
              await new Promise(r => setTimeout(r, 120));
              const vis = !document.getElementById('watchBar').hidden && EV('mode === "watch"');
              return { okCode: !!code && code.length > 20, okDec: !!dec.replay, okBad: !!bad.err, vis };
            })()""",
            await_promise=True,
        )
        cdp.screenshot("replay_v22.png")
        play_from_rp = cdp.eval_js("document.getElementById('wPlay').click(); EV('mode === \"ready\" && clones.length === 0 && $(\"watchBar\").hidden')")
        extra.append([
            rp_info["okCode"] and rp_info["okDec"] and rp_info["okBad"] and rp_info["vis"] and bool(play_from_rp),
            f"v2.2 Live-Replay-Link (#r=...) Roundtrip, Kino-Modus & „Selbst knacken!“ ({rp_info}, play={play_from_rp})",
        ])

        # v2.2 Desktop D-Pad thumbZone-Check (1024x768)
        cdp.call("Emulation.setDeviceMetricsOverride", {"width": 1024, "height": 768, "deviceScaleFactor": 1, "mobile": False})
        dt_ok = cdp.eval_js(
            """(async () => {
              EV('save.ctrl = "dpad"; load(11); updateCtrlUI(); resize();');
              await new Promise(r => setTimeout(r, 100));
              const st = document.getElementById('stage'), r = st.getBoundingClientRect();
              const mb = Number(st.dataset.mapBottom || 0), tz = Number(st.dataset.thumbZone || 0);
              EV('save.ctrl = "stick";');
              return { ok: tz >= 96 && (r.height - mb) >= 95, tz, gap: Math.round(r.height - mb) };
            })()""",
            await_promise=True,
        )
        cdp.call("Emulation.setDeviceMetricsOverride", {"width": width, "height": height, "deviceScaleFactor": dpr, "mobile": True})
        extra.append([dt_ok["ok"], f"v2.2 Desktop D-Pad (1024×768) reserviert thumbZone ({dt_ok['tz']}px, gap={dt_ok['gap']}px)"])

    errs = []
    for ok, msg in checks + extra:
        say(f"{'OK    ' if ok else 'FEHLER'} {msg}", flush=True)
        if not ok:
            errs.append(msg)
    return errs


def run_browser_job(base, name, fn):
    """Startet einen eigenen Browser für einen Testteil und gibt (Zeilen, Fehler, Sekunden) zurück."""
    _out.buf = []
    t0 = time.time()
    errors = []
    debug_port = free_port()
    tmpdir = tempfile.mkdtemp(prefix="chrono-heist-")
    proc = subprocess.Popen(
        [
            find_chrome(), "--headless=new", f"--remote-debugging-port={debug_port}",
            "--disable-gpu", "--no-first-run", "--no-default-browser-check",
            "--disable-background-timer-throttling", "--disable-renderer-backgrounding",
            f"--user-data-dir={tmpdir}", "about:blank",
        ],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    cdp = None
    try:
        ws_url = None
        for _ in range(75):
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{debug_port}/json/list", timeout=2) as r:
                    tabs = json.loads(r.read().decode("utf-8"))
                    page = next((t for t in tabs if t.get("type") == "page" and t.get("webSocketDebuggerUrl")), None)
                    if page:
                        ws_url = page["webSocketDebuggerUrl"]
                        break
            except Exception:
                pass
            time.sleep(0.2)
        if not ws_url:
            raise RuntimeError("Headless Chrome Debug-Port nicht erreichbar.")
        cdp = CDPClient(ws_url)
        cdp.call("Runtime.enable")
        cdp.call("Page.enable")
        cdp.call("Emulation.setDeviceMetricsOverride", {"width": 390, "height": 844, "deviceScaleFactor": 3, "mobile": True})
        errors.extend(fn(cdp, base))
        for e in cdp.errors:
            say(f"FEHLER {e}")
            errors.append(e)
        if not cdp.errors:
            say("OK     0 JS-Exceptions und 0 Console-Errors in diesem Teil")
    except Exception as e:  # ein abgestürzter Teil muss den Gesamtlauf rot machen
        say(f"FEHLER {name} abgebrochen: {e}")
        errors.append(f"{name} abgebrochen: {e}")
        for e2 in cdp.errors if cdp else []:
            say(f"FEHLER {e2}")
            errors.append(e2)
    finally:
        if cdp:
            cdp.close()
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
        shutil.rmtree(tmpdir, ignore_errors=True)
    return _out.buf, errors, time.time() - t0


def job_page(path, title, timeout):
    def run(cdp, base):
        say(f"\n=== {title} (/tests/{path}) ===")
        cdp.navigate(f"{base}/tests/{path}")
        return wait_for_done(cdp, path, timeout=timeout)
    return run


def load_ui_bot(cdp, base):
    """Lädt tests/ui.html. Hängt das Laden, wird es einmal sichtbar wiederholt; danach ist es ein Fehler."""
    state = ""
    for attempt in (1, 2):
        cdp.navigate(f"{base}/tests/ui.html")
        for _ in range(100):
            if cdp.eval_js("typeof window.playLevel === 'function'"):
                return
            time.sleep(0.1)
        state = cdp.eval_js("location.href + ' · ' + document.readyState + ' · ' + document.body.innerText.slice(0, 120)")
        say(f"HINWEIS tests/ui.html hängt beim Laden (Versuch {attempt}): {state}")
    raise RuntimeError(f"window.playLevel in tests/ui.html nicht geladen: {state}")


def job_ui(shard):
    def run(cdp, base):
        say(f"\n=== 4. UI-Bot-Tests (/tests/ui.html, Teil {shard + 1}/{UI_SHARDS}) ===")
        # Einfache Pixeldichte genügt hier: geprüft wird das Spiel, nicht das Bild.
        cdp.call("Emulation.setDeviceMetricsOverride", {"width": 390, "height": 844, "deviceScaleFactor": 1, "mobile": True})
        load_ui_bot(cdp, base)
        plays = [("Level", "playLevel", i) for i in range(cdp.eval_js("LEVELS.length"))]
        plays += [("Daily", "playDaily", i) for i in range(cdp.eval_js("DAILY_LEVELS.length"))]
        errs = []
        for kind, fn, idx in plays[shard::UI_SHARDS]:
            row = cdp.eval_js(f"window.{fn}({idx})", await_promise=True)
            ok = row["mode"] == "result" and row["stars"] == 7 and row["gold"]
            say(f"{'OK    ' if ok else 'FEHLER'} {kind} {row['level']} („{row['name']}“): mode={row['mode']}, Sterne={row['stars']}/7, Gold={row['gold']}, {row['title']}")
            if not ok:
                errs.append(f"UI {kind} {row['level']}: {row}")
        return errs
    return run


def job_flow(width, height):
    """Erstspieler-Weg, Sieges-Inszenierung, Heist-Serie, schneller Neustart und reduzierte Bewegung."""
    label = f"{width}x{height}"

    def run(cdp, base):
        say(f"\n=== 6. Einstieg, Game-Feel & Heist-Serie ({label}) ===")
        cdp.call("Emulation.setDeviceMetricsOverride", {"width": width, "height": height, "deviceScaleFactor": 1, "mobile": True})
        load_ui_bot(cdp, base)
        helpers = """
          const out = [], ok = (c, m) => out.push([!!c, m]), $id = i => document.getElementById(i), H = innerHeight, WW = innerWidth;
          const sleep = ms => new Promise(r => setTimeout(r, ms));
          const until = async f => { const t0 = performance.now(); while (!EV(f)) { if (performance.now() - t0 > 20000) throw new Error('Zeit um: ' + f); await sleep(8); } };
          // Ergebniskarte fährt ein: erst messen, wenn sie wirklich steht
          const settled = async () => { await sleep(30); await Promise.all(document.querySelector('#result .card').getAnimations().map(a => a.finished.catch(() => {}))); };
          const vis = i => { const e = $id(i); return !!e && e.getClientRects().length > 0; };
          const fits = i => { const r = $id(i).getBoundingClientRect(); return r.width >= 44 && r.height >= 44 && r.left >= -1 && r.right <= WW + 1 && r.bottom <= H + 1; };
          let small = where => { const bad = [...document.querySelectorAll('button')].filter(b => b.getClientRects().length && getComputedStyle(b).visibility !== 'hidden').map(b => {
              const r = b.getBoundingClientRect(), a = getComputedStyle(b, '::after'), g = b.classList.contains('gchip') ? [4, 10] : [0, 0];
              return [b.id || b.className || b.textContent, r.width + g[0], r.height + g[1], r.left, r.right]; }).filter(([, w, h, l, r]) => w < 43.9 || h < 43.9 || l < -1 || r > WW + 1);
            ok(!bad.length, 'Alle Tasten >= 44px und im Bild: ' + where + (bad.length ? ' ' + JSON.stringify(bad.slice(0, 4)) : '')); };
          const checkBtn = small, holder = 'button,.ach-item,.card';
          const text = where => { const bad = []; for (const e of document.querySelectorAll('button,button *,.card *')) {
              if (!e.getClientRects().length || ![...e.childNodes].some(n => n.nodeType === 3 && n.data.trim())) continue;
              const box = e.closest(holder).getBoundingClientRect(), rg = document.createRange(); rg.selectNodeContents(e); const r = rg.getBoundingClientRect();
              if (r.right > box.right + 1 || r.left < box.left - 1 || r.right > WW + 1 || (getComputedStyle(e).overflowX === 'hidden' && (r.right > e.getBoundingClientRect().right + 1 || r.bottom > e.getBoundingClientRect().bottom + 1))) bad.push(e.textContent.trim().slice(0, 30)); }
            ok(!bad.length, 'Kein Text abgeschnitten: ' + where + (bad.length ? ' ' + JSON.stringify(bad.slice(0, 4)) : '')); };
          small = where => { checkBtn(where); text(where); };
        """
        rows = cdp.eval_js("(async () => {" + helpers + r"""
          ok(['startBtn', 'helpBtn'].every(vis) && !['lv', 'dailyBtn', 'vaultBtn', 'achBtn', 'importBtn', 'fbBtn', 'heatBtn'].some(vis), 'Erstspieler-Menü: nur Startknopf und Hilfe');
          ok(fits('startBtn') && $id('startBtn').getBoundingClientRect().height >= 56, 'Startknopf groß und im Bild');
          $id('startBtn').click(); await sleep(60);
          ok(EV('mode==="ready"&&li===0') && !vis('tutModal'), 'Ein Tipp, und Level 1 läuft ohne Textfenster');
          const clear = () => { const c = $id('coach').getBoundingClientRect(), s = $id('stage').getBoundingClientRect(), y = s.top + EV('OY+(L.portal.y-17)*S'); return c.bottom <= y + 1 && c.left >= 0 && c.right <= WW; };
          ok(vis('coach') && /Diamanten/.test($id('coach').textContent) && clear(), 'Level 1: Hinweis sichtbar, Portal bleibt frei');
          ok(!vis('rew') && !vis('bUndo') && fits('bRetry'), 'Level 1: nur „Nochmal“ in der Fußleiste');
          let p = playLevel(0); await until('sim.holder===0'); await sleep(20);
          ok(/Portal/.test($id('coach').textContent), 'Level 1: Hinweis wechselt nach dem Diamanten');
          ok(EV('punch.k>0&&motes.length>0&&glowG>0'), 'Diamant-Fang: Kamerastoß, Funkenspur und Glanz');
          await until('mode==="won"'); ok(!vis('coach') && EV('wonT<26'), 'Portal-Zeitlupe läuft an');
          await p;
          ok(!vis('rShareRow') && !vis('rNews') && !vis('giftBtn') && !$id('achToast').classList.contains('on'), 'Erster Sieg: nur Sterne und Weiter');
          const ds = [...document.querySelectorAll('#goals div')].map(d => parseFloat(d.style.getPropertyValue('--d'))), gd = parseFloat($id('goldBadge').style.getPropertyValue('--d'));
          ok(ds[0] < ds[1] && ds[1] < ds[2] && ds[2] < gd && gd < 1.2, 'Sterne nacheinander, Blitz-Coup zuletzt (' + [...ds, gd].join(' / ') + ' s)');
          EV('menu()'); ok(vis('startBtn') && /Klon/.test($id('startBtn').textContent) && vis('fbBtn'), 'Menü nach Level 1: führt zum ersten Klon, Feedback erreichbar');
          p = playLevel(1); await until('(mode==="ready"||mode==="run")&&!clones.length&&li===1'); await sleep(20);
          ok(/Schalter/.test($id('coach').textContent) && clear(), 'Level 2: Hinweis auf den Schalter, Portal frei');
          await until('sim.press[0]&&!clones.length'); await sleep(20); ok(/Rewind/.test($id('coach').textContent), 'Level 2: Hinweis auf Rewind');
          await until('clones.length===1&&!!spawn'); ok(EV('!!spawn&&ringFx.length>=3') && /Das bist du/.test($id('coach').textContent), 'Klon löst sich sichtbar aus dir');
          await p; await settled();
          ok(vis('giftBtn') && fits('giftBtn') && fits('rNext') && fits('rAgain'), 'Nach dem ersten Klon: Tresor-Geschenk auf der Ergebniskarte');
          $id('giftBtn').click(); await sleep(40); ok(vis('vaultModal') && EV('save.vault.tokens>=1'), 'Geschenk öffnet den Slot mit Gratis-Token');
          $id('vaultClose').click(); EV('menu()'); await sleep(40);
          ok(['lv', 'dailyBtn', 'vaultBtn', 'achBtn', 'importBtn', 'fbBtn', 'heatBtn'].every(vis) && !vis('startBtn'), 'Danach ist das volle Menü frei');
          ok($id('achToast').classList.contains('on') && /TROPHÄEN/.test($id('achToast').textContent), 'Trophäen kommen gebündelt im Menü');
          EV('load(2)'); ok(!$id('achToast').classList.contains('on'), 'Trophäen-Meldung verdeckt nie ein laufendes Level');
          ok(EV('ORDER.length===LEVELS.length&&new Set(ORDER).size===LEVELS.length&&ORDER.every((i,k)=>lvNo(i)===k+1)'), 'Spielreihenfolge enthält jedes Level genau einmal');
          EV('menu()'); const nums = [...document.querySelectorAll('#lv button[data-i] > span:first-child')].map(e => parseInt(e.textContent));
          ok(nums.every((n, k) => n === k + 1), 'Menü zählt lückenlos 1 bis ' + nums.length);
          const chain = []; let i = 0; while (i !== undefined && chain.length < 40) { chain.push(i); i = EV('nextLv(' + i + ')'); }
          ok(chain.length === EV('LEVELS.length') && chain.indexOf(15) === chain.indexOf(5) - 1 && chain.indexOf(16) === chain.indexOf(8) - 1 && chain.indexOf(17) === chain.indexOf(13) - 1, '„Weiter“ führt durch alle Level, Flow-Level sitzen vor Übergabe, Coup und Quanten-Sprung');
          return out; })()""", await_promise=True)
        rows += cdp.eval_js("(async () => {" + helpers + r"""
          EV('window.fin=async(i,o={})=>{load(i);sim.got=sim.got.map((_,k)=>o.loot!==false);runUsedGadget=!!o.gadget;clones=Array.from({length:o.cl===undefined?L.par:o.cl},()=>({p:sim.rec,bait:false}));sim.tick=o.t||100;win();};window.resetHeat=()=>{save.heat={n:0,best:0,day:"",done:[],risk:""};save.best={};save.daily.done={};save.vault.tokens=0;for(const q of save.vault.quests)q.claimed=true;}');
          const heat = () => EV('JSON.stringify([save.heat.n,save.heat.risk,save.vault.tokens])');
          EV('resetHeat()'); for (const k of [0, 1, 2]) await EV('fin(' + k + ')');
          ok(heat() === '[3,"",1]', 'Serie: 3 saubere Siege geben 1 Token ' + heat());
          await EV('fin(2)'); ok(heat() === '[3,"",1]', 'Serie: Wiederholung am selben Tag zählt nicht doppelt');
          await EV('fin(2,{loot:false})'); ok(heat() === '[3,"",1]', 'Serie: Üben in schon gezählten Leveln schadet nicht');
          EV('load(3);sim.over="laser";mode="hit";hold=1;'); await until('mode==="ready"'); ok(heat() === '[3,"",1]', 'Serie: Scheitern kostet nichts');
          await EV('fin(3,{loot:false})'); ok(heat() === '[3,"c3",1]', 'Serie: unsauberer Sieg lässt sie wackeln');
          await until('mode==="result"'); ok($id('rAgain').textContent === 'Serie retten' && $id('rAgain').classList.contains('hot') && vis('rNews'), 'Serie: „Serie retten“ wird angeboten');
          await EV('fin(3)'); ok(heat() === '[4,"",1]', 'Serie: sauber nachgespielt ist sie gerettet');
          await EV('fin(4,{gadget:true})'); ok(heat() === '[4,"c4",1]', 'Serie: Gadget-Sieg zählt nicht als sauber');
          await EV('fin(5,{loot:false})'); ok(heat() === '[0,"",1]', 'Serie: zweiter unsauberer Sieg woanders beendet sie');
          EV('save.heat={n:9,best:9,day:todayKey(),done:[],risk:""}'); await EV('fin(6)'); ok(heat() === '[10,"",3]', 'Serie: 10er-Marke gibt 2 Token');
          EV('customLevel={...LEVELS[0],ready:false};loadLevel(customLevel,"custom",-1);sim.got=[true];win()'); ok(heat() === '[10,"",3]', 'Serie: eigene Tresore zählen nicht');
          EV('save.heat={n:-3,best:"x",done:[1,"c1"],risk:7};normalizeSave()'); ok(EV('JSON.stringify(save.heat)') === '{"n":0,"best":0,"done":["c1"],"risk":"","day":""}', 'Serie: kaputter Spielstand wird bereinigt');

          EV('resetHeat()'); await EV('fin(2,{t:Math.round(LEVELS[2].gold*60)+11})'); await until('mode==="result"'); await settled();
          ok($id('goldBadge').textContent === 'Nur 0,19 s zu Gold. Jetzt knacken!' && $id('rAgain').textContent === 'Gold holen' && $id('rAgain').classList.contains('hot'), 'Knapp an Gold vorbei: „' + $id('goldBadge').textContent + '“');
          const card = document.querySelector('#result .card').getBoundingClientRect(); EV('toast("Probe")'); await sleep(250); const tr = $id('toast').getBoundingClientRect();
          ok(card.top >= 0 && ['rShare', 'rReplay', 'rAgain', 'rNext'].every(fits), 'Ergebniskarte vollständig im Bild, Knöpfe >= 44px');
          ok(tr.bottom <= card.top + 1 || tr.bottom < $id('rShare').getBoundingClientRect().top, 'Meldungen verdecken keine Ergebnis-Knöpfe');
          ok(['goldBadge', 'rNews'].every(i => $id(i).getBoundingClientRect().height <= 46), 'Blitz-Coup- und Serien-Zeile bleiben einzeilig');
          await EV('fin(2,{t:Math.round(LEVELS[2].gold*60)+90})'); await until('mode==="result"'); ok(!$id('rAgain').classList.contains('hot') && $id('rAgain').textContent === 'Nochmal', 'Weit daneben: kein falscher Alarm');
          await EV('fin(2,{gadget:true,t:Math.round(LEVELS[2].gold*60)+5})'); await until('mode==="result"'); ok($id('goldBadge').className === 'gadget', 'Gadget-Sieg bekommt keinen Gold-Ansporn');
          await EV('fin(2)'); await until('mode==="result"'); ok(/Neue Bestzeit, 6,72 s schneller/.test($id('rText').textContent), 'Neue Bestzeit nennt den Vorsprung („' + $id('rText').textContent + '“)');
          dispatchEvent(new KeyboardEvent('keydown', { code: 'KeyR' })); ok(EV('mode==="ready"&&li===2'), 'Taste R startet vom Ergebnis sofort neu');

          EV('load(5);sim.holder=0;sim.pl.x=140;sim.pl.y=60;sim.over="timeout";showCaught(true)'); ok($id('cTitle').textContent === 'So knapp!' && /0,5 s bis zum Portal/.test($id('cText').textContent), 'Zeit um mit Diamant: zeigt, wie wenig gefehlt hat');
          EV('load(5);sim.over="timeout";showCaught(true)'); ok($id('cTitle').textContent === 'Zeit um!', 'Zeit um ohne Diamant: normale Meldung');

          const run = async (n) => { EV('load(1);input=()=>[1,0]'); await until('mode==="run"&&hist.length>' + n); EV('input=()=>[0,0]'); };
          const steps = async () => EV('(()=>{let c=0;while(mode==="rewind"||mode==="hit"){tick();c++;if(c>200)break;}return c;})()');
          await run(60); EV('pressRetry()'); const r1 = await steps(); ok(r1 <= 16 && EV('mode==="ready"&&!clones.length'), 'Neustart in ' + r1 + ' Ticks (vorher 44)');
          await run(60); EV('sim.over="laser";mode="hit";hold=12'); const r2 = await steps(); ok(r2 <= 28 && EV('mode==="ready"'), 'Nach Lasertreffer wieder spielbereit in ' + r2 + ' Ticks (vorher 70)');
          await run(60); EV('pressRewind()'); const r3 = await steps(); ok(r3 <= 31 && EV('clones.length===1'), 'Rewind mit Klon in ' + r3 + ' Ticks (vorher 44)');
          EV('load(1);input=()=>[1,0]'); await until('mode==="run"&&hist.length>60'); EV('input=()=>[0,0];pressRewind()'); dispatchEvent(new KeyboardEvent('keydown', { code: 'ArrowUp' })); const r4 = await steps(); dispatchEvent(new KeyboardEvent('keyup', { code: 'ArrowUp' }));
          ok(r4 <= 2 && EV('clones.length===1'), 'Neue Eingabe überspringt das Zurückspulen (' + r4 + ' Tick)');
          return out; })()""", await_promise=True)
        rows += cdp.eval_js("(async () => {" + helpers + r"""
          EV('save.stars={0:7,1:7};save.heat={n:3,best:3,day:"",done:[],risk:""};save.pt={c0:{a:1,r:0,w:1,g:0,s:1,d:0}};menu()'); small('Menü');
          EV('openAchModal()'); small('Trophäen'); EV('$("achModal").hidden=true;openTutModal()'); small('Anleitung'); EV('closeTutModal()');
          for (const t of ['slot', 'mem', 'quest']) { EV('openVaultModal("' + t + '")'); small('Tresor ' + t); }
          $id('vaultClose').click(); $id('importBtn').click(); small('Code laden'); $id('tabBuild').click(); await sleep(30); small('Editor'); $id('importModal').hidden = true;
          EV('save.inv={time:1,shield:2,trace:1,slow:1};load(1)'); small('Spielfeld mit Gadgets');
          const covered = []; for (let i = 0; i < EV('LEVELS.length'); i++) for (const cl of [0, 1]) { EV('load(' + i + ');clones=' + (cl ? '[{p:sim.rec,bait:false}]' : '[]') + ';begin()');
            const g = $id('gadgetBar').getBoundingClientRect(), s = $id('stage').getBoundingClientRect();
            if (!vis('gadgetBar') || g.bottom > s.top + EV('OY+T*S') + 1 || EV('OY+L.h*T*S>H+1')) covered.push(i + (cl ? 'k' : '')); }
          ok(!covered.length, 'Gadget-Leiste verdeckt in keinem Level Portal oder Beute' + (covered.length ? ': ' + covered.join(', ') : ''));
          EV('save.ctrl="dpad";load(1);clones=[{p:sim.rec,bait:false}];begin()'); small('Spielfeld mit Steuerkreuz und Klon'); EV('save.ctrl="stick";save.inv={time:0,shield:0,trace:0,slow:0};load(1);openPause()'); small('Pause'); EV('closePause()');
          EV('load(5);sim.over="timeout";showCaught(true)'); small('Zeit um'); await EV('fin(3)'); await until('mode==="result"'); await sleep(1500); small('Ergebnis'); // erst nach dem Blitz-Coup-Knall messen
          return out; })()""", await_promise=True)
        load_ui_bot(cdp, base)  # frische Seite: der Bot hatte die Eingabe übernommen
        rows += cdp.eval_js("(async () => {" + helpers + r"""
          EV('save.stars={0:7,1:7}');
          EV('window.quests=buildDailyQuests;window.dkey=todayKey;save.heat={n:0,best:0,day:"",done:[],risk:""};menu()');
          const badDays = []; for (const tech of [0, 1]) { EV('save.stars[11]=' + tech); for (let i = 0; i < 1500; i++) { const k = dkey(new Date(2026, 11, 25 + i)), ids = quests(k).map(q => q.id); if (ids.length !== 3 || ids.some(x => !x) || new Set(ids).size !== 3) badDays.push(k); } }
          ok(!badDays.length, 'Quests: an 1500 Tagen immer 3 verschiedene ' + badDays.slice(0, 3).join(', '));
          EV('{const q=buildDailyQuests(todayKey());q[0].claimed=true;q[0].prog=1;save.vault.date=todayKey();save.vault.quests=[q[0],{...q[1]},{...q[1]}];normalizeSave();ensureVaultToday()}');
          ok(EV('save.vault.quests.length===3&&new Set(save.vault.quests.map(q=>q.id)).size===3&&save.vault.quests[0].claimed'), 'Quests: beschädigte Tagesliste wird repariert, Abgeholtes bleibt');

          $id('importBtn').click(); $id('tabBuild').click(); await sleep(40);
          const cx = new MouseEvent('contextmenu', { bubbles: true, cancelable: true }), cx2 = new MouseEvent('contextmenu', { bubbles: true, cancelable: true });
          $id('importInput').dispatchEvent(cx); $id('stage').dispatchEvent(cx2);
          ok(!cx.defaultPrevented && cx2.defaultPrevented && getComputedStyle($id('importInput')).userSelect !== 'none', 'Code-Feld: Einfügen per Kontextmenü möglich, Spielfeld bleibt geschützt');
          EV('ed.drones=[]'); [...document.querySelectorAll('#edPal button')].find(b => b.dataset.tool === '@').click();
          const cv = $id('edCv'), q = cv.getBoundingClientRect(), d = cv.dataset, pt = { bubbles: true, clientX: q.left + +d.ox + 4.5 * d.cell, clientY: q.top + +d.oy + 7.5 * d.cell, pointerId: 1 };
          cv.dispatchEvent(new PointerEvent('pointerdown', pt)); cv.dispatchEvent(new PointerEvent('pointerup', pt));
          EV('{const o=Sim.prototype.step;let n=0;window.unguard=()=>{Sim.prototype.step=o};Sim.prototype.step=function(a,b){if(this.over&&++n>5000)throw new Error("Endlosschleife");return o.call(this,a,b);}}');
          $id('edPlay').click(); await sleep(40); dispatchEvent(new KeyboardEvent('keydown', { code: 'ArrowLeft' })); await until('mode==="caught"'); dispatchEvent(new KeyboardEvent('keyup', { code: 'ArrowLeft' }));
          $id('cYes').click(); await until('mode==="ready"&&clones.length===1');
          const b = $id('bar').getBoundingClientRect(), bp = { bubbles: true, clientX: b.left + b.width / 2, clientY: b.top + 2, pointerId: 2 };
          $id('bar').dispatchEvent(new PointerEvent('pointerdown', bp)); $id('bar').dispatchEvent(new PointerEvent('pointerup', bp));
          ok(EV('L.drones.length===1&&scrubTick>0&&scrubHist.length===L.loop+1'), 'Klon-Vorschau friert nicht ein, wenn eine Drohne den Start sieht'); EV('unguard()');

          const today = EV('dailyLevelIndex(todayKey())'), other = (today + 1) % 7;
          EV('save.daily={done:{},streak:0,lastDate:""};watchMeta={k:"d",i:' + other + '}'); $id('wPlay').click(); EV('sim.got=sim.got.map(()=>true);sim.tick=100;win()');
          ok(EV('L.name===DAILY_LEVELS[' + other + '].name&&!Object.keys(save.daily.done).length'), 'Fremdes Tages-Replay zählt nicht als heutiger Tages-Coup');
          EV('watchMeta={k:"d",i:' + today + '}'); $id('wPlay').click(); EV('sim.got=sim.got.map(()=>true);sim.tick=100;win()'); ok(EV('!!save.daily.done[todayKey()]&&save.daily.streak===1'), 'Heutiges Tages-Replay zählt weiterhin');
          EV('{const y=yesterdayKey(),v=dayBefore(y);save.daily={done:{[v]:{stars:7,best:100}},streak:5,lastDate:v};loadDaily();dailyKey=y;sim.got=sim.got.map(()=>true);sim.tick=100;win()}');
          ok(EV('save.daily.streak===6&&save.daily.lastDate===yesterdayKey()') && EV('dayBefore("2027-03-01")==="2027-02-28"&&dayBefore("2027-01-01")==="2026-12-31"'), 'Tagesserie übersteht einen Sieg nach Mitternacht');
          EV('save.heat={n:7,best:7,day:yesterdayKey(),done:["d9"],risk:"d9"};menu()'); ok(EV('save.heat.n===7&&!save.heat.risk'), 'Heist-Serie: Wackeln am gestrigen Tages-Coup verfällt');
          EV('save.heat={n:7,best:7,day:yesterdayKey(),done:["c3"],risk:"c3"};menu()'); ok(EV('save.heat.risk==="c3"'), 'Heist-Serie: Wackeln an einem Kampagnen-Level bleibt');

          EV('save.vault.tokens=2;openVaultModal("slot")'); $id('slotSpin').click(); await sleep(120); const spun = EV('slotBusy'); $id('vaultClose').click(); EV('openVaultModal("slot")');
          ok(spun && !/laufen/.test($id('slotMsg').textContent) && [0, 1, 2].every(i => $id('reel' + i).classList.contains('win')), 'Slot zeigt nach Abbruch das Ergebnis („' + $id('slotMsg').textContent + '“)'); $id('vaultClose').click();

          EV('menu()'); location.hash = 'c=' + EV('encodeLevelCode({...LEVELS[1],ready:false})'); await until('levelKind==="custom"&&mode==="ready"'); ok(!vis('menu'), 'Geteilter Link öffnet sich auch im schon offenen Spiel');
          history.replaceState(null, '', location.pathname + '?src=qr&ref=x'); EV('menu();$("toast").textContent="";bootFromUrl()'); ok($id('toast').textContent === '' && EV('mode==="menu"'), 'Fremde Link-Zusätze lösen keine Fehlermeldung aus');
          history.replaceState(null, '', location.pathname);
          return out; })()""", await_promise=True)
        cdp.call("Emulation.setEmulatedMedia", {"features": [{"name": "prefers-reduced-motion", "value": "reduce"}]})
        load_ui_bot(cdp, base)
        rows += cdp.eval_js("(async () => {" + helpers + r"""
          ok(EV('calm') === true, 'Reduzierte Bewegung wird erkannt');
          const p = playLevel(1); let moved = false; const t0 = performance.now();
          while (EV('mode') !== 'result' && performance.now() - t0 < 20000) { if (EV('punch.k>0||motes.length>0||!!spawn')) moved = true; await sleep(8); }
          await p; ok(!moved, 'Reduzierte Bewegung: kein Kamerastoß, keine Funkenspur, kein Klon-Versatz');
          const an = ['#result .card', '#goals .on svg', '#goldBadge'].map(q => getComputedStyle(document.querySelector(q)).animationName);
          ok(an.every(a => a === 'none'), 'Reduzierte Bewegung: Ergebniskarte steht sofort (' + an.join(', ') + ')');
          return out; })()""", await_promise=True)
        errs = []
        for good, msg in rows:
            say(f"{'OK    ' if good else 'FEHLER'} [{label}] {msg}")
            if not good:
                errs.append(f"[{label}] {msg}")
        return errs
    return run


def job_viewport(width, height, dpr, shots):
    return lambda cdp, base: run_viewport_audit(cdp, base, width, height, dpr, capture_shots=shots)


def main():
    t0 = time.time()
    all_errors = check_static() + check_www_build()
    http_port = free_port()
    httpd = QuietServer(("127.0.0.1", http_port), functools.partial(QuietHandler, directory=ROOT))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{http_port}"

    jobs = [("test.html", job_page("test.html", "2. Logik-, Gold-, Chrono- & Daily-Tests", 210))]
    jobs += [("Audit 390x844", job_viewport(390, 844, 3, True))]  # die längsten Teile zuerst
    jobs += [(f"UI-Bot Teil {k + 1}", job_ui(k)) for k in range(UI_SHARDS)]
    jobs += [
        ("Einstieg & Serie 390x844", job_flow(390, 844)),
        ("Einstieg & Serie 360x640", job_flow(360, 640)),
        ("Einstieg & Serie 320x568", job_flow(320, 568)),
        ("Audit 360x640", job_viewport(360, 640, 2, False)),
        ("personas.html", job_page("personas.html", "3. KI-Persona-, Regressions- & Daumen-Tests", 150)),
    ]
    only = sys.argv[1] if len(sys.argv) > 1 else ""
    if only:  # nur zum Entwickeln: python -u tests/run_all.py "Einstieg"
        jobs = [j for j in jobs if only.lower() in j[0].lower()]
        if not jobs:
            say(f"Kein Testteil passt zu „{only}“.")
            return 2
    workers = int(os.environ.get("CHRONO_TEST_WORKERS") or max(1, min(8, os.cpu_count() or 2)))
    say(f"\n{len(jobs)} Browser-Teile, bis zu {workers} gleichzeitig …")
    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {pool.submit(run_browser_job, base, name, fn): name for name, fn in jobs}
            for fut in concurrent.futures.as_completed(futures):
                lines, errs, secs = fut.result()
                say("\n".join(lines))
                say(f"--- {futures[fut]}: {'FEHLER' if errs else 'grün'} in {secs:.0f} s")
                all_errors.extend(errs)
    finally:
        httpd.shutdown()
        httpd.server_close()

    say("\n===========================================")
    if all_errors:
        say(f"FEHLGESCHLAGEN: {len(all_errors)} Problem(e) nach {time.time() - t0:.0f} s:")
        for e in all_errors:
            say(f"  - {e}")
        return 1
    if only:
        say(f"TEILLAUF „{only}“ grün ({time.time() - t0:.0f} s). Für einen Commit zählt nur der Volltest ohne Argument.")
        return 0
    say(f"ALLE PRÜFUNGEN BESTANDEN (0 Fehler, {time.time() - t0:.0f} s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
