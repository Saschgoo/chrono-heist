#!/usr/bin/env python3
"""Kopiert ausschließlich die Produktions-Assets in das Capacitor-Verzeichnis www/."""
import os
import shutil

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WWW = os.path.join(ROOT, "www")
FILES = ("index.html", "sw.js", "manifest.webmanifest")


def main():
    if os.path.exists(WWW):
        shutil.rmtree(WWW)
    os.makedirs(WWW, exist_ok=True)
    for rel in FILES:
        shutil.copy2(os.path.join(ROOT, rel), os.path.join(WWW, rel))
    shutil.copytree(os.path.join(ROOT, "icons"), os.path.join(WWW, "icons"))
    print(f"OK: www/ aktualisiert ({', '.join(FILES)}, icons/)")


if __name__ == "__main__":
    main()
