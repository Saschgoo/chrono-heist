#!/usr/bin/env python3
"""Vollautomatischer End-to-End-, Editor- & Ergonomie-Testläufer für Chrono Heist v2.0."""
import base64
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
SHOT_DIR = r"C:\Users\sasch\.gemini\antigravity\brain\cdb40479-a874-4f86-bb32-75024fba2a10\scratch"
CHROME_CANDIDATES = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
]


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
        print(f"OK     Screenshot gespeichert: {out}", flush=True)

    def close(self):
        self.ws.close()


def png_size(path):
    with open(path, "rb") as f:
        data = f.read(24)
    if len(data) < 24 or data[:8] != b"\x89PNG\r\n\x1a\n" or data[12:16] != b"IHDR":
        return None
    return struct.unpack("!II", data[16:24])


def check_static():
    print("\n=== 1. Statische App- & Asset-Prüfung (v2.0) ===", flush=True)
    errs = []
    with open(os.path.join(ROOT, "index.html"), "r", encoding="utf-8") as f:
        html = f.read()
    with open(os.path.join(ROOT, "sw.js"), "r", encoding="utf-8") as f:
        sw = f.read()
    with open(os.path.join(ROOT, "capacitor.config.json"), "r", encoding="utf-8") as f:
        cap = json.load(f)
    with open(os.path.join(ROOT, "manifest.webmanifest"), "r", encoding="utf-8") as f:
        man = json.load(f)
    checks = [
        ("Keine Google-Fonts-Referenz", "fonts.googleapis.com" not in html),
        ("viewport-fit=cover vorhanden", "viewport-fit=cover" in html),
        ("sw.js registriert & v6 Cache", "sw.js" in html and "chrono-heist-v6" in sw),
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
        ("Gold-Bestzeiten >= 22", html.count("gold:") >= 22),
        ("Kein unsicheres eval( in index.html", "eval(" not in html),
    ]
    for label, ok in checks:
        print(f"{'OK    ' if ok else 'FEHLER'} {label}", flush=True)
        if not ok:
            errs.append(label)

    for rel in ("manifest.webmanifest", "capacitor.config.json", "package.json"):
        try:
            with open(os.path.join(ROOT, rel), "r", encoding="utf-8") as f:
                json.load(f)
            print(f"OK     {rel} ist valides JSON", flush=True)
        except Exception as e:
            print(f"FEHLER {rel}: {e}", flush=True)
            errs.append(rel)

    for rel, expected in ((os.path.join("icons", "icon-192.png"), (192, 192)), (os.path.join("icons", "icon-512.png"), (512, 512))):
        sz = png_size(os.path.join(ROOT, rel)) if os.path.isfile(os.path.join(ROOT, rel)) else None
        ok = sz == expected
        print(f"{'OK    ' if ok else 'FEHLER'} {rel} PNG {sz} == {expected}", flush=True)
        if not ok:
            errs.append(f"{rel} ({sz})")
    return errs


def wait_for_done(cdp, label, timeout=180):
    t0 = time.time()
    while time.time() - t0 < timeout:
        done = cdp.eval_js("window.done || null")
        if done is not None:
            errs = []
            for ok, msg in done:
                print(f"{'OK    ' if ok else 'FEHLER'} {msg}", flush=True)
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
    print(f"\n=== 5. E2E-, Editor- & Ergonomie-Audit (/index.html, {label}) ===", flush=True)
    cdp.call("Emulation.setDeviceMetricsOverride", {"width": width, "height": height, "deviceScaleFactor": dpr, "mobile": True})
    cdp.navigate(f"{base}/index.html")
    cdp.eval_js("localStorage.removeItem('chrono-heist-1');")
    cdp.navigate(f"{base}/index.html")
    for _ in range(50):
        if cdp.eval_js("document.querySelectorAll('#lv button[data-i]').length === 15"):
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
          ok(document.querySelectorAll('#lv button[data-i]').length === 15, '[{label}] 15 Level-Buttons');
          ok(document.getElementById('progPill').textContent.includes('/45 ★'), '[{label}] Fortschritts-Pill zeigt X/45 ★');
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

          // Erststart-Anleitung beim Klick auf Level 1 (bei frischem Save)
          document.getElementById('lv').querySelector('button[data-i="0"]').click(); await sleep(80);
          const tutOpen = !document.getElementById('tutModal').hidden;
          const tutCard = document.querySelector('#tutModal .card').getBoundingClientRect();
          ok(tutOpen && tutCard.top >= -1 && tutCard.bottom <= H + 1, '[{label}] Erststart-Anleitung öffnet & passt in Viewport (' + Math.round(tutCard.top) + '..' + Math.round(tutCard.bottom) + ')');
          document.getElementById('tutGo').click(); await sleep(90);
          ok(document.getElementById('tutModal').hidden && document.getElementById('menu').hidden, '[{label}] Anleitung „Los gehts!“ startet Level 1');

          const stEl = document.getElementById('stage'), stR = stEl.getBoundingClientRect();
          const mb = Number(stEl.dataset.mapBottom || 0), sc = Number(stEl.dataset.scale || 1);
          ok(stR.height - mb >= {thumb_min} - 1, '[{label}] Daumen-Freiraum >= {thumb_min}px (' + Math.round(stR.height - mb) + 'px)');
          ok(40 * sc >= 20, '[{label}] Kachelgröße >= 20px (' + (40 * sc).toFixed(1) + 'px)');
          window.dispatchEvent(new KeyboardEvent('keydown', {{code: 'ArrowUp'}})); await sleep(100); window.dispatchEvent(new KeyboardEvent('keyup', {{code: 'ArrowUp'}}));

          // Pause -> Steuerung auf Steuerkreuz wechseln -> D-Pad prüfen -> zurück auf Stick
          document.getElementById('bMenu').click(); await sleep(60);
          const pCard = document.querySelector('#pause .card').getBoundingClientRect();
          const gBtn = document.getElementById('pGhost').getBoundingClientRect();
          ok(pCard.top >= -1 && pCard.bottom <= H + 1 && gBtn.height >= 44, '[{label}] Pause-Card inkl. Geist-Toggle passt in Viewport');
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
        cdp.eval_js("EV('menu(); openTutModal(null);')", await_promise=True)
        time.sleep(0.12)
        cdp.screenshot("tutorial_v21.png")
        cdp.eval_js("EV('closeTutModal(false);')")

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
        print(f"{'OK    ' if ok else 'FEHLER'} {msg}", flush=True)
        if not ok:
            errs.append(msg)
    return errs


