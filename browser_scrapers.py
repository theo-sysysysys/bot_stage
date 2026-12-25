"""Scrapers des sites sans API ATS publique : pages carrières lues avec Playwright et API maison.

Chaque site tourne dans son propre processus (voir job_watcher.run_all) : un plantage n'affecte pas les autres.
"""

import json
import re
from urllib.parse import quote, unquote, urljoin, urlparse

from offers import KEYWORDS, VIE_RE, clean_location, join_location, plain_text, posted_iso


USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36"
)
REQUEST_TIMEOUT_MS = 30_000

# --------------------------------------------------------------------------- session Playwright

class Session:
    def __init__(self, pw):
        self.pw = pw
        self.api = pw.request.new_context(user_agent=USER_AGENT, timeout=REQUEST_TIMEOUT_MS)
        self._browser = None
        self._context = None

    def new_page(self):
        if self._browser is None:
            try:
                self._browser = self.pw.chromium.launch(headless=True, channel="chrome")
            except Exception:
                self._browser = self.pw.chromium.launch(headless=True)
            self._context = self._browser.new_context(
                user_agent=USER_AGENT, locale="en-US", viewport={"width": 1440, "height": 900})
            self._context.set_default_timeout(REQUEST_TIMEOUT_MS)
        return self._context.new_page()

    def get_json(self, url, **kwargs):
        resp = self.api.get(url, **kwargs)
        if not resp.ok:
            raise RuntimeError(f"HTTP {resp.status} sur {url[:80]}")
        return resp.json()

    def post_json(self, url, data, **kwargs):
        headers = {"Content-Type": "application/json", "Accept": "application/json", **kwargs.pop("headers", {})}
        resp = self.api.post(url, data=json.dumps(data), headers=headers, **kwargs)
        if not resp.ok:
            raise RuntimeError(f"HTTP {resp.status} sur {url[:80]}")
        return resp.json()

    def close(self):
        if self._browser:
            self._browser.close()
        self.api.dispose()

def goto(page, url):
    resp = page.goto(url, wait_until="domcontentloaded", timeout=REQUEST_TIMEOUT_MS)
    if resp and resp.status >= 400:
        raise RuntimeError(f"HTTP {resp.status} sur {url[:80]}")
    try:
        page.wait_for_load_state("networkidle", timeout=REQUEST_TIMEOUT_MS)
    except Exception:
        pass

def expand_keywords(template, keywords=None):
    if "{keyword}" in template:
        return [template.replace("{keyword}", quote(kw)) for kw in keywords or KEYWORDS]
    return [template]

def normalize_url(url):
    parts = urlparse(url.split("#")[0])
    query = "&".join(p for p in parts.query.split("&")
                     if p and p.split("=", 1)[-1].lower() not in {quote(k).lower() for k in KEYWORDS})
    return parts._replace(query=query).geturl()

LINK_DETAILS_JS = """
([pattern, locSelector]) => {
  const re = new RegExp(pattern, 'i');
  const lines = s => (s || '').split('\\n').map(x => x.trim()).filter(Boolean);
  const weak = s => !s || s.length < 4 || /^[\\d\\s\\/.:-]+$/.test(s) ||
    /^(view|voir|read|en savoir|apply|postuler|details?|détails|more|plus|learn|découvrir)\\b/i.test(s);
  const heading = n => { const h = n.querySelector('h1,h2,h3,h4,h5,[class*="title" i]'); return h ? lines(h.innerText)[0] : ''; };
  const LOC = (locSelector ? locSelector + ',' : '') +
    '[class*="location" i],[class*="lieu" i],[class*="city" i],[class*="localisation" i],' +
    '[itemprop*="address" i],[data-automation-id*="location" i],[data-ph-at-id*="location" i],[data-tag*="location" i]';
  const isLabel = l => /^(locations?|lieux?|localisation|ville|city|standort)\\s*:?$/i.test(l);
  const valueOf = el => {
    const all = lines(el.innerText);
    const own = all.filter(l => !isLabel(l)).join(', ');
    if (own || !all.length) return own;
    const next = el.nextElementSibling;
    return next ? lines(next.innerText).join(', ') : '';
  };
  const location = n => {
    const els = locSelector ? [...n.querySelectorAll(locSelector), ...n.querySelectorAll(LOC)] : [...n.querySelectorAll(LOC)];
    for (const el of els) {
      const t = valueOf(el);
      if (t && t.length < 100) return t;
    }
    return '';
  };
  const ownsOtherJob = (n, href) => [...n.querySelectorAll('a[href]')].some(a => a.href !== href && re.test(a.href));
  const POSTED = /\\b(posted|publi\\w*|mis en ligne|ver(ö|oe)ffentlicht|ago|il y a|today|yesterday|aujourd|hier|heute|gestern)\\b/i;
  const postedOf = n => {
    const t = n.querySelector('time[datetime]');
    if (t) return t.getAttribute('datetime');
    return lines(n.innerText).find(l => l.length < 120 && POSTED.test(l)) || '';
  };
  return [...document.querySelectorAll('a[href]')].filter(e => re.test(e.href)).map(e => {
    let title = heading(e) || lines(e.innerText).find(l => !weak(l)) || '';
    let loc = location(e);
    let node = e;
    for (let i = 0; i < 6 && node.parentElement && (weak(title) || !loc); i++) {
      if (ownsOtherJob(node.parentElement, e.href)) break;
      node = node.parentElement;
      if (weak(title)) title = heading(node) || title;
      if (!loc) loc = location(node);
    }
    if (weak(title)) title = e.getAttribute('aria-label') || e.title || '';
    let posted = postedOf(e);
    for (let n = e, i = 0; !posted && i < 6 && n.parentElement && !ownsOtherJob(n.parentElement, e.href); i++) {
      n = n.parentElement;
      posted = postedOf(n);
    }
    return {href: e.href, text: weak(title) ? '' : title, location: loc, posted};
  });
}
"""

