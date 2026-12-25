"""Tests de confidentialité, sans réseau : python3 -m unittest test_privacy"""
import contextlib
import io
import json
import re
import sys
import types
import unittest
from unittest import mock

import ai_evaluator as ai
import job_watcher as jw
import site_export as se
import test_pipeline as tp

FAKE_PROFILE = "Profil de test : Camille Exemple, École Fictive {promo 2030}"
REASON = "JUSTIFICATION-PRIVEE"
ANSWER = {"score": 9, "justification": REASON, "lettre_motivation": "LETTRE-PRIVEE", "conseils_cv": "CONSEILS-PRIVES"}

def fake_genai():
    """Faux paquet google.genai : la bibliothèque n'est ni requise ni appelée."""
    google, genai = types.ModuleType("google"), types.ModuleType("google.genai")
    google.genai = genai
    genai.types = types.SimpleNamespace(GenerateContentConfig=lambda **kw: kw)
    genai.errors = types.SimpleNamespace(APIError=type("APIError", (Exception,), {}))
    return {"google": google, "google.genai": genai}

class FakeGemini(unittest.TestCase):
    def setUp(self):
        self.prompts = []
        self.reply = lambda: types.SimpleNamespace(text=json.dumps(ANSWER))

        def generate_content(model, contents, config):
            self.prompts.append(contents)
            return self.reply()
        client = types.SimpleNamespace(models=types.SimpleNamespace(generate_content=generate_content))
        self.enterContext(mock.patch.dict(sys.modules, fake_genai()))
        self.enterContext(mock.patch.object(ai, "_get_client", lambda key: client))
        self.enterContext(mock.patch.dict("os.environ", {"GEMINI_API_KEY": "test"}))
        ai.os.environ.pop("CANDIDATE_PROFILE", None)

    def evaluate(self):
        return ai.evaluate_job_with_gemini("Stage Stratégie", "Alpha", "Nice, FR", "Description")

class Profile(FakeGemini):
    def test_profile_comes_from_environment(self):
        with mock.patch.dict("os.environ", {"CANDIDATE_PROFILE": f"\n {FAKE_PROFILE} \n"}):
            self.assertEqual(ai.candidate_profile(), FAKE_PROFILE)
            self.assertEqual(self.evaluate()["score"], 9)
        self.assertIn(FAKE_PROFILE, self.prompts[0])
        self.assertNotIn(ai.GENERIC_PROFILE, self.prompts[0])

    def test_neutral_fallback(self):
        for value in (None, "", "  \n "):
            with self.subTest(value), mock.patch.dict("os.environ", {} if value is None else {"CANDIDATE_PROFILE": value}):
                self.assertEqual(ai.candidate_profile(), ai.GENERIC_PROFILE)
                self.assertEqual(self.evaluate()["score"], 9)
                self.assertIn(ai.GENERIC_PROFILE, self.prompts[-1])
        # Ni nom propre (majuscule en cours de phrase), ni sigle, ni chiffre, ni adresse
        self.assertIsNone(re.search(r"(?<![.:] )(?<!^)\b[A-ZÀ-Ý]|\d|@", ai.GENERIC_PROFILE))

    def test_errors_do_not_leak_profile_in_logs(self):
        def fail():
            raise ValueError(f"requête refusée : {FAKE_PROFILE}")
        self.reply = fail
        out = io.StringIO()
        with mock.patch.dict("os.environ", {"CANDIDATE_PROFILE": FAKE_PROFILE}), contextlib.redirect_stdout(out):
            self.assertIsNone(self.evaluate())
        self.assertIn("ValueError", out.getvalue())
        self.assertNotIn(FAKE_PROFILE, out.getvalue())

class Persistence(FakeGemini):
    run_with = tp.Pipeline.run_with

    def setUp(self):
        tp.Pipeline.setUp(self)
        super().setUp()
        self.enterContext(mock.patch.object(jw, "create_google_doc", lambda *a: None))

    def assert_nothing_private_on_disk(self):
        files = [p for p in self.dir.rglob("*") if p.is_file()]
        self.assertTrue({"seen.json", "jobs.json", "health.json"} <= {p.name for p in files})
        for p in files:
            text = p.read_text(encoding="utf-8")
            for private in (*se.PRIVATE_FIELDS, "PRIVEE", "PRIVES", FAKE_PROFILE):
                self.assertNotIn(private, text, p.name)

    def test_ai_text_reaches_slack_but_never_the_disk(self):
        base, beta = {"https://a/0": tp.job("Stage RH")}, {"https://b/0": tp.job("Stage RH")}
        for profile in (FAKE_PROFILE, ""):
            with self.subTest(profile), mock.patch.dict("os.environ", {"CANDIDATE_PROFILE": profile}):
                jw.SEEN_FILE.unlink(missing_ok=True)
                self.sent.clear()
                self.run_with(base, beta)
                jobs, _, seen = self.run_with({**base, "https://a/1": tp.job("Stage Stratégie Finance", "Nice, FR")}, beta)
                slack = json.dumps(self.sent, ensure_ascii=False)
                self.assertIn(REASON, slack)
                self.assertIn("LETTRE-PRIVEE", slack)
                self.assertEqual(seen["https://a/1"]["ai_score"], 9)
                self.assertEqual(len(jobs), 3)
                self.assert_nothing_private_on_disk()

    def test_old_justifications_are_erased(self):
        entry = {"company": "Alpha", "title": "Stage Data", "first_seen": jw.utc_now().isoformat(), "location": "Paris, FR"}
        jw.SEEN_FILE.write_text(json.dumps({
            "https://a/1": {**entry, "score": 7, "ai_score": 7, "justification": REASON},
            "https://a/9": {**entry, "title": "Stage Audit", "score": 4, "justification": REASON}}), encoding="utf-8")
        se.JOBS_FILE.write_text(json.dumps({"jobs": [{
            "id": "x", "title": "Stage Finance", "company": "Beta", "score": 5, "rentree_2027": False, "zone": "France",
            "checked_at": jw.utc_now().isoformat(), "justification": REASON}]}), encoding="utf-8")
        jobs, _, seen = self.run_with({"https://a/1": tp.job("Stage Data")}, "TimeoutError: Timeout")
        self.assert_nothing_private_on_disk()
        self.assertEqual((seen["https://a/1"]["ai_score"], seen["https://a/9"]["score"]), (7, 4))
        self.assertEqual({j["company"] for j in jobs}, {"Alpha", "Beta"})

    def test_recap_and_weekly_work_without_justification(self):
        self.run_with({"https://a/0": tp.job("Stage RH")}, {"https://b/0": tp.job("Stage RH")})
        self.run_with({"https://a/1": tp.job("Stage Data", "Nice, FR")}, {"https://b/0": tp.job("Stage RH")})
        self.sent.clear()
        later = jw.utc_now() + jw.timedelta(minutes=1)
        with (mock.patch.object(jw, "utc_now", lambda: later), contextlib.redirect_stdout(io.StringIO()),
              mock.patch.object(jw, "recap_window", lambda now, length=None: (now - jw.timedelta(days=1), now))):
            jw.run_recap(False)
            jw.run_weekly(False)
        self.assertEqual(len(self.sent), 2)
        for payload in self.sent:
            self.assertIn("Stage Data", json.dumps(payload, ensure_ascii=False))

if __name__ == "__main__":
    unittest.main()
