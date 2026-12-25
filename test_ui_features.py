"""Tests du site côté Python, sans réseau : python3 -m unittest test_ui_features"""
import json
import re
import subprocess
import types
import unittest
from pathlib import Path
from unittest import mock

import ai_evaluator as ai
import fetch_logos
import job_watcher as jw
import site_export as se
import test_pipeline as tp
import test_privacy as tpr
from offers import countries_of

ROOT = Path(__file__).parent
SUMMARY = "Analyse du marché horloger et suivi des indicateurs de vente."
PROFILE = "Camille Exemple, École Fictive, a organisé un tournoi de voile caritatif à Quimper en 2019"
DESCRIPTION = "Vous analysez le marché horloger et suivez les indicateurs de vente. " * 5
COMPANIES = json.loads((ROOT / "companies.json").read_text(encoding="utf-8"))

class Export(unittest.TestCase):
    """Champs publics lus par docs/app.js."""
    setUp, run_with = tp.Pipeline.setUp, tp.Pipeline.run_with

    def test_new_fields_for_every_offer(self):
        alpha = {**tp.A, "domain": "alpha.example"}
        with mock.patch.object(tp, "A", alpha), mock.patch.object(jw, "TARGETS", [alpha, tp.B]):
            jobs, _, _ = self.run_with({"https://a/1": tp.job("Stage Stratégie", "Milan, Italy"),
                                        "https://a/2": tp.job("Stage de fin d'études - Stratégie", "Lyon, FR")},
                                       {"https://b/1": tp.job("Stage Data", "Nice, FR")})
        by = {j["url"]: j for j in jobs}
        for j in jobs:
            self.assertLessEqual({"role_summary", "company_domain", "end_of_studies_only", "score_reasons", "score_source", "countries"}, set(j))
            self.assertIs(type(j["end_of_studies_only"]), bool)
            self.assertTrue(j["score_reasons"])
            self.assertEqual(j["score_source"], "rules")
            self.assertIsNone(j["role_summary"])
        self.assertEqual([by[u]["end_of_studies_only"] for u in ("https://a/1", "https://a/2", "https://b/1")], [False, True, False])
        self.assertEqual((by["https://a/1"]["company_domain"], by["https://b/1"]["company_domain"]), ("alpha.example", None))
        self.assertEqual((by["https://a/1"]["countries"], by["https://b/1"]["countries"]), (["Italie"], ["France"]))
        self.assertEqual(json.loads(se.JOBS_FILE.read_text())["ai_model"], ai.GEMINI_MODEL)

    def test_offers_kept_from_an_old_file_get_the_new_fields(self):
        self.run_with({"https://a/1": tp.job("Stage Data")}, {"https://b/1": tp.job("Stage Finance", "Milan, Italy")})
        data = json.loads(se.JOBS_FILE.read_text())
        for j in data["jobs"]:
            for field in ("role_summary", "company_domain", "end_of_studies_only", "countries"):
                del j[field]
        se.JOBS_FILE.write_text(json.dumps(data))
        seen = json.loads(jw.SEEN_FILE.read_text())
        seen["https://b/1"]["role_summary"] = SUMMARY
        jw.SEEN_FILE.write_text(json.dumps(seen))
        beta = {**tp.B, "domain": "beta.example"}
        with mock.patch.object(tp, "B", beta), mock.patch.object(jw, "TARGETS", [tp.A, beta]):
            jobs, _, _ = self.run_with({"https://a/1": tp.job("Stage Data")}, "TimeoutError: Timeout")
        kept = next(j for j in jobs if j["company"] == "Beta")
        self.assertEqual((kept["company_domain"], kept["end_of_studies_only"], kept["countries"], kept["role_summary"]),
                         ("beta.example", False, ["Italie"], SUMMARY))

