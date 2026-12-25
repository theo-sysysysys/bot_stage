"""Sources, liens manuels, dates approximatives, offres anciennes et villes, sans réseau : python3 -m unittest test_sources_data"""
import contextlib
import io
import json
import re
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import ats_connectors as ats
import browser_scrapers as bs
import job_watcher as jw
import offers
import site_export as se
import test_pipeline as tp
from offers import OVER_30_DAYS, analysis_of, final_note, is_match, is_older_than_year, location_tier, posted_iso, rate_offer

NOW = datetime(2026, 12, 25, 12, tzinfo=timezone.utc)
COMPANIES = json.loads(Path(jw.__file__).with_name("companies.json").read_text(encoding="utf-8"))
BY_NAME = {c["name"]: c for c in COMPANIES}

def days_ago(n, now=None):
    return ((now or jw.utc_now()) - timedelta(days=n)).isoformat(timespec="seconds")

class PostedOver30Days(unittest.TestCase):
    def test_no_invented_date(self):
        for text in ("Posted 30+ Days Ago", "30+ days ago", "Posted 30 + days ago", "Offre publiée il y a plus de 30 jours",
                     "il y a plus de 30 jours", "Publiée il y a 30+ jours", "Posted more than 30 days ago", "vor mehr als 30 Tagen"):
            with self.subTest(text):
                self.assertEqual(posted_iso(text, NOW), OVER_30_DAYS)
        self.assertIsNone(offers.parse_date(OVER_30_DAYS))

    def test_exact_durations_still_give_a_date(self):
        for text, days in (("Posted 29 Days Ago", 29), ("Posted 30 Days Ago", 30), ("Offre publiée il y a 11 jours", 11), ("Posted Today", 0)):
            self.assertEqual(posted_iso(text, NOW), days_ago(days, NOW).replace(".000000", ""))
        self.assertEqual(posted_iso("Plus de 30 jours de congés"), "")

    def test_public_fields(self):
        dates = se.date_fields(OVER_30_DAYS, "2026-12-23T09:00:00+00:00", NOW, "2026-12-23T09:00:00+00:00")
        self.assertEqual((dates["published_at"], dates["published_approx"], dates["fresh_at"], dates["older_than_year"]),
                         (None, "30+", None, False))          # pas de tag « Nouveau » sur une annonce d'au moins un mois
        dates = se.date_fields(days_ago(3, NOW), None, NOW)
        self.assertEqual((dates["published_approx"], dates["fresh_at"]), (None, dates["published_at"]))

    def test_site_shows_the_wording(self):
        app = (Path(jw.__file__).parent / "docs" / "app.js").read_text(encoding="utf-8")
        self.assertIn("Publiée il y a plus de 30 jours", app)

    def test_old_false_dates_are_recognised(self):
        found = "2026-12-23T09:43:41+00:00"
        self.assertTrue(jw.false_30_days({"posted": "2026-11-23T09:50:54+00:00", "first_seen": found}))
        self.assertTrue(jw.false_30_days({"posted": "2026-11-23T09:45:35+00:00", "first_seen": "2026-10-01T16:45:31+00:00"}))
        self.assertTrue(jw.false_30_days({"posted": "2026-10-25T14:20:09+00:00", "first_seen": "2026-11-24T14:15:00+00:00"}))
        for posted in ("2026-11-24T09:50:54+00:00", "2026-12-10T09:50:54+00:00", OVER_30_DAYS, None, ""):
            self.assertFalse(jw.false_30_days({"posted": posted, "first_seen": found}), posted)

