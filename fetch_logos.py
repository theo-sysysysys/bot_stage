#!/usr/bin/env python3
"""Télécharge dans docs/logos/ le logo des entreprises de companies.json qui n'en ont pas encore.

À lancer à la main après l'ajout d'une entreprise : python3 fetch_logos.py
Les logos sont hébergés avec le site : aucun service tiers ne voit qui consulte quoi, et un logo absent donne
une vraie erreur 404, que le site remplace par les initiales de l'entreprise.
"""

import json
import struct
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).parent
LOGOS_DIR = ROOT / "docs" / "logos"
SOURCES = ("https://www.google.com/s2/favicons?domain={}&sz=128", "https://icons.duckduckgo.com/ip3/{}.ico")
PNG = b"\x89PNG\r\n\x1a\n"

# Icônes unies ou illisibles une fois réduites : les initiales sont plus parlantes
SKIP = {"bpifrance.fr", "caissedesdepots.fr", "kpmg.com"}

def width(data):
    """Largeur d'une image PNG, ou d'un JPEG tel que le service les renvoie (toujours grands). 0 pour les autres formats."""
    if data.startswith(PNG) and len(data) > 24:
        return struct.unpack(">I", data[16:20])[0]
    return 128 if data.startswith(b"\xff\xd8\xff") else 0

def best_logo(domain):
    """Plus grande image trouvée, d'au moins 16 pixels. Enregistrée en .png : le navigateur reconnaît le format au contenu. Les services répondent 404 quand ils ne connaissent pas le site."""
    found = []
    for host in (domain, f"www.{domain}"):
        for source in SOURCES:
            try:
                request = urllib.request.Request(source.format(host), headers={"User-Agent": "Mozilla/5.0"})
                with urllib.request.urlopen(request, timeout=15) as r:
                    found.append(r.read())
            except OSError:
                continue
        if found and max(map(width, found)) >= 48:
            break
    best = max(found, key=width, default=b"")
    return best if width(best) >= 16 else None

def main():
    companies = json.loads((ROOT / "companies.json").read_text(encoding="utf-8"))
    LOGOS_DIR.mkdir(parents=True, exist_ok=True)
    missing = sorted({c["domain"] for c in companies if c["domain"] not in SKIP and not (LOGOS_DIR / f"{c['domain']}.png").exists()})
    with ThreadPoolExecutor(8) as pool:
        for domain, logo in zip(missing, pool.map(best_logo, missing)):
            if logo:
                (LOGOS_DIR / f"{domain}.png").write_bytes(logo)
            print(f"{'✅' if logo else '➖'} {domain}" + ("" if logo else " : aucun logo, le site affichera les initiales"))

if __name__ == "__main__":
    main()
