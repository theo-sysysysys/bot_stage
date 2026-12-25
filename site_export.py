"""Export des données du site statique : docs/jobs.json (offres actives) et docs/health.json (santé des scrapers).

Le site est public : on n'y écrit que des informations d'annonces, jamais les justifications de l'IA ni le profil.
"""

import hashlib
import json
import re
from datetime import timedelta
from pathlib import Path

from offers import TARGET, canonical_url, parse_date, parse_title, location_tier

DOCS_DIR = Path(__file__).with_name("docs")
JOBS_FILE = DOCS_DIR / "jobs.json"
HEALTH_FILE = DOCS_DIR / "health.json"
# Textes rédigés par l'IA à partir du profil : jamais écrits dans un fichier suivi par Git
PRIVATE_FIELDS = ("justification", "lettre_motivation", "conseils_cv")
# Un site en panne, ou reporté à un prochain passage, garde ses dernières offres connues pendant ce délai
STALE_GRACE = timedelta(days=30)
# Un site qui répond sans rien lister a peut-être vraiment fermé ses offres : délai plus court
EMPTY_GRACE = timedelta(days=7)
ZONES = {"paca": "PACA", "france": "France", "international": "International", "": "Non précisée"}

def job_id(url):
    return hashlib.sha1(canonical_url(url).encode("utf-8")).hexdigest()[:12]

def offer_record(company, url, title, location, analysis, score, published_at, first_seen, fresh_at, checked_at):
    clean_title = parse_title(title)[0]
    return {
        "id": job_id(url), "title": clean_title, "company": company["name"], "sector": company["sector"],
        "location": location, "zone": ZONES[location_tier(location)],
        "start_date": analysis["start"] or None, "start_status": analysis["status"],
        "rentree_2027": analysis["status"] == TARGET,
        "duration": analysis["duration"] or None, "score": score,
        "published_at": published_at, "first_seen": first_seen, "fresh_at": fresh_at,
        "checked_at": checked_at, "unverified_days": 0, "url": url,
    }

def _read(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return default

def _write(path, data):
    # Écriture atomique : le site ne lit jamais un fichier à moitié écrit
    path.parent.mkdir(exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)

def without_private(record):
    return {k: v for k, v in record.items() if k not in PRIVATE_FIELDS}

def merge_active(fresh_by_company, unavailable, now):
    """Offres de ce passage + dernières offres connues des sites non lus. `unavailable` : {entreprise: délai de garde}.

    Les offres gardées portent `unverified_days`, le nombre de jours entiers depuis leur dernière vérification.
    """
    records = [r for offers in fresh_by_company.values() for r in offers]
    for old in _read(JOBS_FILE, {}).get("jobs", []):
        checked = parse_date(old.get("checked_at"))
        if old["company"] in unavailable and checked and now - checked <= unavailable[old["company"]]:
            records.append({**old, "unverified_days": max(0, (now - checked).days)})
    unique = {r["id"]: r for r in reversed(records)}
    return sorted(unique.values(), key=lambda r: (-r["score"], r["company"], r["title"], r["id"]))

def export_jobs(records, now):
    records = [without_private(r) for r in records]
    _write(JOBS_FILE, {"generated_at": now.isoformat(timespec="seconds"), "count": len(records), "jobs": records})

# --------------------------------------------------------------------------- santé des scrapers

def error_kind(message):
    m = re.search(r"HTTP (\d{3})", message)
    if m:
        return m.group(1)
    if re.search(r"(?i)time-?out", message):
        return "timeout"
    if re.search(r"(?i)net::|réseau|connection|resolve", message):
        return "réseau"
    return "autre"

def load_health():
    """Dernier état connu de chaque scraper : {entreprise: {status, last_ok, tried_at, ...}}."""
    return {s["company"]: s for s in _read(HEALTH_FILE, {}).get("scrapers", [])}

def export_health(results, companies, now):
    """results : {entreprise: {status, message, analyzed, matched, seconds}} ; les autres gardent leur dernier état."""
    previous = load_health()
    stamp = now.isoformat(timespec="seconds")
    scrapers = []
    for c in companies:
        old, r = previous.get(c["name"], {}), results.get(c["name"])
        if r is None:
            if old:
                scrapers.append(old)
            continue
        if r["status"] == "postponed":       # non interrogé : ni en erreur, ni vide
            scrapers.append({"analyzed": 0, "matched": 0, "seconds": 0, "checked_at": None, "last_ok": None, "tried_at": None,
                             "failures": 0, **old, "company": c["name"], "sector": c["sector"], "source": c.get("ats") or "site web",
                             "status": "postponed", "error": None, "message": r["message"]})
            continue
        ok = r["status"] == "ok"
        scrapers.append({
            "company": c["name"], "sector": c["sector"], "source": c.get("ats") or "site web",
            # « vide » : le site répond mais aucune offre n'est lue, souvent signe d'une page modifiée
            "status": "error" if not ok else "ok" if r["analyzed"] else "empty",
            "error": None if ok else error_kind(r["message"]),
            "message": None if ok else re.sub(r"^\w*Error: ", "", r["message"])[:160],
            "analyzed": r["analyzed"], "matched": r["matched"], "seconds": round(r["seconds"]),
            "checked_at": stamp, "tried_at": stamp, "last_ok": stamp if ok and r["analyzed"] else old.get("last_ok"),
            "failures": 0 if ok else old.get("failures", 0) + 1,
        })
    count = lambda s: sum(1 for x in scrapers if x["status"] == s)
    kinds = {}
    for x in scrapers:
        if x["error"]:
            kinds[x["error"]] = kinds.get(x["error"], 0) + 1
    summary = {"total": len(scrapers), "ok": count("ok"), "empty": count("empty"), "error": count("error"),
               "postponed": count("postponed"), "by_error": kinds}
    _write(HEALTH_FILE, {"generated_at": stamp, "summary": summary, "scrapers": scrapers})
    return summary