class Memory(unittest.TestCase):
    run_with = tp.Pipeline.run_with
    WD = {"name": "Alpha", "sector": "Conseil", "ats": "workday", "host": "a.wd3.myworkdayjobs.com", "site": "x"}

    def setUp(self):
        tp.Pipeline.setUp(self)

    def seed(self, **entries):
        base = {"location": "Singapore", "first_seen": "2026-12-23T09:43:41+00:00", "last_seen": jw.utc_now().date().isoformat()}
        jw.SEEN_FILE.write_text(json.dumps({f"https://x/{k}": {**base, **e} for k, e in entries.items()}), encoding="utf-8")

    def test_only_workday_dates_are_corrected(self):
        fake = "2026-11-23T09:50:54+00:00"
        self.seed(a={"company": "Alpha", "title": "Stage", "posted": fake}, b={"company": "Beta", "title": "Stage", "posted": fake})
        with mock.patch.object(jw, "TARGETS", [self.WD, tp.B]):
            seen = jw.load_seen()
        self.assertEqual([e["posted"] for e in seen.values()], [OVER_30_DAYS, fake])

    def test_exact_date_is_kept_when_the_site_becomes_vague(self):
        exact, url = days_ago(20), "https://a/1"
        self.run_with({url: tp.job("Strategy Intern", "Singapore", posted=exact)}, {})
        jobs, _, _ = self.run_with({url: tp.job("Strategy Intern", "Singapore", posted=OVER_30_DAYS)}, {})
        self.assertEqual((jobs[0]["published_at"], jobs[0]["published_approx"]), (exact, None))

    def test_vague_date_through_the_pipeline(self):
        site = {"https://a/1": tp.job("Strategy Intern", "Singapore", posted=OVER_30_DAYS)}
        jobs, _, seen = self.run_with(site, {})
        self.assertEqual((jobs[0]["published_at"], jobs[0]["published_approx"]), (None, "30+"))
        jobs, _, _ = self.run_with("TimeoutError: Timeout", {})          # site en panne : même affichage
        self.assertEqual((jobs[0]["published_at"], jobs[0]["published_approx"]), (None, "30+"))

    def test_dated_duplicate_wins_over_a_vague_one(self):
        jobs, _, _ = self.run_with({"https://a/1": tp.job("Strategy Intern", "Singapore", posted=OVER_30_DAYS),
                                    "https://a/2": tp.job("Strategy Intern", "Singapore", posted=days_ago(2))}, {})
        self.assertEqual([j["url"] for j in jobs], ["https://a/2"])

    def test_old_offer_is_flagged_and_capped(self):
        jobs, _, _ = self.run_with({"https://a/1": tp.job("Internship in Strategy", "New York", posted="2018-10-29T00:00:00+00:00"),
                                    "https://a/2": tp.job("Strategy Intern", "New York")}, {})
        recent, old = jobs                                               # la récente passe devant
        self.assertEqual((recent["older_than_year"], old["older_than_year"]), (False, True))
        self.assertGreater(recent["score"], 4)
        self.assertLessEqual(old["score"], 4)
        self.assertIn("– publiée > 1 an", old["score_reasons"])

    def test_manual_sites_and_first_reading(self):
        manual = {"name": "Fermé", "sector": "Conseil", "manual": True, "url": "https://ferme.example/jobs", "reason": "Refuse les robots."}
        added = {"name": "Ajoutée", "sector": "Transport", "ats": "successfactors", "host": "x"}
        asked = []

        def run_all(targets, wants_detail):
            for t in targets:
                asked.append(t["name"])
                yield t, "ok", {f"https://{t['name']}/{n}": tp.job(f"Stage Stratégie {n} - Septembre 2027", "Nice, FR") for n in range(count)}, 1.0
        targets = [tp.A, manual, added]
        with (mock.patch.object(jw, "TARGETS", targets), mock.patch.object(jw, "run_all", run_all), contextlib.redirect_stdout(io.StringIO())):
            count = 8
            jw.run_scrape(targets, dry_run=False)
            self.assertEqual(self.sent, [])                              # premier relevé : aucune rafale
            count = 9
            jw.run_scrape(targets, dry_run=False)
        self.assertEqual(len(self.sent), 1)                              # ensuite, les vraies nouveautés seulement
        self.assertIn("2 pépites", self.sent[0]["text"])
        self.assertNotIn("Fermé", asked)
        health = json.loads(se.HEALTH_FILE.read_text())
        row = next(s for s in health["scrapers"] if s["company"] == "Fermé")
        self.assertEqual((row["status"], row["url"], row["error"], row["message"]), ("manual", manual["url"], None, manual["reason"]))
        self.assertEqual({k: health["summary"][k] for k in ("total", "manual", "ok", "error", "empty")},
                         {"total": 2, "manual": 1, "ok": 2, "error": 0, "empty": 0})
        stats = json.loads(jw.STATS_FILE.read_text())[-1]
        self.assertEqual((stats["sites"], stats["errors"]), (2, 0))

