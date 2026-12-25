"""Connecteurs génériques vers les API publiques des ATS (sans navigateur).

Ajouter une entreprise = ajouter une ligne dans companies.json, par exemple :
  {"name": "Mirakl", "sector": "Tech", "ats": "greenhouse", "company": "mirakl"}

Chaque connecteur renvoie {url: {title, contract, location, posted, description?}}. SmartRecruiters et Workday
ne donnent pas la description dans leurs listes : `ENRICHERS` la récupère, offre par offre, à la demande.
"""

import gzip
import html
import json
import re
import threading
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import quote, unquote, urlencode

from offers import EXCLUDE_RE, KEYWORD_RE, VIE_RE, clean_location, join_location, plain_text, posted_iso

TIMEOUT_S = 25
RETRY_STATUS = {429, 500, 502, 503, 504}
RETRY_DELAYS_S = [6, 15, 30]
# Workday : un seul portail insiste par passage (la file s'arrête ensuite), il peut donc patienter plus longtemps
WORKDAY_RETRY_DELAYS_S = [15, 45, 90]
WORKDAY_MAX_WAIT_S = 480        # attente totale après des refus Workday, sur tout le passage
MAX_RETRY_AFTER_S = 120         # si le serveur demande d'attendre plus longtemps, on renonce pour ce passage
# Écart minimal entre deux requêtes vers une même « voie ». Workday limite par adresse IP et par datacenter,
# toutes entreprises confondues : sans cadence commune, la plupart des portails répondent 429.
# tal.net demande 10 s entre deux pages dans son robots.txt.
MIN_INTERVAL_S = {"workday": 2.2, "workable": 2.0, "smartrecruiters": 0.12, "talnet": 10.0, "sitemap": 0.5}
USER_AGENT = "Mozilla/5.0 (compatible; job-watcher/2.0)"

class RateLimitError(RuntimeError):
    """429 qui persiste après les essais autorisés."""

def retry_after_s(value, now=None):
    """En-tête Retry-After en secondes : nombre de secondes ou date HTTP. None s'il est absent ou illisible."""
    value = (value or "").strip()
    if value.isdecimal():
        return int(value)
    try:
        date = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if date.tzinfo is None:
        date = date.replace(tzinfo=timezone.utc)
    return max(0, (date - (now or datetime.now(timezone.utc))).total_seconds())

class Http:
    """Client JSON minimal : cadence par voie, nouveaux essais sur 429 / 5xx."""

    def __init__(self):
        self.workday_blocked = False         # un 429 Workday a persisté : ne plus interroger Workday
        self._workday_waited = 0
        self._lock = threading.Lock()
        self._next_slot = {}

    def _wait(self, lane, interval):
        with self._lock:
            now = time.monotonic()
            slot = max(now, self._next_slot.get(lane, 0))
            self._next_slot[lane] = slot + interval
        time.sleep(max(0, slot - now))

    def request(self, url, data=None, lane="", interval=0.0):
        headers = {"User-Agent": USER_AGENT, "Accept": "application/json, text/xml;q=0.9, */*;q=0.5",
                   "Accept-Encoding": "gzip"}
        if data is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(data).encode("utf-8")
        workday = lane.startswith("workday")
        delays = WORKDAY_RETRY_DELAYS_S if workday else RETRY_DELAYS_S
        for attempt in range(len(delays) + 1):
            if interval:
                self._wait(lane, interval)
            try:
                with urllib.request.urlopen(urllib.request.Request(url, data=data, headers=headers), timeout=TIMEOUT_S) as r:
                    body = r.read()
                    if r.headers.get("Content-Encoding") == "gzip":
                        body = gzip.decompress(body)     # jusqu'à 10 fois moins à télécharger
                    return body.decode("utf-8", "replace")
            except urllib.error.HTTPError as e:
                delay = delays[attempt] if e.code in RETRY_STATUS and attempt < len(delays) else None
                if delay is not None:
                    asked = retry_after_s(e.headers.get("Retry-After") if e.headers else None) or 0
                    delay = max(delay, asked) if asked <= MAX_RETRY_AFTER_S else None
                if delay is not None and workday:
                    self._workday_waited += delay
                    if self._workday_waited > WORKDAY_MAX_WAIT_S:
                        delay = None
                if delay is None:
                    if e.code != 429:
                        raise RuntimeError(f"HTTP {e.code} sur {url[:80]}") from None
                    self.workday_blocked |= workday
                    raise RateLimitError(f"HTTP 429 sur {url[:80]}") from None
            except (TimeoutError, urllib.error.URLError, ConnectionError) as e:
                if attempt >= 1:
                    reason = getattr(e, "reason", e)
                    kind = "Timeout" if isinstance(reason, TimeoutError) else "Réseau"
                    raise RuntimeError(f"{kind} : {reason or type(e).__name__} sur {url[:80]}") from None
                delay = delays[attempt]
            time.sleep(delay)

    def json(self, url, data=None, **kwargs):
        return json.loads(self.request(url, data, **kwargs))

