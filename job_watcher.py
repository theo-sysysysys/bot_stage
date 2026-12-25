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

from ai_evaluator import evaluate_job_with_gemini
from ats_connectors import Http, fetch_company, lane_of
from browser_scrapers import worker
from offers import (EXCLUDED, LOCATION_TIERS, PARIS, TARGET, UNKNOWN, canonical_url, detect_duration, detect_start,
                    fingerprint, final_score, is_match, location_from_title, location_tier, parse_date, parse_title,
                    score_offer, utc_now, _norm_city)
from site_export import EMPTY_GRACE, STALE_GRACE, export_health, export_jobs, merge_active, load_health, offer_record, without_private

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
ANALYSIS_VERSION = 1            # à incrémenter si les règles de date changent : les descriptions seront relues
MAX_AI_PER_RUN = int(os.environ.get("MAX_AI_PER_RUN", "25"))
AI_MIN_SCORE = 6                # Gemini ne relit que les offres déjà jugées pertinentes
# "pepites" (défaut) : seulement les offres exceptionnelles · "off" : aucun message
SLACK_MODE = os.environ.get("SLACK_MODE", "pepites").strip().lower() or "pepites"
PEPITE_MIN_SCORE = 9
RECAP_WINDOW = timedelta(hours=24)
WEEKLY_WINDOW = timedelta(days=7)
RECAP_HOUR = 20

TARGETS = json.loads(Path(__file__).with_name("companies.json").read_text(encoding="utf-8"))


# --------------------------------------------------------------------------- collecte

def workday_rotation(targets, health):
    """(entreprises à interroger, portails Workday reportés) : seuls passent les WORKDAY_BATCH portails les plus anciens.

    On trie sur la dernière tentative (tried_at), égale à la dernière lecture tant que tout va bien. Un portail qui
    vient d'échouer rejoint ainsi la fin de la file, au lieu de la bloquer en tête à chaque passage.
    """
    def last_try(t):
        h = health.get(t["name"], {})
        return h.get("tried_at") or h.get("last_ok") or ""   # jamais lu : en premier
    workday = sorted((t for t in targets if t.get("ats") == "workday"), key=last_try)
    return [t for t in targets if t.get("ats") != "workday"] + workday[:WORKDAY_BATCH], workday[WORKDAY_BATCH:]

def _run_api(targets, wants_detail, results):
    """Interroge les API ATS en parallèle, et les portails Workday un par un jusqu'au premier 429 persistant."""
    http, lanes = Http(), {}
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
    threading.Thread(target=_run_api, args=(api, wants_detail, api_results), daemon=True).start()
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
    # Une justification écrite par une ancienne version du bot est effacée ici
    return expire({url: without_private(entry) for url, entry in data.items()}, utc_now())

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
                 "Big 4": "💼", "Institutions": "🏛️", "Finance": "🏦", "Tech": "💻", "Industrie": "🏭",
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
    sectors = {t["name"]: t["sector"] for t in TARGETS}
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
            offer["score"] = score_offer(title, "", sectors.get(company, ""))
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
                               f"Le bot surveille toujours {len(TARGETS)} entreprises ✅"}}]}
    return 0 if slack_send(payload, dry_run) else 1

def analyse(job, sector, cached, now):
    """Début, durée et note de base d'une offre. L'analyse faite avec la description est mise en mémoire,
    pour ne pas redemander cette description à chaque passage."""
    if "description" not in job and cached and cached.get("v") == ANALYSIS_VERSION and cached.get("described"):
        return cached
    description = job.get("description", "")
    status, start = detect_start(job["title"], description, parse_date(job.get("posted")) or now)
    return {"v": ANALYSIS_VERSION, "described": "description" in job, "status": status, "start": start,
            "duration": detect_duration(job["title"], description),
            "base": score_offer(job["title"], description, sector)}