class Rotation(unittest.TestCase):
    def test_repaired_portal_is_read_first(self):
        portals = [{"name": n, "ats": "workday"} for n in ("Un", "Deux", "Réparé")]
        health = {"Un": {"source": "workday", "tried_at": "2026-12-01"}, "Deux": {"source": "workday", "tried_at": "2026-12-02"},
                  "Réparé": {"source": "site web", "tried_at": "2026-12-25"}}
        with mock.patch.object(jw, "WORKDAY_BATCH", 1):
            selected, _ = jw.workday_rotation(portals, health)
        self.assertEqual([t["name"] for t in selected], ["Réparé"])

class OldOffers(unittest.TestCase):
    def test_limit(self):
        self.assertTrue(is_older_than_year("2018-10-29T00:00:00+00:00", NOW))
        self.assertTrue(is_older_than_year(days_ago(366, NOW), NOW))
        for posted in (days_ago(364, NOW), OVER_30_DAYS, "", None):
            self.assertFalse(is_older_than_year(posted, NOW))

    def test_cap_also_applies_to_an_ai_score(self):
        analysis = analysis_of("Internship in Strategy & Data Science")
        rating = rate_offer("Internship in Strategy & Data Science", "New York, US", "Ekimetrics", "Conseil", analysis, "2018-10-29T00:00:00+00:00")
        self.assertEqual(final_note(rating, analysis["status"], 9.5), (4.0, "rules"))

class Places(unittest.TestCase):
    def test_french_towns(self):
        for place in ("Compiègne", "Verneuil-en-Halatte", "Chamant", "Courchevel", "Le Meux", "MANUFACTURING VENETTE FB", "Maisons-Alfort",
                      "Montigny-le-Bretonneux", "Neuilly - 136 CDG", "PRE-SAINT-GERVAIS", "Thuir", "Fontainebleau", "Yvelines",
                      "Saint Barthélemy, French Overseas Departments and Territories", "Saint-Denis, RE", "Petitville, FR", "Petitville (60)",
                      "Lyon, RA, FR", "Paris, XX", offers.clean_location("F-60200 Petitville")):
            with self.subTest(place):
                self.assertEqual(location_tier(place), "france")
                rating = rate_offer("Strategy Intern - September 2027", place, "BCG", "Conseil", analysis_of("Strategy Intern - September 2027"))
                self.assertLessEqual(final_note(rating, "target")[0], 4)

    def test_foreign_places(self):
        for place in ("London", "Singapore", "Geneva", "Genève, CH", "Luxembourg", "Zurich (Z183)", "Paris, TX", "Paris, Texas",
                      "Brest, Belarus", "New Orleans, LA", "Versailles, KY, US", "Laval, Canada", "London, Paris", "LE LOCLE", "Monaco",
                      "Milan, IT, 20121", "Nice, US", "Katowice, Śląskie, PL"):
            with self.subTest(place):
                self.assertEqual(location_tier(place), "international")

    def test_paca_is_unchanged(self):
        for place in ("Nice, FR", "Marseille", "Manosque, Provence-Alpes-Côte d'Azur (PACA), FR", "Aix-en-Provence (13)", "Petitville (83)"):
            self.assertEqual(location_tier(place), "paca")

