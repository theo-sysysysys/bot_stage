#!/usr/bin/env python3
"""Veille stratégique des offres de stage / césure sur les portails carrières d'entreprise.

À chaque passage :
  1. lit les entreprises de companies.json (API ATS dans ats_connectors.py, sites web dans browser_scrapers.py) ;
  2. garde les stages, écarte ceux qui commencent avant juillet 2027, note les autres sur 10 (offers.py) ;
  3. exporte docs/jobs.json et docs/health.json, lus par le site GitHub Pages (site_export.py) ;
  4. n'envoie sur Slack que les « pépites », si SLACK_WEBHOOK_URL est défini.

Usage : python3 job_watcher.py [--dry-run] [--no-ai] [nom d'entreprise ...]
        python3 job_watcher.py --recap | --weekly
"""

import json
import multiprocessing as mp
import os
import queue
import re
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote

from ai_evaluator import GEMINI_MODEL, GeminiUnavailable, evaluate_job_with_gemini
from ats_connectors import ENRICHERS, Http, RateLimitError, fetch_company, fetch_description, lane_of
from browser_scrapers import worker
from offers import (EXCLUDED, LOCATION_TIERS, OVER_30_DAYS, PARIS, TARGET, UNKNOWN, analysis_of, canonical_url, countries_of,
                    detect_start, final_note, fingerprint, is_match, location_from_title, location_tier, parse_date, parse_title,
                    rate_offer, utc_now, _norm_city)
from site_export import (EMPTY_GRACE, STALE_GRACE, ZONES, company_fields, date_fields, export_health, export_jobs, kept_records,
                         load_health, offer_record, public_summary, score_fields, sort_records, without_private)

# --------------------------------------------------------------------------- configuration

SEEN_FILE = Path(__file__).with_name("seen_jobs.json")
STATS_FILE = Path(__file__).with_name("run_stats.json")
STATS_RETENTION = timedelta(days=60)
COMPANY_TIMEOUT_S = 120
PARALLEL = 4                    # navigateurs simultanés
API_PARALLEL = 10               # appels ATS simultanés
WORKDAY_BATCH = int(os.environ.get("WORKDAY_BATCH", "5"))   # portails Workday interrogés par passage, à tour de rôle
WORKDAY_PAUSE_S = 10            # pause entre deux portails Workday
MEMORY_EXPIRY = timedelta(days=150)
ANALYSIS_VERSION = 2            # à incrémenter si la lecture des descriptions change : elles seront relues
MAX_AI_PER_RUN = int(os.environ.get("MAX_AI_PER_RUN", "25"))
AI_MIN_SCORE = 6                # Gemini ne relit que les offres déjà jugées pertinentes par les règles
AI_INTERVAL_S = float(os.environ.get("GEMINI_INTERVAL_S", "13"))    # soit moins de 5 appels par minute (offre gratuite)
AI_MAX_S = 600                  # temps total accordé à Gemini par passage ; le reste suit au passage suivant
# "pepites" (défaut) : seulement les offres exceptionnelles · "off" : aucun message
SLACK_MODE = os.environ.get("SLACK_MODE", "pepites").strip().lower() or "pepites"
PEPITE_MIN_SCORE = 9
RECAP_WINDOW = timedelta(hours=24)
WEEKLY_WINDOW = timedelta(days=7)
RECAP_HOUR = 20

# "manual": true dans companies.json : site fermé aux robots, jamais interrogé, affiché comme lien à consulter
TARGETS = json.loads(Path(__file__).with_name("companies.json").read_text(encoding="utf-8"))
HTTP = Http()                   # partagé par tout le passage : un blocage Workday vaut aussi pour les descriptions à la demande


# --------------------------------------------------------------------------- collecte

def workday_rotation(targets, health):
    """(entreprises à interroger, portails Workday reportés) : seuls passent les WORKDAY_BATCH portails les plus anciens.

    On trie sur la dernière tentative (tried_at), égale à la dernière lecture tant que tout va bien. Un portail qui
    vient d'échouer rejoint ainsi la fin de la file, au lieu de la bloquer en tête à chaque passage.
    """
    def last_try(t):
        h = health.get(t["name"], {})
        if h.get("source", "workday") != "workday":          # connecteur changé : son ancien état ne compte pas
            return ""
        return h.get("tried_at") or h.get("last_ok") or ""   # jamais lu : en premier
    workday = sorted((t for t in targets if t.get("ats") == "workday"), key=last_try)
    return [t for t in targets if t.get("ats") != "workday"] + workday[:WORKDAY_BATCH], workday[WORKDAY_BATCH:]

def _run_api(targets, wants_detail, results, http=None):
    """Interroge les API ATS en parallèle, et les portails Workday un par un jusqu'au premier 429 persistant."""
    http, lanes = http or Http(), {}
    for t in targets:
        lanes.setdefault(lane_of(t), []).append(t)

    def run_lane(companies):
        for i, t in enumerate(companies):
            workday = t["ats"] == "workday"
            if workday and http.workday_blocked:
                results.put((t, "postponed", "Reporté : Workday limite les requêtes (429)", 0.0))
                continue
            if workday and i:
                time.sleep(WORKDAY_PAUSE_S)
            start = time.monotonic()
            try:
                status, payload = "ok", fetch_company(http, t, lambda url, job, t=t: wants_detail(t, url, job))
            except Exception as e:
                msg = str(e).strip().splitlines()[0] if str(e).strip() else type(e).__name__
                status, payload = "error", f"{type(e).__name__}: {msg[:150]}"
            results.put((t, status, payload, time.monotonic() - start))

    # Les voies les plus longues d'abord
    with ThreadPoolExecutor(API_PARALLEL) as pool:
        list(pool.map(run_lane, sorted(lanes.values(), key=len, reverse=True)))