# --------------------------------------------------------------------------- extracteurs

def extract_links(s, t):
    jobs = {}
    pattern = re.compile(t["link_pattern"], re.IGNORECASE)
    page = s.new_page()
    urls = [u for tpl in t["urls"] for u in expand_keywords(tpl, t.get("search_keywords"))]
    errors = []
    for url in urls:
        try:
            goto(page, url)
        except Exception as e:
            errors.append(str(e).splitlines()[0])
            continue
        for link in page.evaluate(LINK_DETAILS_JS, [t["link_pattern"], t.get("location_selector", "")]):
            href = normalize_url(link["href"])
            if not href.startswith("http") or not pattern.search(href):
                continue
            known = jobs.get(href)
            posted = posted_iso(link["posted"])
            if not known or (link["text"] and not known["title"]):
                jobs[href] = {"title": link["text"], "contract": "", "location": link["location"],
                              "posted": posted or (known or {}).get("posted", "")}
            else:
                if link["location"] and not known["location"]:
                    known["location"] = link["location"]
                if posted and not known["posted"]:
                    known["posted"] = posted
    if errors and len(errors) == len(urls):
        raise RuntimeError(errors[0])
    for href, job in jobs.items():
        if not job["title"]:
            job["title"] = unquote(urlparse(href).path.rstrip("/").split("/")[-1]).replace("-", " ")
        if not job["location"] and t.get("location_from_url"):
            m = re.search(t["location_from_url"], href)
            if m:
                job["location"] = unquote(m.group(1)).replace("-", " ").title()
        job["location"] = clean_location(job["location"])
    return jobs

def extract_lvmh_api(s, t):
    page = s.new_page()
    goto(page, t["url"])
    api = urljoin(page.url, "/api/search")
    queries = [{"filters": 'category:job AND contractFilter:"Internship"', "query": ""}]
    queries += [{"filters": "category:job", "query": kw, "typoTolerance": False} for kw in KEYWORDS]
    jobs = {}
    for params in queries:
        page_num, nb_pages = 0, 1
        while page_num < nb_pages:
            body = {"queries": [{"indexName": "PRD-en-us-timestamp-desc",
                                 "params": {**params, "hitsPerPage": 1000, "page": page_num}}]}
            resp = page.request.post(api, data=json.dumps(body), headers={"content-type": "application/json"})
            result = resp.json()["results"][0]
            nb_pages = result["nbPages"]
            for hit in result["hits"]:
                url = f"https://www.lvmh.com/en/join-us/our-job-offers/{hit['objectID']}"
                maison = f" — {hit['maison']}" if hit.get("maison") else ""
                jobs[url] = {"title": f"{hit['name']}{maison}",
                             "contract": hit.get("contractFilter") or hit.get("contract") or "",
                             "location": join_location(hit.get("city"), hit.get("country")),
                             "posted": posted_iso(hit.get("publicationTimestamp")),
                             "description": plain_text(hit.get("description"))}
            page_num += 1
    return jobs

def extract_porsche_api(s, t):
    data = {
        "LanguageCode": "EN",
        "SearchParameters": {"FirstItem": 1, "CountItem": 5000,
                             "MatchedObjectDescriptor": ["ID", "PositionTitle", "PositionURI", "CareerLevel.Name",
                                                         "PositionLocation.CityName", "PositionLocation.CountryName",
                                                         "PublicationStartDate"]},
        "SearchCriteria": [{"CriterionName": "PublicationChannel.Code", "CriterionValue": ["12"]}],
    }
    api = "https://porsche-beesite-production-gjb.app.beesite.de/search/?data=" + quote(json.dumps(data))
    result = s.get_json(api, headers={"Origin": "https://jobs.porsche.com", "Referer": t["url"]})
    jobs = {}
    for item in result["SearchResult"]["SearchResultItems"]:
        d = item["MatchedObjectDescriptor"]
        loc = (d.get("PositionLocation") or [{}])[0]
        jobs[d["PositionURI"]] = {"title": d["PositionTitle"],
                                  "contract": " ".join(c["Name"] for c in d.get("CareerLevel", [])),
                                  "location": join_location(loc.get("CityName"), loc.get("CountryName")),
                                  "posted": posted_iso(d.get("PublicationStartDate"))}
    return jobs