class Vie(unittest.TestCase):
    def match(self, title, contract=""):
        return is_match("https://x/offres/1", {"title": title, "contract": contract})

    def test_vie_titles_are_collected(self):
        for title in ("VIE BRAZIL - Business Analyst", "V.I.E - Chef de produit", "V.I.E. Marketing Singapour", "Talent Specialist - VIE",
                      "Volontariat International - Business Development", "“VIE 2027- Business Development Support"):
            self.assertTrue(self.match(title), title)

    def test_ordinary_jobs_are_still_refused(self):
        for title, contract in (("Business Developer", "CDI"), ("Responsable programme VIE", "CDI"), ("VIE Coordinator (CDD)", ""),
                                ("CONSEILLER ASSURANCE VIE", ""), ("CHARGÉ DE QUALITÉ DE VIE AU TRAVAIL", ""), ("ASSISTANT VIE SCOLAIRE", ""),
                                ("Gestionnaire sciences de la vie", ""), ("Movie Producer", ""), ("Chef de projet", "CDD")):
            self.assertFalse(self.match(title, contract), title)

    def test_business_france_offer(self):
        job = bs.vie_job({"missionTitle": "Business Developer (H/F)", "missionType": "VIE", "organizationName": "EXEMPLE SA", "missionDuration": 12,
                          "cityName": "SINGAPOUR", "countryName": "SINGAPOUR", "missionStartDate": "2027-09-01T00:00:00",
                          "creationDate": "2026-12-20T10:00:00", "missionDescription": "Développer le marché."})
        self.assertEqual((job["title"], job["location"]), ("VIE – Business Developer (H/F) — EXEMPLE SA", "Singapour"))
        self.assertTrue(is_match("https://x/offres/1", job))
        analysis = analysis_of(job["title"], job["description"])
        self.assertEqual((analysis["status"], analysis["start"], analysis["duration"]), ("target", "Septembre 2027", "12 mois"))
        rating = rate_offer(job["title"], job["location"], "Mon Volontariat International", "Institutions", analysis, job["posted"])
        self.assertIn("+ VIE", rating["reasons"])
        self.assertGreaterEqual(final_note(rating, "target")[0], 8)
        self.assertEqual(bs.vie_job({"missionTitle": "V.I.E. - Data Analyst"})["title"], "V.I.E. - Data Analyst")