def main():
    all_errors = check_static()
    http_port = free_port()
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", http_port), functools.partial(QuietHandler, directory=ROOT))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{http_port}"

    debug_port = free_port()
    tmpdir = tempfile.mkdtemp(prefix="chrono-heist-v2-")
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
        for _ in range(40):
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{debug_port}/json/list", timeout=2) as r:
                    tabs = json.loads(r.read().decode("utf-8"))
                    page = next((t for t in tabs if t.get("type") == "page" and t.get("webSocketDebuggerUrl")), None)
                    if page:
                        ws_url = page["webSocketDebuggerUrl"]
                        break
            except Exception:
                time.sleep(0.2)
        if not ws_url:
            raise RuntimeError("Headless Chrome Debug-Port nicht erreichbar.")

        cdp = CDPClient(ws_url)
        cdp.call("Runtime.enable")
        cdp.call("Page.enable")
        cdp.call("Emulation.setDeviceMetricsOverride", {"width": 390, "height": 844, "deviceScaleFactor": 3, "mobile": True})

        print("\n=== 2. Logik-, Gold-, Chrono- & Daily-Tests (/tests/test.html) ===", flush=True)
        cdp.navigate(f"{base}/tests/test.html")
        all_errors.extend(wait_for_done(cdp, "test.html", timeout=210))

        print("\n=== 3. KI-Persona-, Regressions- & Daumen-Tests (/tests/personas.html) ===", flush=True)
        cdp.navigate(f"{base}/tests/personas.html")
        all_errors.extend(wait_for_done(cdp, "personas.html", timeout=150))

        print("\n=== 4. Vollständige UI-Bot-Tests (/tests/ui.html, 22 Level) ===", flush=True)
        cdp.navigate(f"{base}/tests/ui.html")
        for _ in range(100):
            if cdp.eval_js("typeof window.playLevel === 'function'"):
                break
            time.sleep(0.15)
        else:
            raise RuntimeError("window.playLevel in tests/ui.html nicht geladen")

        lv_count = cdp.eval_js("LEVELS.length")
        for idx in range(lv_count):
            row = cdp.eval_js(f"window.playLevel({idx})", await_promise=True)
            ok = row["mode"] == "result" and row["stars"] == 7 and row["gold"]
            print(f"{'OK    ' if ok else 'FEHLER'} Level {row['level']}: mode={row['mode']}, Sterne={row['stars']}/7, Gold={row['gold']}, {row['title']}", flush=True)
            if not ok:
                all_errors.append(f"UI Level {row['level']}: {row}")

        d_count = cdp.eval_js("DAILY_LEVELS.length")
        for idx in range(d_count):
            row = cdp.eval_js(f"window.playDaily({idx})", await_promise=True)
            ok = row["mode"] == "result" and row["stars"] == 7 and row["gold"]
            print(f"{'OK    ' if ok else 'FEHLER'} Daily {row['level']} („{row['name']}“): mode={row['mode']}, Sterne={row['stars']}/7, Gold={row['gold']}", flush=True)
            if not ok:
                all_errors.append(f"UI Daily {row['level']}: {row}")

        all_errors.extend(run_viewport_audit(cdp, base, 390, 844, 3, capture_shots=True))
        all_errors.extend(run_viewport_audit(cdp, base, 360, 640, 2, capture_shots=False))

        if cdp.errors:
            print("\n=== Browser Runtime-/Console-Fehler ===", flush=True)
            for e in cdp.errors:
                print(f"FEHLER {e}", flush=True)
                all_errors.append(e)
        else:
            print("\nOK     0 JS-Exceptions und 0 Console-Errors über alle Seiten & Viewports", flush=True)
    finally:
        if cdp:
            cdp.close()
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
        httpd.shutdown()
        httpd.server_close()
        shutil.rmtree(tmpdir, ignore_errors=True)

    print("\n===========================================", flush=True)
    if all_errors:
        print(f"FEHLGESCHLAGEN: {len(all_errors)} Problem(e):", flush=True)
        for e in all_errors:
            print(f"  - {e}", flush=True)
        return 1
    print("ALLE PRÜFUNGEN BESTANDEN (0 Fehler)", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