# --------------------------------------------------------------------------- connecteurs

def fetch_greenhouse(http, c):
    data = http.json(f"https://boards-api.greenhouse.io/v1/boards/{c['company']}/jobs?content=true")
    return {j["absolute_url"]: {"title": j["title"], "contract": "", "location": (j.get("location") or {}).get("name") or "",
                                "posted": posted_iso(j.get("first_published") or j.get("updated_at")),
                                "description": plain_text(j.get("content"))}
            for j in data.get("jobs", [])}

def fetch_lever(http, c):
    host = "api.eu.lever.co" if c.get("region") == "eu" else "api.lever.co"
    jobs = {}
    for j in http.json(f"https://{host}/v0/postings/{c['company']}?mode=json"):
        cat = j.get("categories") or {}
        jobs[j["hostedUrl"]] = {
            "title": j["text"], "contract": cat.get("commitment") or "",
            "location": join_location(cat.get("location"), "" if "," in (cat.get("location") or "") else j.get("country")), "posted": posted_iso(j.get("createdAt")),
            "description": plain_text([j.get("descriptionPlain"), [x.get("content") for x in j.get("lists") or []],
                                       j.get("additionalPlain")])}
    return jobs

def fetch_ashby(http, c):
    data = http.json(f"https://api.ashbyhq.com/posting-api/job-board/{quote(c['company'])}")
    jobs = {}
    for j in data.get("jobs", []):
        if j.get("isListed") is False:
            continue
        address = ((j.get("address") or {}).get("postalAddress")) or {}
        jobs[j["jobUrl"]] = {"title": j["title"], "contract": j.get("employmentType") or "",
                             "location": join_location(j.get("location"), address.get("addressCountry")),
                             "posted": posted_iso(j.get("publishedAt")), "description": plain_text(j.get("descriptionPlain"))}
    return jobs

def _sr_get(http, url):
    return http.json(url, lane="smartrecruiters", interval=MIN_INTERVAL_S["smartrecruiters"])

def fetch_smartrecruiters(http, c):
    """Options : "country": "fr" et "queries": ["stage", ...] pour ne pas parcourir des milliers d'offres."""
    jobs = {}
    base = f"https://api.smartrecruiters.com/v1/companies/{c['company']}/postings"
    for query in c.get("queries") or [""]:
        offset, total = 0, 1
        while offset < min(total, c.get("max_results", 1000)):
            params = {"limit": 100, "offset": offset, **({"country": c["country"]} if c.get("country") else {}),
                      **({"q": query} if query else {})}
            data = _sr_get(http, f"{base}?{urlencode(params)}")
            total = data.get("totalFound", 0)
            for p in data.get("content", []):
                loc = p.get("location") or {}
                jobs[f"https://jobs.smartrecruiters.com/{c['company']}/{p['id']}"] = {
                    "title": p["name"], "contract": (p.get("typeOfEmployment") or {}).get("label", ""),
                    "location": join_location(loc.get("city"), loc.get("region"), (loc.get("country") or "").upper()),
                    "posted": posted_iso(p.get("releasedDate"))}
            offset += 100
    return jobs

def enrich_smartrecruiters(http, c, url, job):
    data = _sr_get(http, f"https://api.smartrecruiters.com/v1/companies/{c['company']}/postings/{url.rsplit('/', 1)[-1]}")
    sections = (data.get("jobAd") or {}).get("sections") or {}
    return plain_text([(sections.get(k) or {}).get("text") for k in ("jobDescription", "qualifications", "additionalInformation")])

def fetch_workable(http, c):
    data = http.json(f"https://apply.workable.com/api/v1/widget/accounts/{c['company']}?details=true",
                     lane="workable", interval=MIN_INTERVAL_S["workable"])
    return {f"https://apply.workable.com/{c['company']}/j/{j['shortcode']}/": {
                "title": j["title"], "contract": j.get("employment_type") or "",
                "location": join_location(j.get("city"), j.get("country")),
                "posted": posted_iso(j.get("published_on") or j.get("created_at")),
                "description": plain_text(j.get("description"))}
            for j in data.get("jobs", [])}

def _workday_call(http, c, path, data=None):
    tenant = c["host"].split(".")[0]
    datacenter = c["host"].split(".")[1]
    return http.json(f"https://{c['host']}/wday/cxs/{c.get('tenant', tenant)}/{c['site']}{path}", data,
                     lane=f"workday:{datacenter}", interval=MIN_INTERVAL_S["workday"])