class Connectors(unittest.TestCase):
    def fetch(self, config, pages):
        """`pages` : {fin d'adresse: corps}."""
        def request(http, url, *a, **k):
            return next(body for end, body in pages.items() if url.endswith(end))
        with mock.patch.object(ats.Http, "request", request):
            return ats.fetch_company(ats.Http(), config, lambda u, j: False)

    def test_successfactors(self):
        jobs = self.fetch({"ats": "successfactors", "host": "h"}, {"/sitemal.xml": """<rss xmlns:g="http://base.google.com/ns/1.0"><channel><item>
            <title>Stage - Achats (H/F) (Marseille, FR, 13002)</title><description>&lt;p&gt;Texte&lt;/p&gt;</description>
            <link>https://h/job/1/</link><g:location>Marseille, FR, 13002</g:location></item></channel></rss>"""})
        self.assertEqual(jobs, {"https://h/job/1/": {"title": "Stage - Achats (H/F)", "contract": "", "location": "Marseille, FR",
                                                     "posted": "", "description": "Texte"}})

    def test_teamtailor(self):
        jobs = self.fetch({"ats": "teamtailor", "host": "h"}, {"/jobs.rss": """<rss xmlns:tt="https://teamtailor.com/locations"><channel><item>
            <title>Stage - Business Developer</title><description>Texte</description><pubDate>Tue, 15 Sep 2026 13:57:33 +0200</pubDate>
            <link>https://h/jobs/1</link><tt:locations><tt:location><tt:city>Aix-en-Provence</tt:city><tt:country>France</tt:country>
            </tt:location></tt:locations></item></channel></rss>"""})
        self.assertEqual((jobs["https://h/jobs/1"]["location"], jobs["https://h/jobs/1"]["posted"]),
                         ("Aix-en-Provence, France", "2026-09-15T11:57:33+00:00"))

    def test_talnet(self):
        tile = ('<a class="subject" href="https://h/opp/{0}-X/en-GB">\n {1} </a></h3><div><span class="l">Location:</span> {2}</div>')
        config = {"ats": "talnet", "host": "h", "boards": ["/a/", "/b/"]}
        jobs = self.fetch(config, {"/a/": tile.format(1, "Associate Intern &amp; Co", "Munich") + tile.format(2, "Consultant", "Paris"),
                                   "/b/": tile.format(3, "Analyst", "Tokyo")})
        self.assertEqual([(j["title"], j["location"]) for j in jobs.values()],
                         [("Associate Intern & Co", "Munich"), ("Consultant", "Paris"), ("Analyst", "Tokyo")])
        with self.assertRaises(RuntimeError):                # page modifiée : une erreur visible, pas un site « vide »
            self.fetch(config, {"/a/": "", "/b/": ""})

    def test_sitemap(self):
        page = '<script type="application/ld+json">{"title": "Consultant Stagiaire en Stratégie IT F/H", "datePosted": "2026-12-20", "description": "Texte"}</script>'
        jobs = self.fetch(BY_NAME["KPMG"], {
            "/sitemap.xml": "<loc>https://h/emploi/courbevoie/consultant-stagiaire-en-strategie-it-f-h/2913/1</loc><loc>https://h/emploi/lyon/manager/2913/2</loc>"
                            "<loc>https://h/emploi/nice/stagiaire-marketing/2913/3</loc><loc>https://h/recherche-d'offres</loc>",
            "/1": page, "/3": "page illisible"})
        self.assertEqual([(j["title"], j["location"]) for j in jobs.values()],
                         [("Consultant Stagiaire en Stratégie IT F/H", "Courbevoie, FR"), ("Manager", "Lyon, FR"), ("Stagiaire marketing", "Nice, FR")])

class CompaniesFile(unittest.TestCase):
    NEEDS = {"workday": ("host", "site"), "successfactors": ("host",), "teamtailor": ("host",), "talnet": ("host", "boards"),
             "sitemap": ("host", "link_pattern")}

    def test_every_entry_is_usable(self):
        names = [c["name"] for c in COMPANIES]
        self.assertEqual(len(names), len(set(names)))
        places = [json.dumps({k: v for k, v in c.items() if k not in ("name", "sector", "reason")}, sort_keys=True) for c in COMPANIES]
        self.assertEqual(len(places), len(set(places)))      # deux noms pour la même source
        for c in COMPANIES:
            with self.subTest(c["name"]):
                self.assertTrue(c["sector"])
                self.assertEqual(sum(k in c for k in ("ats", "scraper", "manual")), 1)
                if c.get("manual"):
                    self.assertRegex(c["url"], r"^https://")
                    self.assertTrue(c["reason"])
                elif "ats" in c:
                    self.assertIn(c["ats"], ats.CONNECTORS)
                    for key in self.NEEDS.get(c["ats"], ("company",)):
                        self.assertTrue(c.get(key), key)
                else:
                    self.assertIn(c["scraper"], bs.EXTRACTORS)
                    self.assertTrue(all(re.match(r"https://", u) for u in c.get("urls", [c.get("url", "https://")])))

    def test_lot_4_sources(self):
        kinds = {n: "manual" if BY_NAME[n].get("manual") else BY_NAME[n].get("ats") or BY_NAME[n]["scraper"] for n in (
            "Rolex", "Bain & Company", "Kearney", "L.E.K. Consulting", "KPMG", "CMA CGM", "Caisse d'Epargne CEPAC", "Voyage Privé",
            "L'Occitane", "McKinsey & Company", "Mon Volontariat International")}
        self.assertEqual(list(kinds.values()), ["successfactors", "manual", "workday", "talnet", "sitemap", "successfactors", "manual",
                                                "teamtailor", "successfactors", "manual", "vie"])

if __name__ == "__main__":
    unittest.main()