class RoleSummary(tpr.FakeGemini):
    run_with = tp.Pipeline.run_with

    def setUp(self):
        tp.Pipeline.setUp(self)
        super().setUp()
        self.enterContext(mock.patch.object(jw, "create_google_doc", lambda *a: None))

    def answer(self, summary):
        self.reply = lambda: types.SimpleNamespace(text=json.dumps({**tpr.ANSWER, "resume_poste": summary}))

    def test_prompt_asks_for_a_neutral_summary(self):
        self.answer(SUMMARY)
        self.assertEqual(self.evaluate()["resume_poste"], SUMMARY)
        self.assertIn('"resume_poste"', self.prompts[0])
        self.assertRegex(self.prompts[0], r"160 caractères.*neutre et factuel.*ni du candidat, ni de son profil, ni de son adéquation")

    def test_missing_summary_never_breaks_the_score(self):
        self.reply = lambda: types.SimpleNamespace(text=json.dumps(tpr.ANSWER))
        self.assertEqual((self.evaluate()["score"], self.evaluate()["resume_poste"]), (9, ""))
        for value in (None, 12, ["a"], {"x": 1}, ""):
            with self.subTest(value):
                self.answer(value)
                self.assertEqual((self.evaluate()["score"], self.evaluate()["resume_poste"]), (9, ""))

    def test_saved_and_exported_while_private_fields_never_are(self):
        self.answer(SUMMARY)
        with mock.patch.dict("os.environ", {"CANDIDATE_PROFILE": PROFILE}):
            self.run_with({"https://a/0": tp.job("Stage RH")}, {"https://b/0": tp.job("Stage RH")})
            offers = {"https://a/0": tp.job("Stage RH"), "https://a/1": tp.job("Stage Stratégie Finance", "Nice, FR", description=DESCRIPTION)}
            for _ in range(2):               # le second passage relit la mémoire, sans nouvel appel
                jobs, _, seen = self.run_with(offers, {"https://b/0": tp.job("Stage RH")})
                rated = next(j for j in jobs if j["url"] == "https://a/1")
                self.assertEqual((seen["https://a/1"]["role_summary"], rated["role_summary"], rated["score_source"]), (SUMMARY, SUMMARY, "ai"))
        for path in self.dir.rglob("*.json"):
            text = path.read_text(encoding="utf-8")
            for private in (*se.PRIVATE_FIELDS, tpr.REASON, "LETTRE-PRIVEE", "CONSEILS-PRIVES", "Camille", "Quimper"):
                self.assertNotIn(private, text, path.name)

    def test_guard_refuses_anything_about_the_candidate(self):
        for text in ("Le candidat analyse le marché.", "Mission idéale pour ce profil.", "Offre en adéquation avec la recherche.",
                     "Tu analyseras le marché.", "Votre mission : analyser le marché.", "Note 9/10 pour cette offre.",
                     "Lettre de motivation à rédiger.", "Contact : rh@exemple.org", "Voir https://exemple.org", "Appeler le 06 12 34 56 78."):
            with self.subTest(text):
                self.assertEqual(se.public_summary(text), "")
        for text in (SUMMARY, "Amélioration du parcours client en boutique.", "Suivi du budget 2027 et des notes de frais."):
            with self.subTest(text):
                self.assertEqual(se.public_summary(text), text)

    def test_guard_refuses_extracts_of_the_profile(self):
        with mock.patch.dict("os.environ", {"CANDIDATE_PROFILE": PROFILE}):
            for text in ("Analyse de marché pour Camille.", "Suivi des ventes à Quimper.", "Événement prévu comme en 2019.",
                         "Organisation d'un tournoi de voile caritatif."):
                with self.subTest(text):
                    self.assertEqual(ai.role_summary(text, "Analyse du marché"), "")
            self.assertEqual(ai.role_summary(SUMMARY, DESCRIPTION), SUMMARY)
            # Le même mot est public quand l'annonce le contient
            self.assertEqual(ai.role_summary("Suivi des ventes à Quimper.", "Poste basé à Quimper"), "Suivi des ventes à Quimper.")

    def test_length_and_markup(self):
        self.assertEqual(se.public_summary(" **Suivi**  des\n ventes <b>du</b> luxe. "), "Suivi des ventes du luxe.")
        long = se.public_summary("Analyse des ventes de la maison et suivi du plan. " * 9)
        self.assertLessEqual(len(long), se.SUMMARY_MAX_CHARS)
        self.assertTrue(long.endswith("."))
        self.assertLessEqual(len(se.public_summary("analyse " * 60)), se.SUMMARY_MAX_CHARS + 1)

