"""Pannes Workday, sursis, alertes Slack et cron, sans réseau : python3 -m unittest test_resilience"""
import contextlib
import io
import json
import queue
import re
import unittest
import urllib.error
from datetime import datetime, timedelta, timezone
from email.message import Message
from pathlib import Path
from unittest import mock

import ats_connectors as ats
import job_watcher as jw
import site_export as se
import test_pipeline as tp

NOW = datetime(2026, 12, 25, 12, tzinfo=timezone.utc)

def portal(name, dc="wd3"):
    return {"name": name, "sector": "Luxe", "ats": "workday", "host": f"{name.lower()}.{dc}.myworkdayjobs.com", "site": "x",
            "keywords": ["stage"]}

class FakeWeb(unittest.TestCase):
    """Remplace le réseau et les pauses : `self.answer(url)` renvoie un corps JSON ou lève une erreur."""

    def setUp(self):
        self.calls, self.sleeps = [], []

        def urlopen(request, timeout):
            self.calls.append(request.full_url)
            response = mock.MagicMock()
            response.__enter__.return_value = response
            response.read.return_value = json.dumps(self.answer(request.full_url)).encode()
            response.headers = {}
            return response
        self.enterContext(mock.patch.object(ats.urllib.request, "urlopen", urlopen))
        self.enterContext(mock.patch.object(ats.time, "sleep", self.sleeps.append))   # même module time que job_watcher

    @staticmethod
    def http_error(code, retry_after=None):
        headers = Message()
        if retry_after is not None:
            headers["Retry-After"] = retry_after
        return urllib.error.HTTPError("https://x", code, "", headers, None)

class RetryAfter(FakeWeb):
    def fail_then_ok(self, *errors):
        errors = list(errors)

        def answer(url):
            if errors:
                raise errors.pop(0)
            return {"ok": True}
        self.answer = answer

    def test_parsing(self):
        self.assertEqual(ats.retry_after_s("30"), 30)
        self.assertEqual(ats.retry_after_s("Fri, 25 Dec 2026 12:01:30 GMT", NOW), 90)
        self.assertEqual(ats.retry_after_s("Fri, 25 Dec 2026 11:00:00 GMT", NOW), 0)
        for unreadable in (None, "", "bientôt"):
            self.assertIsNone(ats.retry_after_s(unreadable, NOW))

    def test_server_delay_is_respected(self):
        self.fail_then_ok(self.http_error(429, "70"), self.http_error(429))
        self.assertEqual(ats.Http().json("https://x", lane="workday:wd3"), {"ok": True})
        self.assertEqual(self.sleeps, [70, ats.WORKDAY_RETRY_DELAYS_S[1]])

    def test_excessive_delay_gives_up_at_once(self):
        self.fail_then_ok(self.http_error(429, str(ats.MAX_RETRY_AFTER_S + 1)))
        http = ats.Http()
        with self.assertRaises(ats.RateLimitError):
            http.json("https://x", lane="workday:wd3")
        self.assertEqual((len(self.calls), self.sleeps, http.workday_blocked), (1, [], True))

    def test_total_workday_wait_is_capped(self):
        http, failures = ats.Http(), 0
        for _ in range(20):
            self.fail_then_ok(self.http_error(429, "100"))     # chaque requête finit par passer, mais lentement
            try:
                http.json("https://x", lane="workday:wd3")
            except ats.RateLimitError:
                failures += 1
        self.assertGreater(failures, 0)
        self.assertLessEqual(sum(self.sleeps), ats.WORKDAY_MAX_WAIT_S)

    def test_other_ats_do_not_block_workday(self):
        self.fail_then_ok(*[self.http_error(429)] * 9)
        http = ats.Http()
        with self.assertRaises(ats.RateLimitError):
            http.json("https://x")
        self.assertFalse(http.workday_blocked)

