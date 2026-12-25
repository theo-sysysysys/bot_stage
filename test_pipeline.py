"""Tests du pipeline avec de faux scrapers, dans un dossier temporaire : python3 -m unittest test_pipeline"""
import contextlib
import io
import json
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest import mock

import job_watcher as jw
import site_export as se

A, B = ({"name": "Alpha", "sector": "Conseil", "ats": "lever", "company": "a"},
        {"name": "Beta", "sector": "Tech", "ats": "lever", "company": "b"})

def job(title, location="Paris, FR", **kw):
    return {"title": title, "contract": "", "location": location, "posted": jw.utc_now().isoformat(), "description": "", **kw}

class Pipeline(unittest.TestCase):
    def setUp(self):
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for target, name, value in ((jw, "SEEN_FILE", self.dir / "seen.json"), (jw, "STATS_FILE", self.dir / "stats.json"),
                                    (jw, "TARGETS", [A, B]), (se, "DOCS_DIR", self.dir), (se, "JOBS_FILE", self.dir / "jobs.json"),
                                    (se, "HEALTH_FILE", self.dir / "health.json")):
            self.enterContext(mock.patch.object(target, name, value))
        self.sent = []
        self.enterContext(mock.patch.object(jw, "slack_send", lambda p, *a, **k: self.sent.append(p)))
        self.enterContext(mock.patch.dict("os.environ", {"SLACK_WEBHOOK_URL": "https://hooks.invalid/x"}))
        self.enterContext(mock.patch.dict("os.environ"))
        jw.os.environ.pop("GEMINI_API_KEY", None)

    def run_with(self, a, b):
        def fake(targets, wants_detail):
            for t, r in ((A, a), (B, b)):
                yield (t, "error", r, 1.0) if isinstance(r, str) else (t, "ok", r, 1.0)
        with mock.patch.object(jw, "run_all", fake), contextlib.redirect_stdout(io.StringIO()):
            jw.run_scrape([A, B], dry_run=False)
        read = lambda n: json.loads((self.dir / n).read_text())
        return read("jobs.json")["jobs"], read("health.json"), read("seen.json")

    def test_export_filter_and_bonus(self):
        jobs, health, seen = self.run_with(
            {"https://a/1": job("Stage Stratégie - Septembre 2027", "Marseille, FR"), "https://a/2": job("Stage Stratégie"),
             "https://a/3": job("Stage Stratégie - Janvier 2027"), "https://a/4": job("Stage Stratégie")}, "RuntimeError: HTTP 403 sur x")
        self.assertEqual({j["url"] for j in jobs} & {"https://a/3"}, set())
        self.assertEqual(len(jobs), 2)                       # a/2 et a/4 : même offre publiée deux fois
        top, other = jobs
        self.assertEqual((top["zone"], top["start_date"], top["rentree_2027"]), ("PACA", "Septembre 2027", True))
        self.assertEqual(other["score"], 4)                  # Paris : plafonné, quelle que soit la mission
        self.assertGreaterEqual(top["score"], 9)
        self.assertIsNone(other["start_date"])
        self.assertEqual(seen["https://a/3"]["skipped"], "date")
        self.assertEqual(health["summary"]["by_error"], {"403": 1})
        for private in ("justification", "description"):
            self.assertNotIn(private, top)

    def test_site_down_keeps_offers_then_drops_them(self):
        self.run_with({"https://a/1": job("Stage Data")}, {"https://b/1": job("Stage Finance")})
        jobs, health, _ = self.run_with({"https://a/1": job("Stage Data")}, "TimeoutError: Timeout")
        self.assertEqual(len(jobs), 2)
        self.assertEqual(next(s for s in health["scrapers"] if s["company"] == "Beta")["error"], "timeout")
        later = jw.utc_now() + timedelta(days=31)
        with mock.patch.object(jw, "utc_now", lambda: later):
            jobs, _, _ = self.run_with({"https://a/1": job("Stage Data")}, "TimeoutError: Timeout")
        self.assertEqual([j["company"] for j in jobs], ["Alpha"])

    def test_withdrawn_offer_disappears(self):
        self.run_with({"https://a/1": job("Stage Data"), "https://a/2": job("Stage Finance")}, {"https://b/1": job("Stage X")})
        jobs, _, _ = self.run_with({"https://a/1": job("Stage Data")}, {"https://b/1": job("Stage X")})
        self.assertNotIn("https://a/2", {j["url"] for j in jobs})

    def test_memory_expires_after_150_days(self):
        now = jw.utc_now()
        day = lambda n: (now - timedelta(days=n)).date().isoformat()
        seen = jw.expire({"old": {"first_seen": day(151)}, "recent": {"first_seen": day(140)},
                          "still_online": {"first_seen": day(300), "last_seen": day(1)}, "undated": {"first_seen": None}}, now)
        self.assertEqual(set(seen), {"recent", "still_online", "undated"})

    def test_slack_only_pepites(self):
        self.run_with({"https://a/0": job("Stage RH")}, {"https://b/0": job("Stage RH")})
        self.assertEqual(self.sent, [])                      # premier relevé : jamais d'alerte
        base = {"https://a/0": job("Stage RH")}
        self.run_with({**base, "https://a/1": job("Stage Stratégie Finance", "London, UK")}, {"https://b/0": job("Stage RH")})
        self.assertEqual(self.sent, [])                      # bien notée, mais ni PACA ni rentrée 2027
        self.run_with({**base, "https://a/2": job("Stage Stratégie Finance", "Nice, FR"),
                       "https://a/3": job("Stage RH Septembre 2027")}, {"https://b/0": job("Stage RH")})
        self.assertEqual(len(self.sent), 1)
        self.assertIn("1 pépite", self.sent[0]["text"])

if __name__ == "__main__":
    unittest.main()