def run_all(targets, wants_detail):
    """Produit (entreprise, statut, offres ou message d'erreur, durée) au fil de l'eau."""
    api = [t for t in targets if "ats" in t]
    pending = [t for t in targets if "ats" not in t]
    api_results, api_left = queue.Queue(), len(api)
    threading.Thread(target=_run_api, args=(api, wants_detail, api_results, HTTP), daemon=True).start()
    ctx = mp.get_context("spawn")            # fork est dangereux une fois des threads lancés
    running = []
    while pending or running or api_left:
        while pending and len(running) < PARALLEL:
            t = pending.pop(0)
            q = ctx.Queue()
            p = ctx.Process(target=worker, args=(t, q), daemon=True)
            p.start()
            running.append((t, p, q, time.monotonic()))
        try:
            result = api_results.get(timeout=0.2) if api_left else time.sleep(0.2)
            if result:
                api_left -= 1
                yield result
        except queue.Empty:
            pass
        for item in list(running):
            t, p, q, start = item
            try:
                status, payload = q.get_nowait()
            except queue.Empty:
                if time.monotonic() - start > COMPANY_TIMEOUT_S:
                    p.terminate()
                    status, payload = "error", f"Timeout : plus de {COMPANY_TIMEOUT_S}s, site ignoré"
                elif not p.is_alive():
                    try:
                        status, payload = q.get(timeout=2)
                    except queue.Empty:
                        status, payload = "error", f"Processus arrêté brutalement (code {p.exitcode})"
                else:
                    continue
            p.join(timeout=5)
            running.remove(item)
            yield t, status, payload, time.monotonic() - start

# --------------------------------------------------------------------------- persistance

