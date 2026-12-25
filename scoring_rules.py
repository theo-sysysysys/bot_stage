"""Règles de notation des offres : c'est LE fichier à modifier pour changer les critères.

Mode d'emploi
- Les mots s'écrivent sans accent, ni majuscule, ni ponctuation : « fin d'études » devient "fin d etudes".
- Une étoile remplace la fin d'un mot : "strateg*" reconnaît stratégie, strategic, strategist...
- "sauf" liste des expressions à ignorer avant de chercher les mots.
- Les points s'ajoutent à BASE ; la note est limitée à 10, ou à PLAFOND si un critère éliminatoire est rempli.
- Ces règles servent aussi à rédiger les critères envoyés à Gemini (fonction ai_criteria, en bas).
- Après un changement qui concerne la lecture des descriptions (fins d'études, langues), augmente
  ANALYSIS_VERSION dans job_watcher.py pour qu'elles soient relues.

Ce fichier est public : n'y mets aucune information personnelle.
"""

BASE = 3
PLAFOND = 4                     # note maximale d'une offre éliminée

# --------------------------------------------------------------------------- dates et format

BONUS_RENTREE = 1               # début de juillet à octobre 2027
BONUS_SEPTEMBRE = 0.2           # en plus : septembre 2027 est le début idéal
MALUS_AUTRE_DATE = -1           # date connue mais hors période (été sans précision, fin 2027, 2028...)
DUREE_MIN_MOIS = 4              # en dessous : éliminatoire
DUREE_IDEALE_MOIS = (4, 6)
BONUS_DUREE = 0.2
BONUS_CESURE = 0.1              # l'annonce cite la césure
BONUS_VIE = 0.1

# --------------------------------------------------------------------------- zones

ZONES = {
    "paca": {"label": "PACA", "points": 2},
    "singapour": {"label": "Singapour", "points": 1.6, "mots": ["singapore", "singapour"]},
    "londres": {"label": "Londres", "points": 1.6, "mots": ["london", "londres"]},
    "international": {"label": "international", "points": 1},
    "france": {"label": "France hors PACA", "points": 0},       # éliminatoire
    "": {"label": "lieu non précisé", "points": 0.5},
}

# --------------------------------------------------------------------------- secteurs (le premier qui correspond compte)
# "entreprises" : noms de companies.json · "secteurs" : champ "sector" · "mots" : cherchés dans le titre, avec "dans"

SECTEURS = [
    {"id": "horlogerie", "label": "horlogerie", "points": 2,
     "entreprises": ["Richemont", "Audemars Piguet", "Rolex", "Patek Philippe", "Richard Mille", "Swatch Group", "Breitling",
                     "Tudor", "Chopard"],
     "mots": ["watch*", "horlog*", "montre*", "timepiece*", "hublot", "tag heuer", "zenith"], "dans": ["Luxe"]},
    {"id": "luxe", "label": "luxe", "points": 1.5, "secteurs": ["Luxe"]},
    {"id": "porsche", "label": "Porsche", "points": 1.5, "entreprises": ["Porsche"]},
    {"id": "f1", "label": "F1", "points": 1.4, "secteurs": ["F1"]},
    {"id": "football", "label": "football", "points": 1.3,
     "entreprises": ["City Football Group", "UEFA", "FIFA", "Paris Saint-Germain"]},
    {"id": "auto", "label": "automobile", "points": 1.2, "secteurs": ["Auto"]},
    {"id": "sport", "label": "sport", "points": 1, "secteurs": ["Sport"]},
    {"id": "strategie", "label": "cabinet de stratégie / Big 4", "points": 1.2, "secteurs": ["Big 4"],
     "entreprises": ["Bain & Company", "BCG", "Roland Berger", "Simon-Kucher", "Oliver Wyman", "Portas Consulting",
                     "L.E.K. Consulting", "Kearney", "Arthur D. Little", "Advancy", "CVA", "AlixPartners"]},
    {"id": "conseil", "label": "cabinet de conseil", "points": 1, "secteurs": ["Conseil"]},
]

# --------------------------------------------------------------------------- missions (la plus forte du titre compte)
# "cible": True = mission recherchée. Une offre qui en contient une n'est jamais traitée comme de la finance pure.