def evaluate_with_ai(offers):
    """Affine la note des offres les plus prometteuses avec Gemini, dans la limite de MAX_AI_PER_RUN."""
    todo = [o for o in offers if "ai_score" not in o["entry"] and o["analysis"]["base"] >= AI_MIN_SCORE]
    if not todo:
        return
    if not os.environ.get("GEMINI_API_KEY"):
        print(f"\nℹ️  GEMINI_API_KEY absente : notes calculées par mots-clés ({len(todo)} offres auraient été relues par l'IA).")
        return
    todo.sort(key=lambda o: (o["verdict"] != "new", o["analysis"]["status"] != TARGET,
                             location_tier(o["location"]) != "paca", -o["analysis"]["base"]))
    print(f"\n🤖 Relecture Gemini de {min(len(todo), MAX_AI_PER_RUN)} offres sur {len(todo)} en attente")
    failures = 0
    for o in todo[:MAX_AI_PER_RUN]:
        result = evaluate_job_with_gemini(o["title"], o["company"]["name"], o["location"],
                                          o["description"] or "Pas de description fournie, juge sur le titre.")
        if result is None:
            failures += 1
            if failures == 2:
                print("⚠️  Gemini indisponible : les offres restantes gardent leur note par mots-clés.")
                return
            continue
        failures = 0
        o["entry"]["ai_score"] = result["score"]
        o["ai"] = result                     # justification et lettre : en mémoire seulement, pour Slack
        print(f"   {result['score']:>2}/10  {o['title'][:80]} ({o['company']['name']})")

def deduplicate(offers):
    """Même entreprise, même intitulé, même ville : on ne montre que l'annonce la plus récente."""
    best, new = {}, set()
    for o in offers:
        key = fingerprint(o["company"]["name"], o["title"], o["location"])
        if o["verdict"] == "new":
            new.add(key)
        if key not in best or (o["entry"].get("posted") or "") > (best[key]["entry"].get("posted") or ""):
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
        # Une requête de plus seulement si le titre ne dit rien de la date et que l'offre n'a jamais été lue
        if not is_match(url, job) or detect_start(job["title"], "", now_dt)[0] != UNKNOWN:
            return False
        cached = seen.get(index.known_url(url), {}).get("analysis") or {}
        return not (cached.get("described") and cached.get("v") == ANALYSIS_VERSION)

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
                entry["posted"] = entry.get("posted") or job.get("posted") or None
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
            entry["analysis"] = analysis = analyse(job, t["sector"], entry.get("analysis"), now_dt)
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

    offers = deduplicate(offers)
    if use_ai and not dry_run:
        evaluate_with_ai(offers)

    fresh = {}
    for o in offers:
        entry, analysis = o["entry"], o["analysis"]
        o["score"] = entry["score"] = final_score(entry.get("ai_score", analysis["base"]), analysis["status"])
        posted = entry.get("posted")
        first_seen = None if entry.get("baseline") else entry.get("first_seen")
        fresh.setdefault(o["company"]["name"], []).append(offer_record(
            o["company"], o["url"], o["title"], o["location"], analysis, o["score"],
            posted, entry.get("first_seen"), posted or first_seen, now))

    ok = [r for r in results.values() if r["status"] == "ok"]
    postponed = sum(r["status"] == "postponed" for r in results.values())
    print(f"\n📊 {len(ok)}/{len(results)} sites lus, {postponed} reportés · {sum(r['analyzed'] for r in ok)} offres · "
          f"{sum(r['matched'] for r in ok)} stages · {sum(r['excluded'] for r in ok)} hors période · "
          f"{sum(r['new'] for r in ok)} nouvelles")
    if not dry_run:
        save_seen(seen)
        # Sites non lus à ce passage : leurs offres gardent un sursis, plus court si le site a répondu sans rien lister
        unavailable = {}
        for t in TARGETS:
            r = results.get(t["name"], {})
            if not r.get("analyzed"):
                unavailable[t["name"]] = EMPTY_GRACE if r.get("status") == "ok" else STALE_GRACE
        records = merge_active(fresh, unavailable, now_dt)
        export_jobs(records, now_dt)
        health = export_health(results, TARGETS, now_dt)
        print(f"🌐 docs/jobs.json : {len(records)} offres actives, dont {sum(r['rentree_2027'] for r in records)} pour la rentrée "
              f"2027 et {sum(r['zone'] == 'PACA' for r in records)} en PACA")
        print(f"🩺 docs/health.json : {health['ok']} ok · {health['empty']} vides · {health['postponed']} reportés · {health['error']} en erreur {health['by_error']}")
        if len(targets) == len(TARGETS):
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
               f"Veille de {len(TARGETS)} entreprises · offres découvertes entre le "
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