def load_seen():
    if not SEEN_FILE.exists():
        return {}
    try:
        data = json.loads(SEEN_FILE.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        print(f"⚠️  {SEEN_FILE.name} illisible, on repart de zéro.")
        return {}
    for url, entry in data.items():
        if isinstance(entry, str):
            data[url] = {"company": "?", "title": entry, "first_seen": None}
        else:
            d = parse_date(entry.get("first_seen"))
            entry["first_seen"] = d.astimezone(timezone.utc).isoformat(timespec="seconds") if d else None
    for entry in data.values():
        title, location = legacy_location(entry)
        entry["fingerprint"] = fingerprint(entry.get("company") or "?", title, location)
        if str(entry.get("justification", "")).startswith(("Pas d'API", "Erreur API")):
            entry.pop("score", None)         # notes par défaut (10 ou 8) attribuées sans que l'IA ait répondu
    workday = {t["name"] for t in TARGETS if t.get("ats") == "workday"}
    for entry in data.values():
        if entry.get("company") in workday and false_30_days(entry):
            entry["posted"] = OVER_30_DAYS
    # Une justification écrite par une ancienne version du bot est effacée ici
    return expire({url: without_private(entry) for url, entry in data.items()}, utc_now())

# Passage du 23/12/2026 qui a daté d'un coup les offres Workday déjà connues : 30 jours plus tôt, faute de mieux
FALSE_DATES_WINDOW = ("2026-11-23T09:40", "2026-11-23T10:20")

def false_30_days(entry):
    """Date calculée à partir de « Posted 30+ Days Ago » par une ancienne version : 30 jours pile avant la découverte.

    Workday ne donne que des durées : sa date enregistrée vaut toujours « passage moins N jours ».
    """
    posted, found = entry.get("posted") or "", parse_date(entry.get("first_seen"))
    if FALSE_DATES_WINDOW[0] <= posted <= FALSE_DATES_WINDOW[1]:
        return True
    date = parse_date(posted)
    return bool(date and found) and abs(found - date - timedelta(days=30)) < timedelta(hours=1)

def reference_date(posted, found, now):
    """Date qui sert à deviner l'année d'un mois cité seul : publication, ou au plus tard 30 jours avant la découverte."""
    if posted == OVER_30_DAYS:
        return (parse_date(found) or now) - timedelta(days=30)
    return parse_date(posted) or now

def expire(seen, now):
    """Oublie les offres que plus aucun site n'affiche depuis 150 jours : rouvertes, elles redeviennent nouvelles.

    On compte depuis la dernière observation (last_seen) et non la découverte, sinon une annonce restée en ligne
    cinq mois serait annoncée une deuxième fois.
    """
    kept = {}
    for url, entry in seen.items():
        entry.setdefault("last_seen", (entry.get("first_seen") or now.isoformat())[:10])
        last = parse_date(entry["last_seen"])
        if not last or now - last <= MEMORY_EXPIRY:
            kept[url] = entry
    return kept

_LEGACY_LOCATION_IN_TITLE = {"LVMH", "Porsche", "Capgemini Invent", "Head"}

def legacy_location(entry):
    title, location = entry.get("title") or "", entry.get("location") or ""
    if not location and entry.get("company") in _LEGACY_LOCATION_IN_TITLE:
        m = re.search(r"\s*\(([^()/]+)\)\s*$", title)
        if m and m.group(1).strip() != "?":
            return title[:m.start()], m.group(1).strip()
    return title, location

def save_seen(seen):
    seen = {url: without_private(entry) for url, entry in seen.items()}
    tmp = SEEN_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(seen, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(SEEN_FILE)

# --------------------------------------------------------------------------- déduplication

class SeenIndex:
    def __init__(self, seen):
        self.urls = {}
        self.by_place = {}
        self.by_title = {}
        self.by_title_noloc = {}
        for url, entry in seen.items():
            title, location = legacy_location(entry)
            self.add(url, entry.get("company") or "?", title, location)

    def add(self, url, company, title, location):
        self.urls.setdefault(canonical_url(url), url)
        title_fp = fingerprint(company, title)
        self.by_title.setdefault(title_fp, url)
        if _norm_city(location):
            self.by_place.setdefault(fingerprint(company, title, location), url)
        else:
            self.by_title_noloc.setdefault(title_fp, url)

    def known_url(self, url):
        return self.urls.get(canonical_url(url))

    def republished_from(self, company, title, location):
        title_fp = fingerprint(company, title)
        if not _norm_city(location):
            return self.by_title.get(title_fp)
        return self.by_place.get(fingerprint(company, title, location)) or self.by_title_noloc.get(title_fp)

def classify(index, company, url, job):
    """« new » = découverte à ce passage, quelle que soit la date de publication."""
    original = index.known_url(url)
    if original:
        return "known", original
    original = index.republished_from(company, job["title"], job.get("location", ""))
    if original:
        return "republished", original
    return "new", None

# --------------------------------------------------------------------------- Google Docs

# drive.file : accès limité aux fichiers créés par le bot (suffit pour créer, remplir et partager un Doc)
GOOGLE_SCOPES = ["https://www.googleapis.com/auth/drive.file"]

def create_google_doc(title, content):
    """Crée un Google Doc dans le Drive du candidat, le rend lisible par lien et renvoie son URL (None si impossible).

    Les identifiants OAuth viennent de GOOGLE_OAUTH_TOKEN_JSON (généré une fois par google_auth_setup.py) :
    un compte de service récent n'a pas d'espace Drive et ne peut pas créer de documents.
    """
    token = os.environ.get("GOOGLE_OAUTH_TOKEN_JSON", "").strip()
    if not token:
        return None
    try:
        from google.oauth2.credentials import Credentials
        from googleapiclient.discovery import build

        creds = Credentials.from_authorized_user_info(json.loads(token), GOOGLE_SCOPES)
        docs = build("docs", "v1", credentials=creds, cache_discovery=False)
        drive = build("drive", "v3", credentials=creds, cache_discovery=False)

        doc_id = docs.documents().create(body={"title": title[:200]}).execute()["documentId"]
        docs.documents().batchUpdate(documentId=doc_id, body={"requests": [
            {"insertText": {"location": {"index": 1}, "text": content}}]}).execute()
        drive.permissions().create(fileId=doc_id, body={"role": "reader", "type": "anyone"}).execute()
        return drive.files().get(fileId=doc_id, fields="webViewLink").execute()["webViewLink"]
    except Exception as e:
        msg = str(e).strip().splitlines()[0] if str(e).strip() else type(e).__name__
        print(f"⚠️  Création du Google Doc impossible : {type(e).__name__}: {msg[:200]}")
        return None

# --------------------------------------------------------------------------- Slack

SLACK_SECTION_MAX_CHARS = 2900
SLACK_MAX_BLOCKS = 50
SLACK_MAX_TOTAL_CHARS = 35_000

def format_location(location):
    tier = location_tier(location)
    if not tier:
        return ""
    text = slack_escape(location)
    styled = {"paca": f"*{text}*", "international": f"_{text}_"}.get(tier, text)
    return f"{LOCATION_TIERS[tier][0]} {styled}"

def slack_escape(text):
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

def slack_link(url, title):
    return f"<{url}|{slack_escape(' '.join(title.split())).replace('|', '-')}>"

SECTOR_EMOJIS = {"Luxe": "💎", "Auto": "🏎️", "F1": "🏁", "Sport": "🏆", "Conseil": "📈",
                 "Big 4": "💼", "Institutions": "🏛️", "Finance": "🏦", "Tech": "💻", "Industrie": "🏭", "Transport": "🚢",
                 "Hôtellerie": "🏨"}

def format_score(score):
    return f"⭐️ {score:g}/10"

def generate_claude_link(title, company, description):
    prompt = (f"Salut Claude, je veux postuler à cette offre de {title} chez {company}. "
              f"Voici la description :\n\n{description[:2500]}\n\n"
              f"En te basant sur mon profil, rédige-moi une lettre de motivation "
              f"sur-mesure et dis-moi quels points de mon CV mettre en avant.")
    return f"https://claude.ai/new?q={quote(prompt)}"

def format_offer(url, title, location, score, justification="", company="", description=""):
    clean_title, period, duration = parse_title(title)
    details = [format_location(location)] if location_tier(location) else []
    details += [f"{emoji} {slack_escape(value)}" for emoji, value in (("📅", period), ("⏱️", duration)) if value]

    line = f"\n• {slack_link(url, clean_title)}  {format_score(score)}"
    if justification:
        line += f"\n      _{slack_escape(justification)}_"
    if details:
        line += f"\n      {'  |  '.join(details)}"

    if company:
        claude_link = generate_claude_link(title, company, description)
        line += f"\n      ✨ <{claude_link}|*Rédiger la candidature (Claude Pro)*>"

    return line

def company_blocks(jobs, max_blocks):
    order = {t["name"]: i for i, t in enumerate(TARGETS)}
    sectors = {t["name"]: t["sector"] for t in TARGETS}
    by_company = {}

    for company, title, url, location, score, justification, description in jobs:
        by_company.setdefault(company, []).append((title, url, location, score, justification, description))

    for offers in by_company.values():
        offers.sort(key=lambda o: (location_tier(o[2]) != "paca", -o[3]))

    companies = sorted(by_company, key=lambda c: (order.get(c, len(order)), c))
    budget = max(400, min(SLACK_SECTION_MAX_CHARS, SLACK_MAX_TOTAL_CHARS // max(1, len(companies))))

    blocks = []
    for i, company in enumerate(companies):
        if len(blocks) == max_blocks - 1 and i < len(companies) - 1:
            rest = ", ".join(f"{c} ({len(by_company[c])})" for c in companies[i:])
            blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": slack_escape(f"Et aussi : {rest}")[:SLACK_SECTION_MAX_CHARS]}})
            break
        offers = by_company[company]
        emoji = SECTOR_EMOJIS.get(sectors.get(company), "📌")
        text = f"{emoji} *{slack_escape(company)}* ({len(offers)} offre{'s' if len(offers) > 1 else ''})"

        for n, (title, url, location, score, justification, description) in enumerate(offers):
            line = format_offer(url, title, location, score, justification, company, description)
            if len(text) + len(line) > budget - 40:
                text += f"\n_… et {len(offers) - n} autres_"
                break
            text += line
        blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": text}})
    return blocks

def slack_message(header, context, jobs):
    paca = sum(1 for job in jobs if location_tier(job[3]) == "paca")
    if paca:
        context += f" · 💙💙 *{paca} en région PACA*"
    blocks = [{"type": "header", "text": {"type": "plain_text", "text": header[:150], "emoji": True}},
              {"type": "context", "elements": [{"type": "mrkdwn", "text": context}]},
              {"type": "divider"}]
    blocks += company_blocks(jobs, SLACK_MAX_BLOCKS - len(blocks))
    return {"text": header, "blocks": blocks}

def with_channel_mention(payload):
    payload = json.loads(json.dumps(payload))
    payload["text"] = f"<!channel> {payload.get('text', '')}"
    for block in payload.get("blocks", []):
        if block.get("text", {}).get("type") == "mrkdwn":
            block["text"]["text"] = f"<!channel> {block['text']['text']}"
            break
        mrkdwn = [e for e in block.get("elements", []) if e.get("type") == "mrkdwn"]
        if mrkdwn:
            mrkdwn[0]["text"] = f"<!channel> {mrkdwn[0]['text']}"
            break
    return payload

def _chunks(text, size):
    # Regroupe les lignes en blocs d'au plus `size` caractères, en coupant de préférence entre deux lignes
    parts, current = [], ""
    for line in text.split("\n"):
        candidate = f"{current}\n{line}" if current else line
        if len(candidate) <= size:
            current = candidate
            continue
        if current:
            parts.append(current)
        while len(line) > size:
            cut = line.rfind(" ", 0, size) + 1 or size
            parts.append(line[:cut].rstrip())
            line = line[cut:]
        current = line
    return parts + [current] if current else parts

def application_payload(company, title, url, score, doc_link, claude_link, lettre="", conseils=""):
    title = " ".join(title.split())
    blocks = [
        {"type": "header", "text": {"type": "plain_text", "text": f"📝 Candidature : {company}"[:150], "emoji": True}},
        {"type": "section", "text": {"type": "mrkdwn",
                                     "text": f"*{slack_escape(title)}*  {format_score(score)}\n<{url}|Voir l'offre>"}},
        {"type": "divider"},
    ]
    if doc_link:
        blocks.append({"type": "section", "text": {"type": "mrkdwn",
                                                   "text": f"📄 Ta lettre et tes conseils CV sont prêts : <{doc_link}|Ouvrir le Google Doc>"}})
    else:
        # Google Doc indisponible : on garde la lettre dans Slack plutôt que de la perdre
        lettre = slack_escape(lettre).replace("```", "``")   # des ``` fermeraient le bloc de code Slack
        blocks.append({"type": "section", "text": {"type": "mrkdwn", "text":
                       f"⚠️ _Google Doc non créé._\n*💡 Conseils d'adaptation CV :*\n{slack_escape(conseils)}"[:SLACK_SECTION_MAX_CHARS]}})
        for i, part in enumerate(_chunks(lettre, SLACK_SECTION_MAX_CHARS - 100)):
            label = "*✉️ Proposition de lettre de motivation :*\n" if i == 0 else ""
            blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": f"{label}```\n{part}\n```"}})
    blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": f"✨ Éditer avec Claude Pro : <{claude_link}|Ouvrir dans Claude>"}})
    return {"text": f"Candidature pour {title} chez {company}", "blocks": blocks}

def application_text(company, title, url, lettre, conseils):
    return (f"Candidature — {company}\n{' '.join(title.split())}\nOffre : {url}\n\n"
            f"CONSEILS D'ADAPTATION DU CV\n{conseils}\n\n"
            f"LETTRE DE MOTIVATION\n{lettre}\n")

def slack_send(payload, dry_run=False, mention=True):
    if mention:
        payload = with_channel_mention(payload)
    if dry_run:
        print("\n----- Aperçu du message Slack (non envoyé) -----")
        for block in payload["blocks"]:
            text = block.get("text", {}).get("text") or " ".join(e["text"] for e in block.get("elements", []))
            print(text if block["type"] != "divider" else "─" * 40)
        return True
    webhook = os.environ.get("SLACK_WEBHOOK_URL", "").strip()
    if not webhook:
        print("⚠️  SLACK_WEBHOOK_URL non définie : notification Slack ignorée.")
        return False
    request = urllib.request.Request(webhook, data=json.dumps(payload).encode("utf-8"),
                                     headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=30) as resp:
            resp.read()
        print("📨 Message Slack envoyé.")
        return True
    except urllib.error.HTTPError as e:
        print(f"❌ Slack a refusé le message : HTTP {e.code} {e.read().decode('utf-8', 'replace')[:200]}")
    except Exception as e:
        print(f"❌ Envoi Slack impossible : {e}")
    return False

# --------------------------------------------------------------------------- modes

def recap_window(now, length=RECAP_WINDOW):
    paris_now = now.astimezone(PARIS)
    cutoff = paris_now.replace(hour=RECAP_HOUR, minute=0, second=0, microsecond=0)
    end = cutoff if paris_now >= cutoff else paris_now
    return end - length, end

def offers_between(seen, since, until):
    announced, skipped = [], []
    for url, entry in seen.items():
        found = parse_date(entry.get("first_seen"))
        if not found or not since <= found < until:
            continue
        title, location = legacy_location(entry)
        company = entry.get("company") or "?"
        offer = {"found": found, "company": company, "title": title or url, "url": url, "location": location,
                 "score": entry.get("score"), "skipped": entry.get("skipped")}
        if entry.get("baseline"):
            continue                         # premier relevé d'une entreprise : ces offres ne sont pas nouvelles
        if offer["skipped"]:
            skipped.append(offer)
            continue
        if offer["score"] is None:
            if not is_match(url, {"title": title}):
                continue
            offer["score"] = rate_entry(entry)[0]
        announced.append(offer)
    announced.sort(key=lambda o: o["found"])
    return announced, skipped

def as_slack_jobs(offers):
    # Récap et bilan relisent seen_jobs.json, qui ne contient ni justification ni description
    return [(o["company"], o["title"], o["url"], o["location"], o["score"], "", "") for o in offers]

def run_recap(dry_run):
    now = utc_now()
    since, until = recap_window(now)
    recent, _ = offers_between(load_seen(), since, until)
    today = now.astimezone(PARIS).strftime("%d/%m/%Y")
    print(f"📋 Récap du {today} : {len(recent)} offres découvertes")

    if recent:
        companies = len({o["company"] for o in recent})
        payload = slack_message(
            f"📋 Récap du {today} — {len(recent)} nouvelle{'s' if len(recent) > 1 else ''} offre{'s' if len(recent) > 1 else ''}",
            f"Offres de stage / césure découvertes ces dernières 24 h chez *{companies}* entreprise{'s' if companies > 1 else ''}.",
            as_slack_jobs(recent),
        )
    else:
        payload = {"text": f"📋 Récap du {today} — aucune nouvelle offre",
                   "blocks": [{"type": "section", "text": {"type": "mrkdwn", "text":
                               f"📋 *Récap du {today}* — aucune nouvelle offre ces dernières 24 h. "
                               f"Le bot surveille toujours {sum(not t.get('manual') for t in TARGETS)} entreprises ✅"}}]}
    return 0 if slack_send(payload, dry_run) else 1

def analyse(job, cached, now):
    """Ce qu'il faut retenir d'une offre : début, durée et mots-clés de la description (jamais son texte).

    Sans description à ce passage, on garde ce qu'elle avait appris la dernière fois, même avec une ancienne version.
    """
    if "description" not in job and cached and cached.get("described"):
        return {k: v for k, v in cached.items() if k != "base"}
    return {"v": ANALYSIS_VERSION, "described": "description" in job,
            **analysis_of(job["title"], job.get("description", ""), reference_date(job.get("posted"), job.get("first_seen"), now))}

def rate_entry(entry):
    """(note, source, détail) d'une offre en mémoire, avec les règles actuelles."""
    title, location = legacy_location(entry)
    sector = next((t["sector"] for t in TARGETS if t["name"] == entry.get("company")), "")
    analysis = entry.get("analysis") or analyse({"title": title, "posted": entry.get("posted"), "first_seen": entry.get("first_seen")},
                                                None, utc_now())
    rating = rate_offer(title, location, entry.get("company") or "", sector, analysis, entry.get("posted"))
    return *final_note(rating, analysis["status"], entry.get("ai_score")), rating

def rate(offer):
    """Met à jour la note d'une offre du passage (règles, plafond, note de l'IA si elle existe)."""
    entry, company = offer["entry"], offer["company"]
    offer["rating"] = rate_offer(offer["title"], offer["location"], company["name"], company["sector"], offer["analysis"],
                                 entry.get("posted"))
    offer["score"], offer["source"] = final_note(offer["rating"], offer["analysis"]["status"], entry.get("ai_score"))
    entry["score"] = offer["score"]

def read_description(offer, now):
    """Va chercher la description manquante (Workday, SmartRecruiters), puis refait l'analyse et la note."""
    job = {"title": offer["title"], "location": offer["location"], "posted": offer["entry"].get("posted"),
           "first_seen": offer["entry"].get("first_seen")}
    job["description"] = offer["description"] = fetch_description(HTTP, offer["company"], offer["url"], job)
    offer["location"] = offer["entry"]["location"] = job["location"]
    offer["analysis"] = offer["entry"]["analysis"] = analyse(job, None, now)
    if offer["analysis"]["status"] == EXCLUDED:
        offer["entry"]["skipped"] = "date"
    rate(offer)

def worth_ai(offer):
    return ("ai_score" not in offer["entry"] and not offer["rating"]["eliminated"]
            and offer["analysis"]["status"] != EXCLUDED and offer["score"] >= AI_MIN_SCORE)

def evaluate_with_ai(offers, now):
    """Fait noter par Gemini les offres non éliminées, les mieux classées par les règles d'abord.

    Ce qui n'est pas noté (quota, panne, description illisible) garde sa note par règles et repasse au passage suivant.
    """
    todo = [o for o in offers if worth_ai(o)]
    if not todo:
        return
    if not os.environ.get("GEMINI_API_KEY"):
        print(f"\nℹ️  GEMINI_API_KEY absente : notes calculées par les règles ({len(todo)} offres auraient été relues par l'IA).")
        return
    # Une offre que Gemini a déjà refusée deux fois ne doit pas bloquer la tête de la file
    todo.sort(key=lambda o: (o["entry"].get("ai_failures", 0) >= 2, -o["score"], -o["rating"]["points"], o["verdict"] != "new"))
    print(f"\n🤖 Gemini ({GEMINI_MODEL}) : {len(todo)} offres en attente, {MAX_AI_PER_RUN} au plus par passage")
    started, last_call = time.monotonic(), None
    calls = rated = failures = unread = 0
    unreadable = {"workday": 3} if HTTP.workday_blocked else {}      # échecs de lecture par ATS ; à 3, on n'insiste plus
    stop = ""
    for o in todo:
        if calls >= MAX_AI_PER_RUN:
            stop = f"limite de {MAX_AI_PER_RUN} appels par passage"
        elif time.monotonic() - started > AI_MAX_S:
            stop = f"limite de {AI_MAX_S // 60} min par passage"
        if stop:
            break
        ats = o["company"].get("ats")
        if not o["description"] and ats in ENRICHERS:
            if unreadable.get(ats, 0) >= 3:
                unread += 1
                continue
            try:
                read_description(o, now)
                unreadable[ats] = 0
            except Exception as e:
                unread += 1
                unreadable[ats] = 3 if isinstance(e, RateLimitError) else unreadable.get(ats, 0) + 1
                print(f"   ⏭️  Description illisible, note par règles gardée : {o['title'][:60]} ({o['company']['name']}) · {str(e)[:100]}")
                continue
            if not worth_ai(o):
                continue                     # la description a révélé un critère éliminatoire ou une mauvaise date
        if last_call is not None:
            time.sleep(max(0, AI_INTERVAL_S - (time.monotonic() - last_call)))
        last_call = time.monotonic()
        calls += 1
        try:
            result = evaluate_job_with_gemini(o["title"], o["company"]["name"], o["location"],
                                              o["description"] or "Pas de description fournie, juge sur le titre.")
        except GeminiUnavailable as e:
            stop = f"Gemini indisponible : {e}"
            break
        if result is None:
            o["entry"]["ai_failures"] = o["entry"].get("ai_failures", 0) + 1
            failures += 1
            if failures == 3:
                stop = "3 échecs de suite, causes ci-dessus"
                break
            continue
        failures = 0
        rated += 1
        o["entry"].pop("ai_failures", None)
        o["entry"]["ai_score"] = result["score"]
        if o["description"] and result.get("resume_poste"):
            o["entry"]["role_summary"] = result["resume_poste"]     # public ; sans description, ce ne serait qu'une supposition
        o["ai"] = result                     # justification et lettre : en mémoire seulement, pour Slack
        rate(o)
        print(f"   {result['score']:>4g}/10  {o['title'][:80]} ({o['company']['name']})")
    left = sum(worth_ai(o) for o in todo)
    print(f"🤖 Gemini : {rated} offres notées, {left} en attente" + (f", dont {unread} sans description lisible" if unread else "")
          + (f". Arrêt : {stop}" if stop else "") + (". Reprise au prochain passage, les mieux classées d'abord." if left else "."))

def exact_date(posted):
    return "" if posted in (None, OVER_30_DAYS) else posted

def deduplicate(offers):
    """Même entreprise, même intitulé, même ville : on ne montre que l'annonce la plus récente."""
    best, new = {}, set()
    for o in offers:
        key = fingerprint(o["company"]["name"], o["title"], o["location"])
        if o["verdict"] == "new":
            new.add(key)
        if key not in best or exact_date(o["entry"].get("posted")) > exact_date(best[key]["entry"].get("posted")):
            best[key] = o
    for key in new:
        best[key]["verdict"] = "new"         # découverte en double au même passage : une alerte, pas zéro
    return list(best.values())

def notify_pepites(offers, dry_run):
    """Slack réservé aux nouvelles offres notées au moins 9/10, en PACA ou pour la rentrée 2027."""
    pepites = [o for o in offers if o["verdict"] == "new" and o["score"] >= PEPITE_MIN_SCORE
               and (location_tier(o["location"]) == "paca" or o["analysis"]["status"] == TARGET)]
    if SLACK_MODE == "off" or not pepites:
        return
    if not dry_run and not os.environ.get("SLACK_WEBHOOK_URL", "").strip():
        print(f"ℹ️  {len(pepites)} pépite(s), Slack non configuré : visibles sur le site.")
        return
    n = len(pepites)
    slack_send(slack_message(
        f"💎 {n} pépite{'s' if n > 1 else ''} de stage",
        f"Note ≥ {PEPITE_MIN_SCORE}/10, en PACA ou pour la rentrée 2027 · {utc_now().astimezone(PARIS):%d/%m à %Hh%M}",
        [(o["company"]["name"], o["title"], o["url"], o["location"], o["score"], o.get("ai", {}).get("justification", ""),
          o["description"]) for o in pepites]), dry_run)
    for o in pepites:
        name, title, lettre = o["company"]["name"], o["title"], o.get("ai", {}).get("lettre_motivation", "")
        if not lettre:
            continue
        conseils = o["ai"].get("conseils_cv", "")
        if dry_run:
            print(f"\n📄 Google Doc non créé (test à blanc) : Candidature - {name} - {title}")
            doc_link = "https://docs.google.com/document/d/APERCU"
        else:
            doc_link = create_google_doc(f"Candidature - {name} - {title}",
                                         application_text(name, title, o["url"], lettre, conseils))
        slack_send(application_payload(name, title, o["url"], o["score"], doc_link,
                                       generate_claude_link(title, name, o["description"]), lettre, conseils),
                   dry_run, mention=False)

def run_scrape(targets, dry_run, use_ai=True):
    global HTTP
    HTTP = Http()
    everything = len(targets) == len(TARGETS)
    targets = [t for t in targets if not t.get("manual")]
    seen = load_seen()
    index = SeenIndex(seen)
    now_dt = utc_now()
    now, today = now_dt.isoformat(timespec="seconds"), now_dt.date().isoformat()
    health = load_health()
    # Déjà lue une fois, même sans aucun stage alors : ses prochaines offres sont de vraies découvertes
    known_companies = {e.get("company") for e in seen.values()} | {n for n, h in health.items() if h.get("last_ok")}
    mode = " (TEST À BLANC : rien n'est enregistré ni envoyé)" if dry_run else ""
    print(f"🔎 Analyse de {len(targets)} entreprises{mode}\n")

    def wants_detail(company, url, job):
        # Une requête de plus seulement si le titre ne dit rien de la date et que l'offre n'a pas déjà été lue.
        # Une offre éliminée par son titre ou son lieu ne vaut ni une relecture, ni une requête Workday.
        if not is_match(url, job) or detect_start(job["title"], "", now_dt)[0] != UNKNOWN:
            return False
        cached = seen.get(index.known_url(url), {}).get("analysis") or {}
        if cached.get("described") and cached.get("v") == ANALYSIS_VERSION:
            return False
        if not cached.get("described") and company["ats"] != "workday":
            return True
        location = job.get("location") or location_from_title(job["title"])
        return not rate_offer(job["title"], location, company["name"], company["sector"], posted=job.get("posted"))["eliminated"]

    selected, waiting = workday_rotation(targets, health)
    results = {t["name"]: {"status": "postponed", "message": "Reporté : lu à tour de rôle avec les autres portails Workday",
                           "analyzed": 0, "matched": 0, "seconds": 0} for t in waiting}
    if waiting:
        print(f"⏭️  {len(waiting)} portails Workday attendent leur tour")
    offers = []
    for t, status, payload, elapsed in run_all(selected, wants_detail):
        name = t["name"]
        if status == "postponed":
            print(f"⏭️  {name:<30} {payload}")
            results[name] = {"status": "postponed", "message": payload, "analyzed": 0, "matched": 0, "seconds": 0}
            continue
        if status != "ok":
            print(f"❌ {name:<30} {payload}  [{elapsed:.0f}s]")
            results[name] = {"status": "error", "message": payload, "analyzed": 0, "matched": 0, "seconds": elapsed}
            continue

        matching = {u: j for u, j in payload.items() if is_match(u, j)}
        excluded = new = 0
        for url, job in matching.items():
            job["location"] = job.get("location") or location_from_title(job["title"])
            verdict, info = classify(index, name, url, job)
            location = job["location"]
            if verdict == "known":
                url = info
                entry = seen[url]
                entry["location"] = location = location or entry.get("location") or ""
                # Une date exacte déjà connue vaut mieux que « plus de 30 jours »
                entry["posted"] = exact_date(entry.get("posted")) or job.get("posted") or entry.get("posted") or None
                verdict = "seen"
            else:
                original = seen.get(info, {}) if verdict == "republished" else {}
                entry = seen[url] = {
                    "company": name, "title": job["title"], "location": location,
                    "first_seen": original.get("first_seen") or now, "posted": job.get("posted") or None,
                    "fingerprint": fingerprint(name, job["title"], location)}
                if verdict == "republished":
                    entry["skipped"] = "republication"
                if name not in known_companies:
                    entry["baseline"] = True
                    verdict = "baseline"
                index.add(url, name, job["title"], location)
            entry["last_seen"] = today
            entry["analysis"] = analysis = analyse({**job, "first_seen": entry.get("first_seen")}, entry.get("analysis"), now_dt)
            if analysis["status"] == EXCLUDED:
                entry["skipped"] = "date"
                excluded += 1
                continue
            if entry.get("skipped") == "date":
                del entry["skipped"]
            new += verdict == "new"
            offers.append({"company": t, "url": url, "title": job["title"], "location": location, "entry": entry,
                           "analysis": analysis, "verdict": verdict, "description": job.get("description", "")})

        results[name] = {"status": "ok", "message": "", "analyzed": len(payload), "matched": len(matching),
                         "seconds": elapsed, "new": new, "excluded": excluded}
        print(f"{'✅' if payload else '⚠️ '} {name:<30} {len(payload):>5} lues · {len(matching):>4} stages · "
              f"{excluded:>4} hors période · {new:>3} nouvelles  [{elapsed:.0f}s]")

    # Sites non lus à ce passage : leurs offres gardent un sursis, plus court si le site a répondu sans rien lister
    unavailable = {}
    for t in TARGETS:
        r = results.get(t["name"], {})
        if not r.get("analyzed"):
            unavailable[t["name"]] = EMPTY_GRACE if r.get("status") == "ok" else STALE_GRACE
    # Elles sont renotées comme les autres : les nouvelles règles valent tout de suite, même pour un site en panne
    by_name = {t["name"]: t for t in TARGETS}
    kept = []
    for record in kept_records(unavailable, now_dt):
        entry = seen.get(record.get("url")) or {"title": record["title"], "location": record.get("location") or "",
                                                "posted": record.get("published_at") or record.get("published_approx")}
        title, location = legacy_location(entry)
        location = location or record.get("location") or ""
        analysis = analyse({"title": title, "posted": entry.get("posted"), "first_seen": entry.get("first_seen")},
                           entry.get("analysis"), now_dt)
        kept.append({"company": by_name[record["company"]], "url": record.get("url") or "", "title": title, "location": location,
                     "entry": entry, "analysis": analysis, "verdict": "kept", "description": "", "record": record})

    offers = deduplicate(offers) + kept
    for o in offers:
        rate(o)
    if use_ai and not dry_run:
        evaluate_with_ai(offers, now_dt)
    offers = [o for o in offers if o["analysis"]["status"] != EXCLUDED]

    records = []
    for o in offers:
        entry, analysis = o["entry"], o["analysis"]
        note = score_fields(o["score"], o["source"], o["rating"])
        if o["verdict"] == "kept":
            records.append({**o["record"], **company_fields(o["company"]), "location": o["location"],
                            "countries": countries_of(o["location"]), "role_summary": public_summary(entry.get("role_summary")) or None,
                            "zone": ZONES[location_tier(o["location"])],
                            "start_date": analysis["start"] or None, "start_status": analysis["status"],
                            "rentree_2027": analysis["status"] == TARGET, "duration": analysis["duration"] or None, **note, **date_fields(entry.get("posted"), o["record"].get("first_seen"), now_dt)})
            continue
        posted = entry.get("posted")
        first_seen = None if entry.get("baseline") else entry.get("first_seen")
        records.append(offer_record(o["company"], o["url"], o["title"], o["location"], analysis, note,
                                    date_fields(posted, entry.get("first_seen"), now_dt, first_seen), now, entry.get("role_summary")))
    records = sort_records(records)

    ok = [r for r in results.values() if r["status"] == "ok"]
    postponed = sum(r["status"] == "postponed" for r in results.values())
    print(f"\n📊 {len(ok)}/{len(results)} sites lus, {postponed} reportés · {sum(r['analyzed'] for r in ok)} offres · "
          f"{sum(r['matched'] for r in ok)} stages · {sum(r['excluded'] for r in ok)} hors période · "
          f"{sum(r['new'] for r in ok)} nouvelles")
    if not dry_run:
        for entry in seen.values():          # offres plus en ligne : même barème, pour le récap et le bilan
            if "score" in entry:
                entry["score"] = rate_entry(entry)[0]
        save_seen(seen)
        export_jobs(records, now_dt, GEMINI_MODEL)
        health = export_health(results, TARGETS, now_dt)
        print(f"🌐 docs/jobs.json : {len(records)} offres actives, dont {sum(r['rentree_2027'] for r in records)} pour la rentrée "
              f"2027 et {sum(r['zone'] == 'PACA' for r in records)} en PACA")
        print(f"🩺 docs/health.json : {health['ok']} ok · {health['empty']} vides · {health['postponed']} reportés · {health['error']} en erreur {health['by_error']}")
        if everything:
            record_run({"at": now, "sites": len(results), "errors": len(results) - len(ok) - postponed, "postponed": postponed,
                        "analyzed": sum(r["analyzed"] for r in ok), "matched": sum(r["matched"] for r in ok),
                        "new": sum(r["new"] for r in ok), "skipped": sum(r["excluded"] for r in ok)})
    notify_pepites(offers, dry_run)
    return 0

# --------------------------------------------------------------------------- bilan hebdomadaire

def load_runs():
    try:
        return json.loads(STATS_FILE.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return []

def record_run(stats):
    limit = utc_now() - STATS_RETENTION
    runs = [r for r in load_runs() if (parse_date(r.get("at")) or limit) > limit] + [stats]
    STATS_FILE.write_text(json.dumps(runs, ensure_ascii=False, indent=1), encoding="utf-8")

def _plural(n, words):
    return f"{n} " + " ".join(w + ("s" if n > 1 else "") for w in words.split())

def _section(title, lines, max_chars=SLACK_SECTION_MAX_CHARS):
    text = title
    for n, line in enumerate(lines):
        if len(text) + len(line) > max_chars - 40:
            text += f"\n_… et {len(lines) - n} autres_"
            break
        text += line
    return {"type": "section", "text": {"type": "mrkdwn", "text": text}}

def weekly_report(seen, runs, now):
    since, until = recap_window(now, WEEKLY_WINDOW)
    offers, skipped = offers_between(seen, since, until)
    runs = [r for r in runs if (d := parse_date(r.get("at"))) and since <= d < until]
    period = f"{since.astimezone(PARIS):%d/%m} au {until.astimezone(PARIS):%d/%m}"
    header = f"📊 Bilan hebdo du {period}"
    blocks = [{"type": "header", "text": {"type": "plain_text", "text": header, "emoji": True}},
              {"type": "context", "elements": [{"type": "mrkdwn", "text":
               f"Veille de {sum(not t.get('manual') for t in TARGETS)} entreprises · offres découvertes entre le "
               f"{since.astimezone(PARIS):%d/%m %Hh} et le {until.astimezone(PARIS):%d/%m %Hh} (Paris)"}]},
              {"type": "divider"}]

    republished = sum(1 for o in skipped if o["skipped"] == "republication")
    lines = []
    if runs:
        avg = lambda key: round(sum(r[key] for r in runs) / len(runs))
        lines.append(f"\n🔎 {_plural(len(runs), 'passage')} · en moyenne *{avg('analyzed'):,}* offres analysées "
                     f"et {avg('matched'):,} retenues par passage".replace(",", " "))
    else:
        lines.append("\n🔎 Pas encore de statistiques de passage")
    lines.append(f"\n🆕 *{_plural(len(offers), 'nouvelle offre')}* · {len(skipped)} écartée{'s' if len(skipped) > 1 else ''}")
    if offers:
        mean = sum(o["score"] for o in offers) / len(offers)
        good = sum(1 for o in offers if o["score"] >= 8)
        lines.append(f"\n⭐️ Note moyenne *{mean:.1f}/10* · {_plural(good, 'offre')} à 8/10 ou plus")
    blocks.append(_section("*Activité de la semaine*", lines))
    if not offers:
        return header, blocks

    by_tier = {tier: [o for o in offers if location_tier(o["location"]) == tier] for tier in LOCATION_TIERS}
    lines = []
    for tier, (emoji, label) in LOCATION_TIERS.items():
        group = by_tier[tier]
        if not group and tier in ("", "international"):
            continue
        share = 100 * len(group) / len(offers)
        share = "< 1" if 0 < share < 1 else f"{share:.0f}"
        mean = f" · ⭐️ {sum(o['score'] for o in group) / len(group):.1f} moy." if group else ""
        text = f"{emoji} {label} : {len(group)} ({share} %){mean}"
        lines.append(f"\n*{text}*" if tier == "paca" else f"\n{text}")
    blocks.append(_section("*Répartition géographique*", lines))

    by_company = {}
    for o in offers:
        by_company.setdefault(o["company"], []).append(o["score"])
    top = sorted(by_company.items(), key=lambda kv: (-len(kv[1]), -sum(kv[1]) / len(kv[1]), kv[0]))[:5]
    medals = ["🥇", "🥈", "🥉", "4.", "5."]
    blocks.append(_section("*Top entreprises*", [
        f"\n{medals[i]} *{slack_escape(c)}* — {_plural(len(scores), 'offre')} · ⭐️ {sum(scores) / len(scores):.1f} moy."
        for i, (c, scores) in enumerate(top)]))

    def offer_line(o):
        line = format_offer(o["url"], o["title"], o["location"], o["score"], company=o["company"])
        return line.replace("\n• ", f"\n• *{slack_escape(o['company'])}* · ", 1)

    if by_tier["paca"]:
        blocks.append(_section("💙💙 *Offres en région PACA*",
                               [offer_line(o) for o in sorted(by_tier["paca"], key=lambda o: -o["score"])]))
    best = sorted(offers, key=lambda o: (-o["score"], o["found"]))[:5]
    blocks.append(_section("🏅 *Meilleures notes de la semaine*", [offer_line(o) for o in best]))
    return header, blocks

def run_weekly(dry_run):
    header, blocks = weekly_report(load_seen(), load_runs(), utc_now())
    print(header)
    return 0 if slack_send({"text": header, "blocks": blocks}, dry_run) else 1

def main():
    args = sys.argv[1:]
    dry_run = "--dry-run" in args
    if "--recap" in args:
        return run_recap(dry_run)
    if "--weekly" in args:
        return run_weekly(dry_run)
    wanted = {a.lower() for a in args if not a.startswith("--")}
    targets = [t for t in TARGETS if not wanted or any(w in t["name"].lower() for w in wanted)]
    if not targets:
        print("Aucune cible ne correspond.")
        return 1
    return run_scrape(targets, dry_run, use_ai="--no-ai" not in args)

if __name__ == "__main__":
    sys.exit(main())