MISSIONS = [
    {"label": "marketing stratégique", "points": 3, "cible": True,
     "mots": ["marketing strateg*", "strategic marketing", "strategie marketing", "brand strateg*", "go to market",
              "market intelligence", "marketing intelligence", "etude* de marche"]},
    {"label": "stratégie", "points": 3, "cible": True, "mots": ["strateg*", "market entry", "corporate development"],
     "sauf": ["strategic sourcing", "strategic purchasing", "strategic communication*", "account strateg*",
              "strategic capital", "strategic account*"]},
    {"label": "business development", "points": 3, "cible": True,
     "mots": ["business develop*", "business dev", "developpement commercial", "developpement des affaires",
              "developpeur commercial", "developpeu* d affaires"]},
    {"label": "développement international", "points": 3, "cible": True,
     "mots": ["developpement international", "international develop*", "international expansion",
              "expansion international*", "international business"]},
    # Dans un cabinet de stratégie ou un Big 4, le conseil vaut autant que la stratégie (POINTS_CONSEIL_STRATEGIE)
    {"label": "conseil", "points": 2, "cible": True, "mots": ["consult*", "conseil", "advisory", "transformation", "due diligence"],
     "sauf": ["global advisory"]},
    {"label": "gestion de projet", "points": 1, "mots": ["chef* de projet*", "project manag*", "pmo", "business analys*", "pricing"]},
    {"label": "marketing", "points": 1, "mots": ["marketing", "brand manag*", "product manag*", "chef* de produit*"]},
]
POINTS_CONSEIL_STRATEGIE = 3
POINTS_MISSION_DESCRIPTION = 0.5        # mission citée seulement dans la description

HORS_CIBLE = {"label": "métier hors cible", "points": -1.5, "mots": [
    "rh", "hr", "human resource*", "ressources humaines", "talent", "recrut*", "recruit*", "payroll", "juridique", "legal",
    "juriste", "droit", "communication*", "relations presse", "press", "pr", "public relations", "social media", "influence*",
    "event*", "evenement*", "design*", "graphi*", "stylis*", "couture", "craft*", "artisan*", "logisti*", "supply chain",
    "warehouse", "qualite", "quality", "administrative", "administratif", "office manag*", "back office", "front office",
    "photo*", "video*", "content", "contenu", "visual merchandis*", "hospitality", "procurement", "achats", "purchasing",
    "production", "packaging", "regulatory", "actuarial", "talent pool"]}

# --------------------------------------------------------------------------- critères éliminatoires

