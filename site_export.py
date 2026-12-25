"""Export des données du site statique : docs/jobs.json (offres actives) et docs/health.json (santé des scrapers).

Le site est public : on n'y écrit que des informations d'annonces, jamais les justifications de l'IA ni le profil.
"""

import hashlib
import json
import re
from datetime import timedelta
from pathlib import Path

import scoring_rules as rules
from offers import OVER_30_DAYS, TARGET, canonical_url, countries_of, is_older_than_year, parse_date, parse_title, location_tier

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

# Un résumé public décrit le poste. Dès qu'il parle du candidat, de sa candidature ou de sa note, il est écarté.
SUMMARY_MAX_CHARS = 180
_PRIVATE_SUMMARY_RE = re.compile(
    r"(?i)\b(candidat\w*|candidate|applicant|[ée]tudiant\w*|profil\w*|parcours(?! (?:clients?|d.achat|utilisateurs?|voyageurs?|patients?|digital))|ad[ée]quation|correspond\w* (?:à|a|aux?|bien)|lettre|cv|motivation"
    r"|justification|not[ée]e? \d|score|\d+ ?/ ?10|(?:ton|ta|tes|votre|vos|son profil|tu|vous|your|you|je|mon|ma|mes)"
    r"|" + "|".join(PRIVATE_FIELDS) + r")\b|@|https?:|www\.|\d{2}(?:[ .]?\d{2}){4}")

def public_summary(text):
    """Résumé du poste prêt à publier, ou "" s'il contient autre chose que la description des missions."""
    text = " ".join(re.sub(r"<[^>]*>|[*_`#]", " ", str(text or "")).split()) if isinstance(text, str) else ""
    if not text or _PRIVATE_SUMMARY_RE.search(text):
        return ""
    if len(text) > SUMMARY_MAX_CHARS:
        cut = text[:SUMMARY_MAX_CHARS]
        end = max(cut.rfind(". "), cut.rfind("! "))
        text = cut[:end + 1] if end >= 60 else cut[:cut.rfind(" ")].rstrip(" ,;:-") + "…"
    return text

def job_id(url):
    return hashlib.sha1(canonical_url(url).encode("utf-8")).hexdigest()[:12]

def date_fields(posted, first_seen, now, discovered=None):
    """Dates publiques d'une offre. `discovered` : date de découverte, si l'offre est vraiment nouvelle pour le bot.

    « Plus de 30 jours » n'est pas une date : published_at reste vide et published_approx vaut "30+".
    """
    over_30 = posted == OVER_30_DAYS
    exact = None if over_30 else posted or None
    return {"published_at": exact, "published_approx": OVER_30_DAYS if over_30 else None,
            "older_than_year": is_older_than_year(exact, now), "first_seen": first_seen,
            "fresh_at": None if over_30 else exact or discovered}

def company_fields(company):
    return {"company": company["name"], "sector": company["sector"], "company_domain": company.get("domain")}

def offer_record(company, url, title, location, analysis, score, dates, checked_at, role_summary=""):
    clean_title = parse_title(title)[0]
    return {
        "id": job_id(url), "title": clean_title, **company_fields(company),
        "location": location, "countries": countries_of(location), "zone": ZONES[location_tier(location)],
        "start_date": analysis["start"] or None, "start_status": analysis["status"],
        "rentree_2027": analysis["status"] == TARGET,
        "duration": analysis["duration"] or None, **score,
        "role_summary": public_summary(role_summary) or None, **dates, "checked_at": checked_at, "unverified_days": 0, "url": url,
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

def kept_records(unavailable, now):
    """Dernières offres connues des sites non lus. `unavailable` : {entreprise: délai de garde}.

    Elles portent `unverified_days`, le nombre de jours entiers depuis leur dernière vérification.
    """
    records = []
    for old in _read(JOBS_FILE, {}).get("jobs", []):
        checked = parse_date(old.get("checked_at"))
        if old["company"] in unavailable and checked and now - checked <= unavailable[old["company"]]:
            records.append({**old, "unverified_days": max(0, (now - checked).days)})
    return records

def score_fields(score, source, rating):
    """Champs publics de la note : raisons = libellés de scoring_rules.py, jamais un texte de l'IA."""
    return {"score": score, "score_source": source, "score_points": rating["points"], "score_reasons": rating["reasons"],
            "end_of_studies_only": rules.FIN_ETUDES["label"] in rating["eliminated"]}

def sort_records(records):
    """À note égale, le total de points non plafonné départage (même ordre que docs/app.js)."""
    unique = {r["id"]: r for r in reversed(records)}
    return sorted(unique.values(), key=lambda r: (-r["score"], -r.get("score_points", 0), r["company"], r["title"], r["id"]))

def export_jobs(records, now, ai_model=None):
    """`ai_model` : modèle utilisé par le bot, repris par le bouton « Résumer (IA) » du site."""
    records = [without_private(r) for r in records]
    _write(JOBS_FILE, {"generated_at": now.isoformat(timespec="seconds"), "count": len(records), "ai_model": ai_model, "jobs": records})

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
        if c.get("manual"):                  # fermé aux robots : un lien à ouvrir soi-même, ni erreur ni site vide
            scrapers.append({"company": c["name"], "sector": c["sector"], "source": "lien", "status": "manual", "error": None,
                             "message": c["reason"], "url": c["url"], "analyzed": 0, "matched": 0, "seconds": 0,
                             "checked_at": None, "tried_at": None, "last_ok": None, "failures": 0})
            continue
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
    summary = {"total": len(scrapers) - count("manual"), "manual": count("manual"), "ok": count("ok"), "empty": count("empty"), "error": count("error"),
               "postponed": count("postponed"), "by_error": kinds}
    _write(HEALTH_FILE, {"generated_at": stamp, "summary": summary, "scrapers": scrapers})
    return summary
