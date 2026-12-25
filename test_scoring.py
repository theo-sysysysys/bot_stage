"""Barème, file Gemini et descriptions à la demande, sans réseau : python3 -m unittest test_scoring"""
import contextlib
import io
import json
import types
import unittest
from pathlib import Path
from unittest import mock

import ai_evaluator as ai
import ats_connectors as ats
import job_watcher as jw
import scoring_rules as rules
import site_export as se
import test_pipeline as tp
import test_privacy as priv
import test_resilience as res
from offers import analysis_of, final_note, rate_offer

LUXE, HORLO = ("LVMH", "Luxe"), ("Rolex", "Luxe")
STRAT, PWC = ("BCG", "Conseil"), ("PwC (Strategy&)", "Big 4")

def note(title, place="Milan, IT", company=STRAT, description="", ai_score=None):
    analysis = analysis_of(title, description)
    rating = rate_offer(title, place, *company, analysis)
    return final_note(rating, analysis["status"], ai_score)[0], rating

class Rules(unittest.TestCase):
    def capped(self, reason, *args, **kw):
        with self.subTest(args):
            score, rating = note(*args, **kw)
            self.assertLessEqual(score, 4)
            self.assertTrue(any(reason in r for r in rating["eliminated"]), rating)
            self.assertEqual(note(*args, **kw, ai_score=9.5)[0], 4)      # même déjà bien notée par l'IA

    def accepted(self, *args, **kw):
        with self.subTest(args):
            score, rating = note(*args, **kw)
            self.assertEqual(rating["eliminated"], [])
            self.assertGreater(score, 4)

    def test_france_outside_paca(self):
        for place in ("Paris, FR", "Lyon, France", "Courbevoie, IDF, FR"):
            self.capped("France hors PACA", "Stage Conseil en stratégie - Septembre 2027", place)
        self.accepted("Stage Conseil en stratégie", "Marseille, FR")
        self.accepted("Strategy Intern", "London, Paris, New York")         # ouverte aussi à l'étranger

    def test_end_of_studies(self):
        self.capped("fins d'études", "Stage de fin d'études - Consultant", "Nice, FR")
        self.capped("fins d'études", "Stage de fin d’études - Consultant·e", "Nice, FR")
        self.capped("fins d'études", "Stage Consultant", "Nice, FR", description="Vous recherchez un stage de fin d'études.")
        for title in ("Stage de fin d'études ou césure - Consultant", "Stage césure / fin d'études - Consultant"):
            self.accepted(title, "Nice, FR")
        self.accepted("Stage de fin d'études - Consultant", "Nice, FR", description="Ouvert aux étudiants en année de césure.")

    def test_duration(self):
        for title in ("Strategy Intern (3 months)", "Stage Stratégie 2-3 mois", "Strategy Intern - 10 weeks"):
            self.capped("moins de 4 mois", title)
        self.capped("moins de 4 mois", "Strategy Intern", description="Stage d'une durée de 2 mois.")
        for title in ("Strategy Intern (4 months)", "Stage Stratégie 3-6 mois", "Strategy Intern - 24 weeks"):
            self.accepted(title)
        self.accepted("Strategy Intern", description="Contrat avec période d'essai de 2 mois.")

    def test_technical(self):
        for title in ("Stage Développeur Java", "Stage - Ingénieur(e) systèmes", "Cybersecurity Consultant Intern",
                      "Software Engineer Intern", "Data Scientist Intern", "IT Support Intern"):
            self.capped("technique", title)
        for title in ("Business Developer Intern", "Stage Développeur commercial", "Strategy & Data Science Internship"):
            self.accepted(title)

    def test_shop(self):
        for title in ("Stage - Conseiller de Vente (H/F)", "STAGE - Conseiller.e de ventes", "Client Advisor Intern", "Retail Intern",
                      "Boutique Intern", "Store Sales Intern"):
            self.capped("boutique", title, "Milan, IT", LUXE)
        self.accepted("Retail Strategy Intern", "Milan, IT", LUXE)
        self.accepted("Store Design Strategy Intern", "Milan, IT", LUXE)

    def test_language(self):
        for text in ("Fluent English and German required.", "Maîtrise de l’espagnol exigée.", "Italian native speaker",
                     "Business level Japanese is mandatory", "Mandarin courant indispensable"):
            self.capped("langue exigée", "Strategy Intern", description=text)
        self.capped("espagnol", "Consultant Intern - Spanish speaker")
        self.capped("allemand", "Praktikum Strategie", "Stuttgart, Germany")
        for text in ("Fluent in English. German is a plus.", "Anglais courant ; l'allemand serait un atout.",
                     "Fluent in English or German.", "Our Italian team is based in Milan.", "Fluent English and French required"):
            self.accepted("Strategy Intern", description=text)

    def test_pure_finance(self):
        self.capped("finance pure", "Corporate Finance Intern", "London, UK", PWC)
        self.capped("finance pure", "Stage Contrôle de gestion", "Nice, FR", ("Amadeus", "Tech"))
        self.capped("finance pure", "Stage Contrôle de gestion", "Nice, FR", LUXE)     # l'exception ne vaut qu'à l'étranger
        self.accepted("Finance Intern", "Geneva, CH", HORLO)
        self.accepted("Management Controller Intern", "London, UK", LUXE)
        self.accepted("Finance & Strategy Intern")
        self.accepted("Talent Acquisition Strategy Intern")

    def test_vie_is_accepted(self):
        score, rating = note("VIE Business Development (12 months)", "Singapore")
        self.assertEqual(rating["eliminated"], [])
        self.assertIn("+ VIE", rating["reasons"])
        self.assertGreaterEqual(score, 8)
        self.assertNotIn("+ VIE", note("Stage stratégie - vie associative")[1]["reasons"])

    def test_sector_and_zone_order(self):
        by_sector = [note("Strategy Intern", company=c)[1]["points"] for c in (
            HORLO, LUXE, ("Ferrari", "Auto"), ("Head", "Sport"), ("Mirakl", "Tech"))]
        self.assertEqual(by_sector, sorted(by_sector, reverse=True))
        self.assertEqual(len(set(by_sector)), 5)
        plain = by_sector[-1]
        for company in (("Porsche", "Auto"), ("McLaren Racing", "F1"), ("UEFA", "Sport"), STRAT, PWC):
            self.assertGreater(note("Strategy Intern", company=company)[1]["points"], plain)
        self.assertGreater(note("Strategy Intern", company=("Porsche", "Auto"))[0], note("Strategy Intern", company=("Ferrari", "Auto"))[0])
        self.assertIn("+ horlogerie", note("Strategy Intern — Hublot", company=LUXE)[1]["reasons"])
        by_zone = [note("Strategy Intern", place)[0] for place in ("Nice, FR", "Singapore", "Milan, IT", "Paris, FR")]
        self.assertEqual(by_zone, sorted(set(by_zone), reverse=True))
        self.assertEqual(note("Strategy Intern", "London, UK")[0], by_zone[1])

    def test_dates(self):
        september, july, unknown, late = (note(f"Strategy Intern {d}")[1]["points"] for d in
                                          ("September 2027", "July 2027", "", "November 2027"))
        self.assertTrue(september > july > unknown > late)

    def test_reasons_are_short_and_from_the_rules(self):
        _, rating = note("Consulting Off Cycle Internship (July 2027)", "Singapore", PWC)
        self.assertEqual(rating["reasons"], ["+ Singapour", "+ juillet 2027", "+ cabinet de stratégie / Big 4", "+ conseil"])
        self.assertIn("– technique", note("Cyber Consulting Internship", "Singapore", PWC)[1]["reasons"])

    def test_prompt_uses_the_rules(self):
        criteria = rules.ai_criteria()
        for word in ("PACA", "Singapour", "Londres", "horlogerie", "Porsche", "football", "césure", "boutique", "Finance pure"):
            self.assertIn(word, criteria)

    def test_description_text_is_never_stored(self):
        analysis = analysis_of("Strategy Intern", "Fluent German required. Année de césure. SECRET-TEXT business development")
        self.assertEqual(set(analysis["flags"]), {"cesure", "mission", "langue:allemand"})
        self.assertNotIn("SECRET", json.dumps(analysis))