def extract_capgemini_api(s, t):
    jobs = {}
    for kw in KEYWORDS:
        data = s.get_json("https://cg-jobstream-api.azurewebsites.net/api/job-search"
                          f"?page=1&size=100&country_code=fr-fr&search_term={quote(kw)}")
        for j in data.get("data", []):
            if t.get("brand") and j.get("brand") != t["brand"]:
                continue
            jobs[j["apply_job_url"]] = {"title": j["title"], "contract": j.get("contract_type", ""),
                                        "location": j.get("location") or "", "posted": posted_iso(j.get("updated_at")),
                                        "description": plain_text(j.get("description"))}
    return jobs

def extract_head_api(s, t):
    data = s.get_json("https://m2apps.head.com/api/2/head/en-GB/jobs/jobs.json?key=XodujCJIBr")
    return {f"https://www.head.com/en_GB/jobs?job={j['id']}": {"title": j["title"], "contract": j.get("duration") or "",
                                                              "location": join_location(j.get("location"), j.get("country")),
                                                              "posted": posted_iso(j.get("date")),
                                                              "description": plain_text(
                                                                  [v for k, v in j.items() if isinstance(v, list)])}
            for j in data.get("data", [])}

def vie_job(offer):
    """Offre de Mon Volontariat International au format commun. L'intitulé ne dit pas « VIE » : on l'ajoute."""
    kind = offer.get("missionType") or "VIE"
    title = " ".join((offer.get("missionTitle") or "").split())
    employer = " ".join((offer.get("organizationName") or "").split())
    label = "" if VIE_RE.search(title) else "VIE – " if kind == "VIE" else "Volontariat international (VIA) – "
    start = re.match(r"(\d{4})-(\d\d)", offer.get("missionStartDate") or "")
    facts = (f"Date de début : {start.group(2)}/{start.group(1)}. " if start else "") + \
            (f"Durée : {offer['missionDuration']} mois. " if offer.get("missionDuration") else "")
    return {"title": f"{label}{title}" + (f" — {employer}" if employer else ""), "contract": kind,
            "location": join_location((offer.get("cityName") or "").title(), (offer.get("countryName") or "").title()),
            "posted": posted_iso(offer.get("creationDate")),
            "description": facts + plain_text([offer.get("missionDescription"), offer.get("missionProfile")])}

def extract_vie(s, t):
    """Mon Volontariat International (Business France) : page publique, une recherche par mot-clé puis « Voir plus d'offres »."""
    page = s.new_page()
    # La page n'a besoin ni des images ni des polices
    page.route("**/*", lambda r: r.abort() if r.request.resource_type in ("image", "font", "media") else r.continue_())
    jobs, answered = {}, 0
    for keyword in t["search_keywords"]:
        total = None
        for click in range(t.get("max_pages", 15)):
            try:
                with page.expect_response(lambda r: r.url.endswith("/Offers/search") and r.request.method == "POST", timeout=15_000) as answer:
                    if click:
                        # clic direct sur le bouton : le bandeau cookies, laissé sans réponse, recouvre la page
                        page.locator("a.see-more-btn").evaluate("b => b.click()", timeout=5_000)
                    else:
                        page.goto(f"{t['url']}?query={quote(keyword)}", wait_until="domcontentloaded")
                data = answer.value.json()
            except Exception:
                break
            answered += 1
            total = data.get("count") or 0
            found = data.get("result") or []
            jobs.update({f"{t['url'].rsplit('/', 1)[0]}/{o['id']}": vie_job(o) for o in found})
            if not found or (click + 1) * len(found) >= total or len(found) < 6:
                break
    if not answered:
        raise RuntimeError("La recherche d'offres VIE n'a pas répondu")
    return jobs

EXTRACTORS = {
    "links": extract_links, "lvmh_api": extract_lvmh_api, "porsche_api": extract_porsche_api,
    "capgemini_api": extract_capgemini_api, "head_api": extract_head_api, "vie": extract_vie,
}

def worker(target, out_queue):
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            session = Session(pw)
            try:
                jobs = EXTRACTORS[target["scraper"]](session, target)
            finally:
                session.close()
        out_queue.put(("ok", jobs))
    except Exception as e:
        msg = str(e).strip().splitlines()[0] if str(e).strip() else type(e).__name__
        out_queue.put(("error", f"{type(e).__name__}: {msg[:150]}"))