class Rotation(FakeWeb):
    def test_oldest_first_and_batch_size(self):
        targets = [portal(n) for n in ("Recent", "Never", "Old", "Middle")] + [tp.A]
        health = {"Recent": {"last_ok": "2026-12-25T10:00:00+00:00"}, "Old": {"last_ok": "2026-12-20T10:00:00+00:00"},
                  "Middle": {"last_ok": "2026-12-22T10:00:00+00:00"}}
        with mock.patch.object(jw, "WORKDAY_BATCH", 2):
            selected, waiting = jw.workday_rotation(targets, health)
        self.assertEqual([t["name"] for t in selected], ["Alpha", "Never", "Old"])
        self.assertEqual([t["name"] for t in waiting], ["Middle", "Recent"])

    def test_failing_portal_leaves_the_head_of_the_queue(self):
        health = {"Broken": {"last_ok": "2026-12-01T10:00:00+00:00", "tried_at": "2026-12-25T10:00:00+00:00"},
                  "Other": {"last_ok": "2026-12-24T10:00:00+00:00", "tried_at": "2026-12-24T10:00:00+00:00"}}
        with mock.patch.object(jw, "WORKDAY_BATCH", 1):
            selected, _ = jw.workday_rotation([portal("Broken"), portal("Other")], health)
        self.assertEqual([t["name"] for t in selected], ["Other"])

    def run_api(self, targets, wants_detail=lambda *a: False):
        results = queue.Queue()
        jw._run_api(targets, wants_detail, results)
        return {t["name"]: (status, payload) for t, status, payload, _ in results.queue}

    LISTING = {"total": 1, "jobPostings": [{"title": "Stage Finance", "externalPath": "/job/1", "locationsText": "Paris"}]}

    def test_queue_stops_at_first_persistent_429(self):
        def answer(url):
            if "two." in url:
                raise self.http_error(429)
            return self.LISTING
        self.answer = answer
        got = self.run_api([portal("One"), portal("Two"), portal("Three"), portal("Four", "wd1")])
        self.assertEqual({n: s for n, (s, _) in got.items()},
                         {"One": "ok", "Two": "error", "Three": "postponed", "Four": "postponed"})
        self.assertIn("HTTP 429", got["Two"][1])
        self.assertFalse([u for u in self.calls if "three." in u or "four." in u])
        self.assertIn(jw.WORKDAY_PAUSE_S, self.sleeps)

    def test_429_on_descriptions_keeps_the_list_but_stops_the_queue(self):
        def answer(url):
            if url.endswith("/job/1"):
                raise self.http_error(429)
            return self.LISTING
        self.answer = answer
        got = self.run_api([portal("One"), portal("Two")], lambda *a: True)
        self.assertEqual((got["One"][0], len(got["One"][1]), got["Two"][0]), ("ok", 1, "postponed"))