FIN_ETUDES = {
    "label": "réservé aux fins d'études",
    "titre": ["fin d etude*", "pfe", "end of stud*", "final year", "graduation", "master thesis", "masterarbeit",
              "abschlussarbeit", "bachelorarbeit"],
    "description": ["stage de fin d etude*", "stage fin d etude*", "convention de fin d etude*", "projet de fin d etude*",
                    "end of stud* internship", "final year internship"],
    # Un seul de ces mots, dans le titre ou la description, et l'offre reste acceptée
    "accepte_si": ["cesure*", "gap year", "annee intermediaire", "annee de coupure"],
}
TECHNIQUE = {
    "label": "technique",
    "mots": ["developpeu*", "developer*", "software", "logiciel*", "engineer*", "ingenieur*", "ingenierie", "cyber*", "devops",
             "full stack", "fullstack", "front end", "frontend", "back end", "backend", "java", "python", "informatique", "it",
             "cloud", "infrastructure*", "data scien*", "machine learning", "deep learning", "scientist*", "researcher*",
             "quantitative", "quant", "technicien*", "technician*", "embarque*", "embedded", "electroni*", "mecani*",
             "mechanical", "robotique", "robotics", "cryptograph*", "reseaux", "hyperviseu*", "servicenow", "pentest",
             "developpement d un*", "developpement d evolution*", "recherche et developpement", "r d", "ui ux", "iot"],
    "sauf": ["business engineer*", "value engineering", "ingenieur* commercia*", "ingenieur* d affaires",
             "developpeu* d affaires", "developpeu* commercia*", "business developer*",
             "strategy data science", "strategy and data science"],
}
BOUTIQUE = {
    "label": "vente en boutique",
    "mots": ["retail", "boutique*", "store*", "magasin*", "conseill* de vente*", "conseill* e de vente*", "vendeu*",
             "sales associate*", "sales advisor*", "sales assistant*", "client advisor*", "beauty advisor*", "welcomist*",
             "stock intern*", "stock assistant*", "stage experience lead"],
    # Fonctions de siège qui citent le commerce de détail
    "sauf": ["retail strateg*", "retail marketing", "retail develop*", "retail performance", "retail operations", "retail finance",
             "finance retail", "store design", "store planning", "retail excellence", "retail analy*", "retail project*", "retail consult*", "app store"],
}
FINANCE = {
    "label": "finance pure",
    "mots": ["financ*", "m a", "fusions", "acquisition*", "invest*", "private equity", "equity", "venture capital", "banking",
             "banque", "treasury", "tresorerie", "controle de gestion", "control* de gestion", "controleur*", "controlling",
             "controller*", "management control", "fp a", "consolidation", "valuation", "asset management", "wealth", "credit",
             "risk*", "capital markets", "strategic capital", "capital solutions", "fund*", "trading", "trader*", "deals",
             "transaction*", "global advisory", "accountant", "tributacion"],
    "sauf": ["talent acquisition*", "customer acquisition", "client acquisition", "user acquisition"],
    # Exception : acceptée dans ces secteurs, à l'étranger
    "secteurs_acceptes": ["horlogerie", "luxe"], "zones_acceptees": ["singapour", "londres", "international"],
    "points_exception": 2, "label_exception": "finance dans le luxe à l'international",
}
# Une annonce si ancienne est le plus souvent oubliée ou permanente. Seules les dates exactes comptent.
ANCIENNETE = {"label": "publiée > 1 an", "jours": 365}
LANGUES = {
    "label": "langue exigée",
    "langues": {
        "allemand": ["allemand", "german", "deutsch", "deutschkenntnisse"], "espagnol": ["espagnol", "spanish", "espanol"],
        "italien": ["italien", "italian", "italiano"], "portugais": ["portugais", "portuguese"],
        "néerlandais": ["neerlandais", "dutch"], "mandarin": ["mandarin", "chinois", "chinese", "cantonese", "cantonais"],
        "japonais": ["japonais", "japanese"], "coréen": ["coreen", "korean"], "arabe": ["arabe", "arabic"],
        "polonais": ["polonais", "polish"], "russe": ["russe", "russian"], "thaï": ["thai"]},
    "exige": ["courant*", "fluen*", "native*", "natif*", "mother tongue", "maternelle", "maitrise*", "exige*", "requis*",
              "required", "requires", "requirement", "mandatory", "must", "obligatoire", "imperati*", "indispensable", "bilingu*",
              "proficien*", "speaker*", "speaking", "c1", "c2", "business level", "fliessend*", "verhandlungssicher*",
              "sehr gute*", "ottima", "fluente", "nivel alto"],
    # Dans la même phrase, ces mots signalent un simple « plus »
    "facultatif": ["plus", "atout*", "apprecie*", "asset", "nice to have", "advantage*", "bonus", "souhait*", "preferred",
                   "preferabl*", "ideal*", "desirable", "beneficial", "welcome", "optional", "von vorteil", "wunschenswert", "ou autre*",
                   "any other", "another"],
    # Annonce rédigée dans une autre langue : elle est de fait exigée
    "titres": {"allemand": ["praktik*", "werkstudent*", "deine bewerbung"], "italien": ["tirocinio", "stagista"],
               "espagnol": ["practicas", "becari*", "trainee de"]},
}

# --------------------------------------------------------------------------- critères rédigés pour Gemini

def ai_criteria():
    listing = lambda rows: ", ".join(r["label"] for r in rows)
    zones = ", ".join(f"{z['label']} (+{z['points']:g})" for k, z in ZONES.items() if k not in ("france", ""))
    sectors = ", ".join(f"{s['label']} (+{s['points']:g})" for s in SECTEURS)
    low, high = DUREE_IDEALE_MOIS
    return f"""## ÉLIMINATOIRES → note plafonnée à {PLAFOND}/10 (un seul suffit)
    - Lieu en France hors région PACA (Paris compris).
    - Stage réservé aux fins d'études. Une offre « fin d'études ou césure » reste acceptée.
    - Durée inférieure à {DUREE_MIN_MOIS} mois.
    - Poste technique : développeur, ingénieur, cybersécurité, informatique pure, data science.
    - Vente en boutique.
    - Langue exigée autre que le français ou l'anglais. Si elle est seulement un « plus », ne pénalise pas.
    - Finance pure (M&A, contrôle de gestion, trésorerie...), SAUF dans l'horlogerie ou le luxe à l'international.
    - Début avant juillet 2027.

    ## CE QUI FAIT MONTER LA NOTE
    - Format : stage de césure de {low} à {high} mois, début idéal en septembre 2027 (juillet et août 2027 acceptés). VIE court possible.
    - Zones, par priorité : {zones}.
    - Missions recherchées : conseil en stratégie, {listing(m for m in MISSIONS if m.get("cible"))}.
    - Secteurs : {sectors}.

    ## ÉCHELLE
    - 9 à 10 : mission recherchée, zone prioritaire ou secteur fort, et dates compatibles.
    - 7 à 8,9 : mission recherchée, avec un point moyen ou inconnu.
    - 5 à 6,9 : aucune élimination, mais mission éloignée.
    - Ne donne pas la même note à toutes les bonnes offres : utilise les décimales."""
