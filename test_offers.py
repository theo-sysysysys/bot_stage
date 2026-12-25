"""Tests des règles métier : python3 -m unittest test_offers"""
import unittest
from datetime import datetime, timezone

from offers import (EXCLUDED, OTHER, TARGET, UNKNOWN, detect_duration, detect_start, final_score, is_match, location_tier,
                    parse_title)

REF = datetime(2026, 12, 23, tzinfo=timezone.utc)

class StartDate(unittest.TestCase):
    def check(self, status, *titles, description=False):
        for t in titles:
            with self.subTest(t):
                got = detect_start("Stage Analyste", t, REF) if description else detect_start(t, "", REF)
                self.assertEqual(got[0], status, got)

    def test_excluded_titles(self):
        self.check(EXCLUDED, "Stage M&A - Janvier 2027", "Stage - Consolidation (x/f/m) - mars 2027", "Stage Finance (Avril)",
                   "Finance Intern - ASAP", "Stage contrôle de gestion dès que possible", "Stage - Début immédiat",
                   "Q1 2027 Internship", "Spring 2027 Internship", "Spring Internship Strategy", "Stage janv. 2027",
                   "Janvier - Juin 2027 Stage Strategy", "Stage Janvier/Février 2027", "Internship January to July 2027",
                   "Stage Septembre 2026", "Stage - Septembre à Février 2027", "Stage 01/2027", "Stage Mai 2027", "S1 2027 stage", "Stage IAM - 1er semestre 2027",
                   "Mid-Year Internship (May - Jul/Aug 2027)")

    def test_target_titles(self):
        self.check(TARGET, "Stage Fiscalité – Septembre 2027 – Lyon", "Stage - Rentrée 2027", "Fall 2027 Internship",
                   "Stage S2 2027", "Stage second semestre", "Stage juillet - décembre 2027", "Stage Janvier ou Juillet 2027",
                   "Internship Sept 2027 (6 months)", "Stage Automne 2027", "Stage août", "Stage 09/2027", "H2 2027 Intern",
                   "Stage ASAP ou Septembre 2027", "Off-cycle Internship: July/August 2027")

    def test_other_and_unknown(self):
        self.check(OTHER, "Summer Internship 2027 Summer 2027", "Stage Janvier 2028", "Stage Novembre 2027")
        self.check(UNKNOWN, "Stage Assistant M&A", "Conseiller de vente Printemps Haussmann - Stage", "Java Spring Boot Intern",
                   "You may intern here", "Stage 2027 Data", "Fall Winter Collection Assistant - Stage", "Stage Merchandising 27h")

    def test_description(self):
        self.check(TARGET, "Stage de 6 mois à partir de septembre 2027.", "Start date: July 2027", "Poste à pourvoir dès la rentrée",
                   "Stage de 6 mois à compter du 1er septembre", description=True)
        self.check(EXCLUDED, "Poste à pourvoir dès que possible", "Début : janvier 2027", "Starting in March 2027",
                   "Stage de 6 mois à partir de janvier", "Prise de poste : ASAP", description=True)
        self.check(UNKNOWN, "Fondée en janvier 2015, l'entreprise a démarré en mars.", "You may start with a buddy",
                   "Envoyez votre CV dès janvier 2015", "Clôture des candidatures le 15 janvier 2027",
                   "Vous répondez aux clients as soon as possible", description=True)

    def test_title_wins(self):
        self.assertEqual(detect_start("Stage Septembre 2027", "Poste à pourvoir dès que possible", REF)[0], TARGET)

    def test_labels(self):
        self.assertEqual(detect_start("Stage août", "", REF)[1], "Août 2027")
        self.assertEqual(parse_title("Intern - (start date July, Q3 2027)")[0], "Intern")
        self.assertEqual(detect_start("Stage sept. 2027", "", REF)[1], "Septembre 2027")
        self.assertEqual(detect_start("Stage Janvier ou Juillet 2027", "", REF)[1], "Juillet 2027")

class Rules(unittest.TestCase):
    def test_contract(self):
        self.assertTrue(is_match("https://x/1", {"title": "Stage ou Alternance - Chargé d'études"}))
        self.assertTrue(is_match("https://x/1", {"title": "Alternance Finance", "description": "stage ou alternance"}))
        self.assertFalse(is_match("https://x/1", {"title": "Alternance Finance"}))
        self.assertFalse(is_match("https://x/1", {"title": "Senior Analyst", "description": "expérience (stage ou alternance)"}))
        self.assertFalse(is_match("https://x/1", {"title": "Stage Audit"}))

    def test_misc(self):
        self.assertEqual(detect_duration("Finance (6-month internship)"), "6 mois")
        self.assertEqual(detect_duration("Stage", "Stage d'une durée de 4 à 6 mois"), "4-6 mois")
        self.assertEqual(final_score(9.5, TARGET), 10)
        self.assertEqual(final_score(7, UNKNOWN), 7)
        self.assertEqual(location_tier("Sainte-Maxime, Provence-Alpes-Côte d'Azur, FR"), "paca")
        self.assertEqual(location_tier("Lyon, FR"), "france")
        self.assertEqual(location_tier("London, UK"), "international")

if __name__ == "__main__":
    unittest.main()