def fetch_workday(http, c):
    """Options : "keywords", "search_template", "facets" (ex. filtre pays), "location_suffix", "max_results"."""
    jobs = {}
    for kw in c.get("keywords") or ["stage", "intern", "trainee"]:
        search = c.get("search_template", "{keyword}").replace("{keyword}", kw)
        offset, total = 0, 1
        while offset < min(total, c.get("max_results", 100)):
            data = _workday_call(http, c, "/jobs", {"appliedFacets": c.get("facets", {}), "limit": 20,
                                                    "offset": offset, "searchText": search})
            if offset == 0:
                total = data.get("total") or 0
            postings = [p for p in data.get("jobPostings", []) if p.get("externalPath") and p.get("title")]
            for p in postings:
                location = clean_location(p.get("locationsText"))
                jobs[f"https://{c['host']}/en-US/{c['site']}{p['externalPath']}"] = {
                    "title": p["title"], "contract": "", "location": join_location(location, c.get("location_suffix")),
                    "posted": posted_iso(p.get("postedOn"))}
            # Résultats triés par pertinence : une page sans aucun stage annonce la fin des résultats utiles
            if not any(KEYWORD_RE.search(p["title"]) or VIE_RE.search(p["title"]) for p in postings):
                break
            offset += 20
    return jobs

def enrich_workday(http, c, url, job):
    info = _workday_call(http, c, url.split(f"/en-US/{c['site']}", 1)[1]).get("jobPostingInfo") or {}
    if not job.get("location"):
        job["location"] = join_location(info.get("location"), (info.get("country") or {}).get("descriptor"))
    return plain_text(info.get("jobDescription"))

def fetch_recruitee(http, c):
    data = http.json(f"https://{c['company']}.recruitee.com/api/offers/")
    return {o["careers_url"]: {"title": o["title"], "contract": o.get("employment_type_code") or "",
                               "location": join_location(o.get("city"), o.get("country")),
                               "posted": posted_iso(o.get("published_at") or o.get("created_at")),
                               "description": plain_text([o.get("description"), o.get("requirements")])}
            for o in data.get("offers", [])}

def fetch_pinpoint(http, c):
    data = http.json(f"https://{c['company']}.pinpointhq.com/postings.json")
    return {p["url"]: {"title": p["title"], "contract": p.get("employment_type_text") or "",
                       "location": join_location((p.get("location") or {}).get("city"), (p.get("location") or {}).get("name")),
                       "posted": "", "description": plain_text([p.get("description"), p.get("key_responsibilities"),
                                                                p.get("skills_knowledge_expertise")])}
            for p in data.get("data", [])}

def fetch_personio(http, c):
    base = f"https://{c['company']}.jobs.personio.de"
    return {f"{base}/job/{pos.findtext('id')}": {
                "title": pos.findtext("name") or "", "contract": pos.findtext("employmentType") or "",
                "location": pos.findtext("office") or "", "posted": posted_iso(pos.findtext("createdAt")),
                "description": plain_text([v.text for v in pos.iter("value")])}
            for pos in ET.fromstring(http.request(f"{base}/xml")).iter("position")}

def fetch_successfactors(http, c):
    """Portails SAP SuccessFactors : flux public /sitemal.xml, toutes les offres avec leur description (pas de date)."""
    google = "{http://base.google.com/ns/1.0}"
    jobs = {}
    for item in ET.fromstring(http.request(f"https://{c['host']}/sitemal.xml")).iter("item"):
        place = " ".join((item.findtext(f"{google}location") or "").split())
        title = " ".join((item.findtext("title") or "").split()).removesuffix(f"({place})").strip()
        jobs[item.findtext("link").strip()] = {
            "title": title, "contract": "", "location": clean_location(place), "posted": "",
            "description": plain_text(item.findtext("description"))}
    return jobs

def fetch_teamtailor(http, c):
    """Flux public /jobs.rss. "host" : domaine du site carrières."""
    tt = "{https://teamtailor.com/locations}"
    jobs = {}
    for item in ET.fromstring(http.request(f"https://{c['host']}/jobs.rss")).iter("item"):
        place = item.find(f".//{tt}location")
        city, country = ((place.findtext(f"{tt}{k}") or "" for k in ("city", "country")) if place is not None else ("", ""))
        published = item.findtext("pubDate")
        jobs[item.findtext("link").strip()] = {
            "title": " ".join((item.findtext("title") or "").split()), "contract": "", "location": join_location(city, country),
            "posted": posted_iso(parsedate_to_datetime(published).isoformat()) if published else "",
            "description": plain_text(item.findtext("description"))}
    return jobs