class Errors(priv.FakeGemini):
    """Erreurs simulées avec la forme réelle des réponses de l'API."""

    def setUp(self):
        super().setUp()
        self.APIError = ai_error = __import__("google.genai").genai.errors.APIError
        self.pauses = []
        self.enterContext(mock.patch.object(ai.time, "sleep", self.pauses.append))
        self.api_error = lambda code, status, message, details=(): self._make(ai_error, code, status, message, details)

    @staticmethod
    def _make(cls, code, status, message, details):
        e = cls(f"{code} {status}. {message}")
        e.code, e.status, e.message = code, status, message
        e.details = {"error": {"code": code, "status": status, "message": message, "details": list(details)}}
        return e

    def quota(self, quota_id, value="20", retry="30s"):
        return self.api_error(429, "RESOURCE_EXHAUSTED", "You exceeded your current quota", [
            {"violations": [{"quotaId": quota_id, "quotaValue": value}]}, {"retryDelay": retry}])

    def replies(self, *answers):
        answers = list(answers)

        def reply():
            a = answers.pop(0) if len(answers) > 1 else answers[0]
            if isinstance(a, Exception):
                raise a
            return types.SimpleNamespace(text=json.dumps(a))
        self.reply = reply

    def logged(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            try:
                result = self.evaluate()
            except ai.GeminiUnavailable as e:
                result = e
        return result, out.getvalue()

    def test_daily_quota_stops_at_once_with_its_cause(self):
        self.replies(self.quota("GenerateRequestsPerDayPerProjectPerModel-FreeTier"))
        result, _ = self.logged()
        self.assertIsInstance(result, ai.GeminiUnavailable)
        for part in ("429", "RESOURCE_EXHAUSTED", "PerDay", "limite 20", ai.GEMINI_MODEL):
            self.assertIn(part, str(result))
        self.assertEqual((len(self.prompts), self.pauses), (1, []))

    def test_minute_limit_waits_the_requested_delay(self):
        self.replies(self.quota("GenerateRequestsPerMinutePerProjectPerModel-FreeTier", "5", "41s"), priv.ANSWER)
        result, log = self.logged()
        self.assertEqual((result["score"], self.pauses), (9, [41]))
        self.assertIn("PerMinute", log)

    def test_persistent_minute_limit_stops_the_queue(self):
        self.replies(self.quota("GenerateRequestsPerMinutePerProjectPerModel-FreeTier"))
        self.assertIsInstance(self.logged()[0], ai.GeminiUnavailable)
        self.assertEqual(len(self.prompts), ai.MAX_ATTEMPTS)

    def test_overload_is_transient_and_bad_key_is_blocking(self):
        self.replies(self.api_error(503, "UNAVAILABLE", "overloaded"))
        result, log = self.logged()
        self.assertIsNone(result)
        self.assertIn("HTTP 503 UNAVAILABLE", log)
        self.replies(self.api_error(404, "NOT_FOUND", "model not found"))
        self.assertIsInstance(self.logged()[0], ai.GeminiUnavailable)
        self.replies(self.api_error(400, "INVALID_ARGUMENT", "API_KEY_INVALID"))
        self.assertIsInstance(self.logged()[0], ai.GeminiUnavailable)

    def test_no_key_nor_profile_in_logs(self):
        env = {"GEMINI_API_KEY": "cle-tres-secrete", "CANDIDATE_PROFILE": priv.FAKE_PROFILE}
        with mock.patch.dict("os.environ", env):
            for message in ("bad key cle-tres-secrete", f"echo: {priv.FAKE_PROFILE}", "input_value='École Ficti...'",
                            "url?key=abc123&x", "AIzaSyA1234567890abcdef"):
                self.replies(self.api_error(400, "INVALID_ARGUMENT", message))
                result, log = self.logged()
                text = f"{result}{log}"
                self.assertIn("HTTP 400 INVALID_ARGUMENT", text)
                for secret in ("cle-tres-secrete", "Camille", "Ficti", "abc123", "AIzaSyA"):
                    self.assertNotIn(secret, text)

    def test_decimal_and_invalid_scores(self):
        for raw, expected in ((8.46, 8.5), ("7,5", 7.5), (14, 10)):
            self.replies({**priv.ANSWER, "score": raw})
            self.assertEqual(self.logged()[0]["score"], expected)
        self.replies({"justification": "x"})
        self.assertIsNone(self.logged()[0])                  # une réponse sans note ne devient pas un 0/10

class Queue(unittest.TestCase):
    """File Gemini de bout en bout : évaluateur et API des sites remplacés, fichiers dans un dossier temporaire."""
    run_with = tp.Pipeline.run_with

    def setUp(self):
        tp.Pipeline.setUp(self)
        self.enterContext(mock.patch.dict("os.environ", {"GEMINI_API_KEY": "test"}))
        self.pauses, self.calls, self.fetched = [], [], []
        self.enterContext(mock.patch.object(jw.time, "sleep", self.pauses.append))
        self.answer = lambda title: {"score": 7.5, "justification": "PRIVEE", "lettre_motivation": "", "conseils_cv": ""}

        def evaluate(title, company, location, description):
            self.calls.append((title, description))
            return self.answer(title)
        self.enterContext(mock.patch.object(jw, "evaluate_job_with_gemini", evaluate))

    def test_capped_offers_never_reach_gemini(self):
        jobs, _, seen = self.run_with({
            "https://a/1": tp.job("Stage Stratégie", "Paris, FR"), "https://a/2": tp.job("Stage de fin d'études Stratégie", "Nice, FR"),
            "https://a/3": tp.job("Cyber Consultant Intern", "Singapore"), "https://a/4": tp.job("Stage Stratégie", "Nice, FR")}, {})
        self.assertEqual([t for t, _ in self.calls], ["Stage Stratégie"])
        by_url = {j["url"]: j for j in jobs}
        self.assertEqual({u: j["score_source"] for u, j in by_url.items()},
                         {"https://a/1": "rules", "https://a/2": "rules", "https://a/3": "rules", "https://a/4": "ai"})
        self.assertEqual(by_url["https://a/4"]["score"], 7.5)
        self.assertTrue(all(by_url[f"https://a/{n}"]["score"] <= 4 for n in (1, 2, 3)))

    def test_public_fields(self):
        jobs, _, _ = self.run_with({"https://a/4": tp.job("Stage Stratégie - Septembre 2027", "Nice, FR")}, {})
        self.assertEqual(jobs[0]["score_reasons"][:2], ["+ PACA", "+ septembre 2027"])
        labels = {r["label"] for r in (*rules.MISSIONS, *rules.SECTEURS, *rules.ZONES.values())}
        self.assertTrue(all(r[2:] in labels | {"septembre 2027"} for r in jobs[0]["score_reasons"]))
        for p in self.dir.glob("*.json"):
            self.assertNotIn("PRIVEE", p.read_text(encoding="utf-8"))

    def test_spacing_priority_quota_stop_and_resume(self):
        site = {"https://a/1": tp.job("Marketing Strategy Intern", "Milan, IT"), "https://a/2": tp.job("Stage Stratégie Septembre 2027", "Nice, FR"),
                "https://a/3": tp.job("Strategy Intern", "Singapore")}
        ok = self.answer

        def limited(title):
            if len(self.calls) == 2:
                raise ai.GeminiUnavailable("ClientError HTTP 429 RESOURCE_EXHAUSTED · quota PerDay")
            return ok(title)
        self.answer = limited
        out = io.StringIO()
        with mock.patch.object(contextlib, "redirect_stdout", lambda _: contextlib.nullcontext()), mock.patch("sys.stdout", out):
            jobs, _, seen = self.run_with(site, {})
        self.assertEqual([t for t, _ in self.calls], ["Stage Stratégie Septembre 2027", "Strategy Intern"])
        self.assertTrue(any(jw.AI_INTERVAL_S - 1 < p <= jw.AI_INTERVAL_S for p in self.pauses))
        for part in ("1 offres notées, 2 en attente", "RESOURCE_EXHAUSTED", "Reprise au prochain passage"):
            self.assertIn(part, out.getvalue())
        self.assertEqual(len(jobs), 3)
        self.answer = ok
        self.calls.clear()
        self.run_with(site, {})
        self.assertEqual([t for t, _ in self.calls], ["Strategy Intern", "Marketing Strategy Intern"])

    def test_refused_offer_goes_to_the_back(self):
        site = {"https://a/1": tp.job("Stage Stratégie", "Nice, FR"), "https://a/2": tp.job("Strategy Intern", "Milan, IT")}
        self.answer = lambda title: None
        for _ in range(2):
            self.run_with(site, {})
        self.calls.clear()
        with mock.patch.object(jw, "MAX_AI_PER_RUN", 1):
            self.run_with({**site, "https://a/3": tp.job("Marketing Strategy Intern", "Rome, IT")}, {})
        self.assertEqual([t for t, _ in self.calls], ["Marketing Strategy Intern"])

    def test_old_offers_are_capped_at_next_run(self):
        now = jw.utc_now().isoformat()
        old = {"company": "Beta", "location": "Paris, FR", "first_seen": now, "posted": now}
        jw.SEEN_FILE.write_text(json.dumps({
            "https://b/1": {**old, "title": "Stage Stratégie", "score": 10, "ai_score": 9},
            "https://b/2": {**old, "title": "Stage Conseil", "score": 9.5}}), encoding="utf-8")
        se.JOBS_FILE.write_text(json.dumps({"jobs": [{"id": "x", "url": "https://b/1", "title": "Stage Stratégie", "company": "Beta",
                                                      "location": "Paris, FR", "score": 10, "checked_at": now}]}), encoding="utf-8")
        jobs, _, seen = self.run_with({}, "TimeoutError: Timeout")       # le site est en panne : offre conservée, mais renotée
        self.assertEqual([(j["score"], j["score_source"]) for j in jobs], [(4, "rules")])
        self.assertEqual({e["score"] for e in seen.values()}, {4})

    # ----------------------------------------------------------------- descriptions à la demande

    SR = {"name": "Alpha", "sector": "Conseil", "ats": "smartrecruiters", "company": "alpha"}
    WD = {**res.portal("Beta"), "sector": "Conseil"}
    SR_URL = "https://jobs.smartrecruiters.com/alpha/1"
    WD_URL = "https://beta.wd3.myworkdayjobs.com/en-US/x/job/1"

    def scrape(self, fetch, sr_title="Strategy Intern (July 2027)"):
        listing = {"Alpha": {self.SR_URL: {"title": sr_title}}, "Beta": {self.WD_URL: {"title": "Consulting Intern (July 2027)"}}}
        for offers_ in listing.values():
            for j in offers_.values():
                j.update(contract="", location="Singapore", posted="")

        def enrich(http, company, url, job):
            self.fetched.append(url)
            return fetch(http, company)

        def run_all(targets, wants_detail):
            for t in targets:
                yield t, "ok", {u: dict(j) for u, j in listing[t["name"]].items()}, 1.0
        with (mock.patch.object(jw, "TARGETS", [self.SR, self.WD]), mock.patch.object(jw, "run_all", run_all),
              mock.patch.dict(ats.ENRICHERS, {"smartrecruiters": enrich, "workday": enrich}),
              contextlib.redirect_stdout(io.StringIO())):
            jw.run_scrape([self.SR, self.WD], dry_run=False)
        return {j["company"]: j for j in json.loads(se.JOBS_FILE.read_text())["jobs"]}, json.loads(jw.SEEN_FILE.read_text())

    def test_description_is_fetched_just_before_gemini(self):
        jobs, seen = self.scrape(lambda http, c: f"Description {c['name']}")
        self.assertEqual({d for _, d in self.calls}, {"Description Alpha", "Description Beta"})
        self.assertEqual({j["score_source"] for j in jobs.values()}, {"ai"})
        self.assertTrue(seen[self.WD_URL]["analysis"]["described"])
        self.assertNotIn("Description Beta", json.dumps(seen))
        self.scrape(lambda http, c: "x")
        self.assertEqual(len(self.fetched), 2)               # déjà notées : aucune relecture

    def test_description_can_eliminate_before_gemini(self):
        jobs, _ = self.scrape(lambda http, c: "Fluent German required." if c["name"] == "Alpha" else "Prise de poste : janvier 2027")
        self.assertEqual([t for t, _ in self.calls], ["Consulting Intern (July 2027)"])      # la date du titre fait foi
        self.assertEqual((jobs["Alpha"]["score"], jobs["Alpha"]["score_reasons"][0]), (4, "– langue exigée : allemand"))

    def test_workday_429_keeps_the_offer_and_its_rules_score(self):
        def fetch(http, company):
            if company["ats"] == "workday":
                http.workday_blocked = True
                raise ats.RateLimitError("HTTP 429 sur x")
            return "ok"
        jobs, seen = self.scrape(fetch)
        self.assertEqual((jobs["Alpha"]["score_source"], jobs["Beta"]["score_source"]), ("ai", "rules"))
        self.assertGreater(jobs["Beta"]["score"], 8)
        self.assertNotIn("ai_score", seen[self.WD_URL])
        jobs, _ = self.scrape(lambda http, c: "ok")          # passage suivant : l'offre est relue puis notée
        self.assertEqual(jobs["Beta"]["score_source"], "ai")

class RealConnectors(res.FakeWeb):
    def test_fetch_description(self):
        self.answer = lambda url: ({"jobPostingInfo": {"jobDescription": "<p>Texte Workday</p>", "location": "Geneva"}} if "wday" in url
                                   else {"jobAd": {"sections": {"jobDescription": {"text": "<b>Texte SR</b>"}}}})
        job = {"title": "x", "location": ""}
        self.assertEqual(ats.fetch_description(ats.Http(), Queue.WD, Queue.WD_URL, job), "Texte Workday")
        self.assertEqual(job["location"], "Geneva")
        self.assertIn("Texte SR", ats.fetch_description(ats.Http(), Queue.SR, Queue.SR_URL, job))

    def test_workday_429_is_reported_as_a_block(self):
        def answer(url):
            raise self.http_error(429)
        self.answer, http = answer, ats.Http()
        with self.assertRaises(ats.RateLimitError):
            ats.fetch_description(http, Queue.WD, Queue.WD_URL, {})
        self.assertTrue(http.workday_blocked)

class RulesFile(unittest.TestCase):
    def test_no_contact_nor_profile_in_public_rules(self):
        text = Path(rules.__file__).read_text(encoding="utf-8")
        self.assertNotRegex(text, r"[\w.]+@[\w.]+|(?:\+33|\b0)[67](?:[ .]?\d{2}){4}|linkedin|CANDIDATE_PROFILE")

if __name__ == "__main__":
    unittest.main()