class Memory(tp.Pipeline):
    """Reprend le faux pipeline (dossier temporaire) de test_pipeline, sans rejouer ses tests."""

    def at(self, days):
        moment = jw.utc_now() + timedelta(days=days)
        return mock.patch.object(jw, "utc_now", lambda: moment)

    def test_outage_keeps_offers_with_their_age(self):
        first = {"https://a/1": tp.job("Stage Data")}, {"https://b/1": tp.job("Stage Finance")}
        jobs, _, _ = self.run_with(*first)
        self.assertEqual({j["unverified_days"] for j in jobs}, {0})
        for days in (1, 12, 29):
            with self.subTest(days), self.at(days):
                jobs, _, _ = self.run_with(first[0], "RateLimitError: HTTP 429 sur x")
                self.assertEqual({j["company"]: j["unverified_days"] for j in jobs}, {"Alpha": 0, "Beta": days})
        with self.at(29):                    # le site répond : l'offre disparue est retirée, l'ancienneté repart de zéro
            jobs, _, _ = self.run_with(first[0], {"https://b/2": tp.job("Stage Achats")})
        self.assertEqual({j["url"]: j["unverified_days"] for j in jobs}, {"https://a/1": 0, "https://b/2": 0})

    def test_empty_site_keeps_the_short_delay(self):
        a, b = {"https://a/1": tp.job("Stage Data")}, {"https://b/1": tp.job("Stage Finance")}
        self.run_with(a, b)
        for days, count in ((6, 2), (8, 1)):
            with self.at(days):
                self.assertEqual(len(self.run_with(a, {})[0]), count)

    def test_postponed_portals_keep_offers_and_state(self):
        w = [portal(n) for n in ("One", "Two", "Three")]
        listing = lambda t: {f"https://{t['name']}/1": tp.job(f"Stage {t['name']}")}
        blocked = set()

        def fake(targets, wants_detail):
            for t in targets:
                status = "postponed" if t["name"] in blocked else "ok"
                yield t, status, "Reporté" if status == "postponed" else listing(t), 1.0
        with (mock.patch.object(jw, "TARGETS", w), mock.patch.object(jw, "run_all", fake),
              contextlib.redirect_stdout(io.StringIO())):
            with mock.patch.object(jw, "WORKDAY_BATCH", 3):
                jw.run_scrape(w, dry_run=False)
            blocked.add("Two")
            with self.at(10), mock.patch.object(jw, "WORKDAY_BATCH", 2):
                jw.run_scrape(w, dry_run=False)
        jobs = json.loads(se.JOBS_FILE.read_text())["jobs"]
        self.assertEqual({j["company"]: j["unverified_days"] for j in jobs}, {"One": 0, "Two": 10, "Three": 10})
        health = json.loads(se.HEALTH_FILE.read_text())
        self.assertEqual({k: health["summary"][k] for k in ("ok", "empty", "error", "postponed")},
                         {"ok": 1, "empty": 0, "error": 0, "postponed": 2})
        for s in health["scrapers"][1:]:
            self.assertEqual((s["status"], s["failures"], s["tried_at"]), ("postponed", 0, s["last_ok"]))
        self.assertEqual(json.loads(jw.STATS_FILE.read_text())[-1]["errors"], 0)

    # ----------------------------------------------------------------- alertes Slack

    BETA = {"https://b/0": tp.job("Stage RH")}

    def pepite(self, days_old=0, place="Nice, FR"):
        return {**tp.job("Stage Stratégie Finance", place), "posted": (jw.utc_now() - timedelta(days=days_old)).isoformat()}

    def test_old_publication_discovered_today_is_announced_once(self):
        base = {"https://a/0": tp.job("Stage RH")}
        self.run_with(base, self.BETA)
        for _ in range(2):
            self.run_with({**base, "https://a/1": self.pepite(20)}, self.BETA)
        self.assertEqual(len(self.sent), 1)
        self.assertIn("1 pépite", self.sent[0]["text"])

    def test_republication_is_not_announced(self):
        self.run_with({"https://a/1": self.pepite(20)}, self.BETA)
        self.run_with({"https://a/2": self.pepite()}, self.BETA)                    # autre URL, même offre
        self.run_with({"https://a/2?utm_source=x": self.pepite()}, self.BETA)       # même URL canonique
        self.assertEqual(self.sent, [])

    def test_same_offer_twice_in_one_run_is_announced_once(self):
        base = {"https://a/0": tp.job("Stage RH")}
        self.run_with(base, self.BETA)
        self.run_with({**base, "https://a/1": self.pepite(20), "https://a/2": self.pepite(1)}, self.BETA)
        self.assertEqual(len(self.sent), 1)
        self.assertIn("1 pépite", self.sent[0]["text"])

    def test_first_successful_read_of_a_company_is_silent(self):
        self.run_with("TimeoutError: Timeout", self.BETA)                           # échec : toujours pas connue
        _, _, seen = self.run_with({"https://a/1": self.pepite()}, self.BETA)
        self.assertEqual(self.sent, [])
        self.assertTrue(seen["https://a/1"]["baseline"])
        self.run_with({"https://a/1": self.pepite(), "https://a/2": self.pepite(5, "Marseille, FR")}, self.BETA)
        self.assertEqual(len(self.sent), 1)

    def test_company_already_read_without_internship_is_known(self):
        self.run_with({"https://a/0": tp.job("Directeur financier")}, self.BETA)
        self.run_with({"https://a/1": self.pepite()}, self.BETA)
        self.assertEqual(len(self.sent), 1)

# Les tests hérités tournent déjà dans test_pipeline
for _name in [n for n in vars(tp.Pipeline) if n.startswith("test_")]:
    setattr(Memory, _name, None)

class Schedule(unittest.TestCase):
    ROOT = Path(__file__).parent

    def test_cron_and_displayed_frequency(self):
        workflow = (self.ROOT / ".github/workflows/scraper.yml").read_text(encoding="utf-8")
        minutes = re.findall(r'^\s*- cron: "(\d+) ', workflow, re.M)
        self.assertEqual(len(minutes), 1)
        self.assertNotIn(int(minutes[0]), (0, 30))
        self.assertNotIn("github.event.schedule ==", workflow)      # un cron modifié ne doit pas désactiver le job
        site = "".join((self.ROOT / "docs" / f).read_text(encoding="utf-8") for f in ("index.html", "app.js"))
        self.assertIsNone(re.search(r"toutes les (\d+|deux) ?h", site))
        self.assertIn("plusieurs fois par jour", site)

if __name__ == "__main__":
    unittest.main()