_TALNET_OFFER_RE = re.compile(r'(?s)<a class="subject" href="([^"]+/opp/[^"]+)">(.*?)</a>(.*?)(?=<a class="subject"|\Z)')

def fetch_talnet(http, c):
    """Tableaux d'offres publics tal.net. "boards" : un chemin par région."""
    jobs = {}
    for board in c["boards"]:
        page = http.request(f"https://{c['host']}{board}", lane=f"talnet:{c['host']}", interval=MIN_INTERVAL_S["talnet"])
        for url, title, rest in _TALNET_OFFER_RE.findall(page):
            place = re.search(r"(?s)Location:</span>(.*?)</div>", rest)
            jobs[html.unescape(url)] = {"title": plain_text(title), "contract": "", "posted": "",
                                        "location": clean_location(plain_text(place.group(1)) if place else "")}
    if not jobs:
        raise RuntimeError("Aucune offre reconnue sur les tableaux tal.net")
    return jobs

def fetch_sitemap(http, c):
    """Site sans API : offres listées dans sitemap.xml, puis page de chaque stage lue dans son bloc JobPosting.

    "link_pattern" capture la ville puis l'intitulé dans l'adresse. "suffix" complète le lieu.
    """
    pattern, jobs = re.compile(c["link_pattern"]), {}
    slug = lambda text: unquote(text).replace("-", " ").strip()
    for url in map(html.unescape, re.findall(r"<loc>\s*(.*?)\s*</loc>", http.request(f"https://{c['host']}/sitemap.xml"))):
        m = pattern.search(url)
        if m:
            jobs[url] = {"title": slug(m.group(2)).capitalize(), "contract": "", "posted": "",
                         "location": join_location(slug(m.group(1)).title(), c.get("suffix"))}
    todo = [u for u, j in jobs.items() if KEYWORD_RE.search(j["title"]) and not EXCLUDE_RE.search(j["title"])]
    failures = 0
    for url in todo[:MAX_DETAILS["sitemap"]]:
        try:
            page = http.request(url, lane=f"sitemap:{c['host']}", interval=MIN_INTERVAL_S["sitemap"])
            data = json.loads(re.search(r'(?s)<script[^>]*application/ld\+json[^>]*>(.*?)</script>', page).group(1), strict=False)
            jobs[url].update(title=plain_text(data.get("title")) or jobs[url]["title"], posted=posted_iso(data.get("datePosted")),
                             description=plain_text(data.get("description")))
            failures = 0
        except Exception:
            failures += 1                    # l'adresse donne déjà l'intitulé et la ville
            if failures == 3:
                break
    return jobs

CONNECTORS = {
    "greenhouse": fetch_greenhouse, "lever": fetch_lever, "ashby": fetch_ashby, "smartrecruiters": fetch_smartrecruiters,
    "workable": fetch_workable, "workday": fetch_workday, "recruitee": fetch_recruitee, "pinpoint": fetch_pinpoint,
    "personio": fetch_personio, "successfactors": fetch_successfactors, "teamtailor": fetch_teamtailor,
    "talnet": fetch_talnet, "sitemap": fetch_sitemap,
}
ENRICHERS = {"smartrecruiters": enrich_smartrecruiters, "workday": enrich_workday}
# Descriptions récupérées au plus par entreprise et par passage ; le reste suit aux passages suivants
MAX_DETAILS = {"smartrecruiters": 60, "workday": 12, "sitemap": 60}

def lane_of(company):
    """Les portails Workday partagent une limite de débit : une seule file, l'un après l'autre."""
    if company["ats"] == "workday":
        return "workday"
    return f"{company['ats']}:{company['name']}"

def fetch_description(http, company, url, job):
    """Description d'une seule offre, à la demande. Complète aussi job["location"] si la liste ne la donnait pas."""
    return ENRICHERS[company["ats"]](http, company, url, job)

def fetch_company(http, company, wants_detail):
    """Offres d'une entreprise ; `wants_detail(url, job)` dit quelles descriptions valent une requête de plus."""
    jobs = CONNECTORS[company["ats"]](http, company)
    enrich = ENRICHERS.get(company["ats"])
    if enrich:
        todo = [(u, j) for u, j in jobs.items() if wants_detail(u, j)][:MAX_DETAILS[company["ats"]]]
        failures = 0
        for url, job in todo:
            try:
                job["description"] = enrich(http, company, url, job)
                failures = 0
            except RateLimitError:
                break                        # insister ne ferait que prolonger le blocage
            except Exception:
                failures += 1                # la liste reste valable : on réessaiera au prochain passage
                if failures == 3:
                    break
    return jobs