class CompaniesAndLogos(unittest.TestCase):
    def test_every_company_has_a_domain(self):
        for c in COMPANIES:
            with self.subTest(c["name"]):
                self.assertRegex(c.get("domain", ""), r"^[a-z0-9-]+(\.[a-z0-9-]+)*\.[a-z]{2,}$")
        self.assertEqual(len({c["domain"] for c in COMPANIES}), len(COMPANIES))

    def test_logos_are_images_and_missing_ones_are_expected(self):
        logos = {p.name.removesuffix(".png"): p for p in (ROOT / "docs" / "logos").iterdir() if not p.name.startswith(".")}
        domains = {c["domain"] for c in COMPANIES}
        self.assertEqual(domains - set(logos), fetch_logos.SKIP)     # initiales voulues
        self.assertEqual(set(logos) - domains, set())
        for name, path in logos.items():
            with self.subTest(name):
                self.assertGreaterEqual(fetch_logos.width(path.read_bytes()), 16)
                self.assertLess(path.stat().st_size, 60_000)

class Countries(unittest.TestCase):
    def test_places(self):
        for place, expected in {
                "Nice, FR": ["France"], "Paris": ["France"], "Geneve, Geneva, CH": ["Suisse"], "Pittsburgh, PA, US": ["États-Unis"],
                "Waalwijk, NL, NW": ["Pays-Bas"], "Singapore": ["Singapour"], "Hong Kong, Singapore": ["Singapour", "Hong Kong"],
                "London, Paris, New York": ["France", "Royaume-Uni", "États-Unis"], "": [], "Europe": []}.items():
            with self.subTest(place):
                self.assertEqual(countries_of(place), expected)

class NothingPrivateInTheRepository(unittest.TestCase):
    def files(self):
        """Fichiers suivis par Git ou prêts à l'être."""
        try:
            names = subprocess.run(["git", "ls-files", "-co", "--exclude-standard"], cwd=ROOT, capture_output=True, text=True, check=True).stdout
        except (OSError, subprocess.CalledProcessError):
            self.skipTest("hors d'un dépôt Git")
        return [ROOT / n for n in names.splitlines() if (ROOT / n).is_file()]

    def test_no_key_or_token(self):
        secret = re.compile(r"AIza[\w-]{30,}|\bAQ\.[\w-]{30,}|github_pat_\w{20,}|\bgh[pousr]_\w{30,}|hooks\.slack\.com/services/T\w+/B\w+/\w+"
                            r"|GOCSPX-[\w-]{20,}|-----BEGIN [A-Z ]*PRIVATE KEY")
        for path in self.files():
            self.assertFalse(re.match(r"client_secret|google_token|\.env", path.name), path.name)
            self.assertIsNone(secret.search(path.read_text(encoding="utf-8", errors="ignore")), path.name)

    def test_published_data_has_no_private_field(self):
        for name in ("docs/jobs.json", "docs/health.json", "seen_jobs.json", "run_stats.json"):
            text = (ROOT / name).read_text(encoding="utf-8")
            for field in se.PRIVATE_FIELDS:
                self.assertNotIn(f'"{field}"', text, name)

    def test_site_keeps_keys_local(self):
        page, app, logic = ((ROOT / "docs" / n).read_text(encoding="utf-8") for n in ("index.html", "app.js", "logic.js"))
        policy = re.search(r'Content-Security-Policy" content="([^"]+)"', page).group(1)
        self.assertIn("script-src 'self';", policy)
        self.assertIn("connect-src 'self' https://api.github.com https://generativelanguage.googleapis.com;", policy)
        self.assertEqual(re.findall(r'<script[^>]*src="(?:https?:)?//', page), [])
        self.assertEqual(re.findall(r"[?&]key=|access_token=", app + logic), [])
        self.assertIn(f"DEFAULT_MODEL = '{ai.GEMINI_MODEL}'", logic)
        cron = re.search(r'cron: "([^"]+)"', (ROOT / ".github/workflows/scraper.yml").read_text(encoding="utf-8")).group(1)
        self.assertIn(f"CRON = '{cron}'", logic)

if __name__ == "__main__":
    unittest.main()
