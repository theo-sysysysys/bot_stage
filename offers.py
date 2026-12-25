"""Règles métier sur les offres : filtrage, localisation, dates, score, empreintes. Aucun accès réseau."""

import hashlib
import html
import re
import unicodedata
from datetime import datetime, timedelta, timezone
from urllib.parse import unquote, urlparse
from zoneinfo import ZoneInfo

import scoring_rules as rules

PARIS = ZoneInfo("Europe/Paris")

KEYWORDS = ["stage", "intern", "internship", "trainee", "césure", "placement"]
EXCLUDE = ["audit", "accounting", "comptabilité", "tax", "assurance"]
MATCH_CONTRACT_TYPE = False

MATCH_ONLY_KEYWORDS = ["stages", "stagiaire", "stagiaires", "interns", "internships", "cesure", "gap year",
                       "praktikum", "praktikant", "praktikantin", "stagista", "tirocinio", "prácticas"]
KEYWORD_RE = re.compile(r"\b(" + "|".join(map(re.escape, KEYWORDS + MATCH_ONLY_KEYWORDS)) + r")\b", re.IGNORECASE)
# Volontariat International en Entreprise. En capitales, « VIE » est aussi un mot courant : « qualité de VIE », « VIE scolaire »
VIE_RE = re.compile(
    r"(?<!DE )(?<!LA )(?<!EN )(?<!SA )(?<!UNE )(?<!NON )(?<!NON-)(?<!ASSURANCE )(?<!ASSURANCE-)(?<!EPARGNE )(?<!ÉPARGNE )(?<!\w)"
    r"V\.?I\.?E\b(?!\s*(?:&|SCOLAIRE|ASSOCIATIVE|[EÉ]TUDIANTE|PRIV[EÉ]E|PROFESSIONNELLE|SOCIALE|LOCALE|AU |DE |DES |DU ))"
    r"|(?i:\bvolont(?:ariat|aire) international\b)")
PERMANENT_RE = re.compile(r"(?i)\b(cdi|cdd|permanent|fixed[- ]term|contrat à durée)\b")
EXCLUDE_RE = re.compile(r"\b(" + "|".join(map(re.escape, EXCLUDE)) + r")", re.IGNORECASE)

# --------------------------------------------------------------------------- nettoyage du texte

def clean_location(text):
    text = " ".join(str(text or "").replace("\xa0", " ").split())
    text = re.sub(r"\bFR?-\d{5}\b\s*(.*)", r"\1, FR", text)      # « F-60200 Compiègne » : le code postal dit le pays
    if re.search(r"(?i)^(available in )?\d+ (locations?|lieux|standorte|emplacements)( available)?$", text):
        return ""
    text = re.sub(r"(?i)\s*\+\s*\d+\s*(more|autres?|weitere)\W*$", "", text)
    text = re.sub(r"(?i)^(locations?|lieux?|localisation|ville)\s*:\s*", "", text)
    text = re.sub(r"\b\d{4,6}\b", "", text)
    parts = [p.strip() for p in re.split(r"\s*,\s*", text) if p.strip()]
    return ", ".join(dict.fromkeys(parts))

def plain_text(value, limit=8000):
    if isinstance(value, dict):
        value = " ".join(plain_text(v, limit) for v in value.values())
    elif isinstance(value, list):
        value = " ".join(plain_text(v, limit) for v in value)
    text = html.unescape(re.sub(r"<[^>]+>", " ", html.unescape(str(value or ""))))
    return " ".join(text.split())[:limit]

def join_location(*parts):
    out = []
    for part in parts:
        part = " ".join(str(part or "").split())
        if part and part.lower() not in (o.lower() for o in out):
            out.append(part)
    return clean_location(", ".join(out))

# --------------------------------------------------------------------------- filtrage

WORK_STUDY_RE = re.compile(
    r"(?i)\b(alternance|alternant\w*|apprenti\w*|apprentice\w*|contrat (?:de )?pro\w*|professionnalisation"
    r"|work[- ]?study|ausbildung|duales? studium|dual study|werkstudent\w*)\b")
_STAGE_WORD = r"(?:stage(?:\s+de\s+fin\s+d.?[ée]tudes)?|internship|intern|stagiaire)"
_WORK_STUDY_WORD = r"(?:alternance|alternant\w*|apprentissage|apprenticeship|apprenti\w*)"
_EITHER = r"\s*(?:/|\||\bou\b|\bor\b|&|\+|\bet\b|\band\b|-|–)?\s*(?:(?:en|un|une|an|in|a)\s+)?"
STAGE_OR_WORK_STUDY_RE = re.compile(
    rf"(?i)\b{_STAGE_WORD}{_EITHER}{_WORK_STUDY_WORD}\b|\b{_WORK_STUDY_WORD}{_EITHER}{_STAGE_WORD}\b")

def is_match(url, job):
    title = job["title"]
    if EXCLUDE_RE.search(title):
        return False
    if VIE_RE.search(title) and not PERMANENT_RE.search(f"{title} {job.get('contract', '')}"):
        return True
    path = unquote(urlparse(url).path).replace("_", " ").replace("-", " ")
    if STAGE_OR_WORK_STUDY_RE.search(f"{title} {path}"):
        return True
    # La description seule ne suffit pas : beaucoup de CDI y citent « première expérience (stage ou alternance) »
    if WORK_STUDY_RE.search(title) and STAGE_OR_WORK_STUDY_RE.search(job.get("description", "")):
        return True
    haystack = f"{title} {path}"
    if MATCH_CONTRACT_TYPE:
        haystack += f" {job.get('contract', '')}"
    if WORK_STUDY_RE.search(f"{title} {job.get('contract', '')}") and not KEYWORD_RE.search(title):
        return False
    return bool(KEYWORD_RE.search(haystack))

# --------------------------------------------------------------------------- localisation

PACA_PLACES = [
    "paca", "provence", "cote d azur", "bouches du rhone", "alpes maritimes", "alpes de haute provence",
    "hautes alpes", "vaucluse", "var",
    "marseille", "aix en provence", "aix marseille", "nice", "toulon", "cannes", "avignon", "antibes", "sophia antipolis",
    "valbonne", "biot", "mougins", "grasse", "le cannet", "cagnes sur mer", "saint laurent du var", "menton",
    "frejus", "saint raphael", "saint tropez", "hyeres", "la seyne sur mer", "draguignan", "brignoles",
    "arles", "martigues", "aubagne", "la ciotat", "istres", "salon de provence", "vitrolles", "marignane",
    "gardanne", "rousset", "meyreuil", "les milles", "carpentras", "cavaillon", "pertuis",
    "gemenos", "ollioules", "fuveau", "bouc bel air", "cabries", "eguilles", "sorgues", "le pontet", "cassis", "allauch",
    "fos sur mer", "berre l etang", "port de bouc", "miramas", "villeneuve loubet", "vence", "carros", "sainte maxime",
    "cogolin", "la garde", "la valette du var", "six fours les plages", "sanary sur mer", "bandol", "le castellet",
    "manosque", "digne les bains", "gap", "briancon", "saint paul lez durance", "cadarache",
]
FRANCE_PLACES = [
    "france", "fr", "fra", "ile de france", "idf",
    "paris", "la defense", "puteaux", "courbevoie", "neuilly sur seine", "levallois perret", "boulogne billancourt",
    "issy les moulineaux", "nanterre", "rueil malmaison", "saint cloud", "sevres", "clichy", "saint denis",
    "saint ouen", "pantin", "montreuil", "ivry sur seine", "gennevilliers", "colombes", "versailles", "velizy",
    "guyancourt", "massy", "saint quentin en yvelines", "roissy", "cergy", "marne la vallee", "bobigny",
    "lyon", "villeurbanne", "bordeaux", "merignac", "pessac", "lille", "toulouse", "blagnac", "nantes",
    "strasbourg", "rennes", "montpellier", "grenoble", "annecy", "clermont ferrand", "dijon", "tours", "orleans",
    "rouen", "le havre", "caen", "reims", "metz", "nancy", "besancon", "limoges", "poitiers", "angers", "brest",
    "le mans", "amiens", "perpignan", "nimes", "pau", "bayonne", "biarritz", "la rochelle", "chamonix",
    "compiegne", "verneuil en halatte", "chateauneuf sur isere", "vendome", "cognac", "epernay", "ay", "saint jean de braye", "gien", "chartres", "evreux", "troyes",
    # Île-de-France
    "fontainebleau", "maisons alfort", "montigny le bretonneux", "neuilly", "pre saint gervais", "creteil", "vincennes",
    "charenton le pont", "vitry sur seine", "villejuif", "arcueil", "cachan", "gentilly", "malakoff", "montrouge", "chatillon",
    "clamart", "meudon", "bagneux", "antony", "asnieres sur seine", "bois colombes", "la garenne colombes", "suresnes",
    "argenteuil", "aubervilliers", "bagnolet", "drancy", "villepinte", "tremblay en france", "noisy le grand", "poissy",
    "saint germain en laye", "le chesnay", "plaisir", "trappes", "elancourt", "palaiseau", "saclay", "gif sur yvette", "les ulis",
    "evry", "corbeil essonnes", "melun", "meaux", "chessy", "serris", "bussy saint georges", "torcy", "pontoise", "rungis", "orly",
    # Hauts-de-France, Normandie, Grand Est
    "chamant", "le meux", "venette", "chantilly", "senlis", "creil", "beauvais", "roubaix", "tourcoing", "villeneuve d ascq",
    "marcq en baroeul", "marcq en bar ul", "wasquehal", "croix", "dunkerque", "calais", "valenciennes", "arras", "lens", "douai", "saint quentin",
    "cherbourg", "sandouville", "alencon", "mulhouse", "colmar", "charleville mezieres", "epinal", "thionville", "haguenau",
    # Ouest et Centre
    "saint gregoire", "cesson sevigne", "vannes", "lorient", "quimper", "saint brieuc", "saint malo", "saint nazaire", "saint herblain",
    "cholet", "la roche sur yon", "niort", "angouleme", "blois", "bourges", "chateauroux",
    # Sud-Ouest, Occitanie
    "labege", "colomiers", "albi", "castres", "montauban", "tarbes", "agen", "perigueux", "carcassonne", "narbonne", "beziers",
    "sete", "ales", "thuir", "talence", "begles",
    # Auvergne-Rhône-Alpes, Bourgogne
    "courchevel", "meribel", "val d isere", "megeve", "chambery", "aix les bains", "annemasse", "archamps", "saint etienne", "roanne",
    "venissieux", "ecully", "limonest", "saint priest", "echirolles", "meylan", "oyonnax", "bourg en bresse", "chalon sur saone",
    "macon", "auxerre", "belfort", "montbeliard", "ajaccio", "bastia",
    # Régions et départements sans homonyme étranger
    "hauts de france", "normandie", "grand est", "bretagne", "pays de la loire", "centre val de loire", "nouvelle aquitaine",
    "occitanie", "auvergne", "bourgogne", "franche comte", "corse", "hauts de seine", "seine saint denis", "val de marne", "val d oise",
    "seine et marne", "yvelines", "essonne", "oise", "pas de calais", "seine maritime", "calvados", "bas rhin", "haut rhin",
    "ille et vilaine", "finistere", "morbihan", "cotes d armor", "loire atlantique", "maine et loire", "vendee", "gironde",
    "haute garonne", "herault", "savoie", "haute savoie", "isere", "puy de dome",
    # Outre-mer
    "guadeloupe", "martinique", "guyane", "mayotte", "la reunion", "saint barthelemy", "french overseas",
]
_PLACES_RE = {tier: re.compile(r"\b(?<!new )(" + "|".join(map(re.escape, places)) + r")\b")
              for tier, places in (("paca", PACA_PLACES), ("france", FRANCE_PLACES))}
# Grandes villes étrangères, pour reconnaître une offre ouverte à la fois en France et ailleurs
_FOREIGN_RE = re.compile(r"\b(london|londres|singapore|singapour|new york|san francisco|hong kong|dubai|zurich|geneva|geneve"
                         r"|milan|milano|madrid|barcelona|berlin|munich|frankfurt|amsterdam|brussels|bruxelles|dublin|tokyo"
                         r"|shanghai|sydney|toronto|budapest|luxembourg|casablanca)\b")
# Pays et États étrangers : « Paris, Texas » ou « Brest, Belarus » ne sont pas en France
_FOREIGN_COUNTRY_RE = re.compile(
    r"\b(united states|usa|etats unis|united kingdom|gbr|england|scotland|royaume uni|angleterre|ireland|irlande|germany|deutschland|allemagne"
    r"|austria|autriche|switzerland|suisse|schweiz|che|belgium|belgique|netherlands|pays bas|spain|espagne|portugal|italy|italia|italie"
    r"|poland|pologne|belarus|bielorussie|romania|roumanie|canada|quebec|ontario|mexico|mexique|brazil|bresil|china|chine|japan|japon"
    r"|india|inde|morocco|maroc|tunisia|tunisie|algeria|algerie|senegal|cote d ivoire|cameroun|australia|australie|texas|tennessee"
    r"|kentucky|louisiana|illinois|missouri|minnesota)\b")
# Codes à deux lettres qui ne désignent pas l'étranger : la France, ses territoires, et « XX » (inconnu)
_FRENCH_CODES = {"FR", "XX", "GP", "MQ", "GF", "RE", "YT", "BL", "MF", "PM", "NC", "PF"}
_DEPARTMENT_RE = re.compile(r"\((0[1-9]|[1-8]\d|9[0-5]|2[AB]|97[1-6])\)")
_PACA_DEPARTMENTS = {"04", "05", "06", "13", "83", "84"}
LOCATION_TIERS = {
    "paca": ("💙💙", "Région PACA"),
    "france": ("🇫🇷", "France (hors PACA)"),
    "international": ("🌍", "International"),
    "": ("❔", "Lieu non précisé"),
}

# Noms de villes sans ambiguïté, cherchés dans le titre quand la source ne donne pas de lieu
_TITLE_PLACES_RE = re.compile(r"(?i)\b(marseille|aix-en-provence|toulon|sophia[- ]antipolis|cannes|avignon|paris|lyon|lille|toulouse"
                              r"|bordeaux|nantes|strasbourg|rennes|montpellier|grenoble|annecy|london|londres|milano?|madrid"
                              r"|geneva|genève|dubai|singapore|new york|hong kong|luxembourg)\b")

def location_from_title(title):
    m = _TITLE_PLACES_RE.search(title or "")
    return m.group(1).title() if m else ""

def location_tier(location):
    norm = _norm(location)
    if not norm:
        return ""
    codes = {p.strip() for p in re.split(r"[,;/|()]", location) if re.fullmatch(r"\s*[A-Z]{2}\s*", p)}
    in_france = "FR" in codes or re.search(r"\b(france|fra)\b", norm)
    abroad = _FOREIGN_COUNTRY_RE.search(norm) or codes - _FRENCH_CODES
    department = _DEPARTMENT_RE.search(location)                     # « Compiègne (60) »
    if department and not abroad:
        return "paca" if department.group(1) in _PACA_DEPARTMENTS else "france"
    for tier, pattern in _PLACES_RE.items():
        if pattern.search(norm):
            if abroad and not in_france:
                return "international"
            # « London, Paris, New York » : l'offre est ouverte aussi à l'étranger
            return "international" if tier == "france" and (_FOREIGN_RE.search(norm) or _FOREIGN_COUNTRY_RE.search(norm)) else tier
    return "france" if codes & _FRENCH_CODES - {"XX"} else "international"

# Pays affichés dans le filtre du site : code à deux lettres, puis noms et villes tels que les portails les écrivent
_COUNTRIES = {
    "Allemagne": ("DE",
        "germany, deutschland, allemagne, berlin, munich, munchen, muenchen, hamburg, hambourg, frankfurt, francfort, "
        "stuttgart, dusseldorf, cologne, leipzig, weissach, zuffenhausen, ludwigsburg, sachsenheim, monsheim, "
        "filderstadt, birkenfeld, glashutte, glashuette, regensburg, landshut, dingolfing, garching, herzogenaurach, "
        "bietigheim"),
    "Autriche": ("AT", "austria, autriche, vienna, wien, salzburg, steyr"),
    "Belgique": ("BE", "belgium, belgique, brussels, bruxelles, brussel, diegem"),
    "Suisse": ("CH",
        "switzerland, suisse, schweiz, che, geneva, geneve, zurich, zuerich, lausanne, basel, bale, lucerne, lugano, "
        "nyon, meyrin, neuchatel, schaffhausen, winterthur, plan les ouates, la chaux de fonds, le brassus, le locle, le "
        "sentier, villars sur glane, st gallen, les breuleux, bienne, fribourg, grenchen, couvet, buttes, glovelier"),
    "Luxembourg": ("LU", "luxembourg, leudelange, leideleng"),
    "Pays-Bas": ("NL", "netherlands, pays bas, amsterdam, utrecht, hilversum, breda"),
    "Royaume-Uni": ("GB",
        "united kingdom, royaume uni, england, scotland, gbr, london, londres, manchester, woking, milton keynes, "
        "farnborough, oxford, goodwood, newcastle"),
    "Irlande": ("IE", "ireland, irlande, dublin, cork"),
    "Espagne": ("ES", "spain, espagne, madrid, barcelona, barcelone, getafe, marbella, las palmas, ciudad real, barbera del valles"),
    "Portugal": ("PT", "portugal, lisbon, lisboa, lisbonne, porto"),
    "Italie": ("IT",
        "italy, italia, italie, milan, milano, rome, roma, turin, torino, florence, firenze, venezia, venice, bologna, "
        "brescia, palermo, treviso, trento, rubano, valenza, vittuone, scandicci, naples, napoli, padova"),
    "Pologne": ("PL", "poland, pologne, warsaw, krakow, cracovie, wroclaw, katowice"),
    "Tchéquie": ("CZ", "czech, czech republic, prague"),
    "Hongrie": ("HU", "hungary, hongrie, budapest, vecses"),
    "Roumanie": ("RO", "romania, roumanie, bucharest"),
    "Grèce": ("GR", "greece, grece, athens, athenes"),
    "Chypre": ("CY", "cyprus, chypre, nicosia, limassol"),
    "Ukraine": ("UA", "ukraine, kyiv"),
    "Danemark": ("DK", "denmark, danemark, copenhagen, kobenhavn, aarhus, aalborg"),
    "Suède": ("SE", "sweden, suede, stockholm"),
    "Turquie": ("TR", "turkiye, turkey, turquie, istanbul"),
    "Monaco": ("MC", "monaco"),
    "États-Unis": ("US",
        "united states, etats unis, usa, new york, seattle, houston, boston, chicago, miami, san francisco, los angeles, "
        "las vegas, costa mesa, mountain view, santa monica, salt lake city, bellevue, stamford, pittsburgh, atlanta, "
        "manhattan"),
    "Canada": ("CA", "canada, toronto, montreal, vancouver, calgary, ottawa"),
    "Mexique": ("MX", "mexico, mexique"),
    "Brésil": ("BR", "brazil, bresil, sao paulo"),
    "Chili": ("CL", "chile, chili, santiago"),
    "Pérou": ("PE", "peru, perou, lima"),
    "Colombie": ("CO", "colombia, colombie, bogota"),
    "Équateur": ("EC", "ecuador, equateur, quito"),
    "Costa Rica": ("CR", "costa rica"),
    "Singapour": ("SG", "singapore, singapour"),
    "Hong Kong": ("HK", "hong kong"),
    "Macao": ("MO", "macau, macao"),
    "Chine": ("CN", "china, chine, chinese mainland, shanghai, beijing, pekin, guangzhou, shenzhen"),
    "Taïwan": ("TW", "taiwan, taipei"),
    "Japon": ("JP", "japan, japon, tokyo"),
    "Corée du Sud": ("KR", "korea, coree, seoul"),
    "Inde": ("IN", "india, inde, mumbai, bengaluru, gurugram, noida, pune"),
    "Thaïlande": ("TH", "thailand, thailande, bangkok"),
    "Vietnam": ("VN", "vietnam, hanoi, ha noi, ho chi minh"),
    "Malaisie": ("MY", "malaysia, malaisie, kuala lumpur"),
    "Indonésie": ("ID", "indonesia, indonesie, jakarta"),
    "Philippines": ("PH", "philippines, manila, makati, taguig"),
    "Brunei": ("BN", "brunei, bandar seri begawan"),
    "Australie": ("AU", "australia, australie, sydney, melbourne"),
    "Nouvelle-Zélande": ("NZ", "new zealand, nouvelle zelande, auckland"),
    "Émirats arabes unis": ("AE", "united arab emirates, emirats arabes unis, dubai, abu dhabi"),
    "Qatar": ("QA", "qatar, doha"),
    "Arabie saoudite": ("SA", "saudi arabia, arabie saoudite, riyadh"),
    "Maroc": ("MA", "morocco, maroc, casablanca, marrakech"),
    "Tunisie": ("TN", "tunisia, tunisie, tunis"),
    "Côte d'Ivoire": ("CI", "cote d ivoire, abidjan"),
    "Afrique du Sud": ("ZA", "south africa, afrique du sud, johannesburg"),
    "Kenya": ("KE", "kenya, nairobi"),
}
_COUNTRY_RES = {name: re.compile(rf"\b(?:{'|'.join(map(re.escape, words.split(', ')))})\b") for name, (_, words) in _COUNTRIES.items()}
_COUNTRY_BY_CODE = {code: name for name, (code, _) in _COUNTRIES.items()}

def countries_of(location):
    """Pays cités par un lieu, en français. Vide s'il est inconnu : le filtre du site cherche alors dans le lieu lui-même."""
    norm, tier = _norm(location), location_tier(location)
    if tier in ("paca", "france"):
        return ["France"]
    found = [name for name, pattern in _COUNTRY_RES.items() if pattern.search(norm)]
    if not found:                            # « Pittsburgh, PA, US » : le pays est écrit en dernier
        codes = [p.strip() for p in re.split(r"[,;/|()]", location or "") if re.fullmatch(r"\s*[A-Z]{2}\s*", p)]
        found = [_COUNTRY_BY_CODE[c] for c in reversed(codes) if c in _COUNTRY_BY_CODE][:1]
    # « London, Paris, New York » : l'offre est ouverte dans plusieurs pays, dont la France
    return ["France", *found] if _PLACES_RE["france"].search(norm) and _FOREIGN_RE.search(norm) else found

# --------------------------------------------------------------------------- dates

def utc_now():
    return datetime.now(timezone.utc)

def parse_date(value):
    if not value:
        return None
    try:
        d = datetime.fromisoformat(value)
    except ValueError:
        return None
    return d.replace(tzinfo=PARIS) if d.tzinfo is None else d

# --------------------------------------------------------------------------- analyse du titre

_MONTHS = {
    "Janvier": r"janvier|janv|january|januar|jan|gennaio|enero",
    "Février": r"février|fevrier|févr|fevr|february|februar|feb|febbraio|febrero",
    "Mars": r"mars|march|märz|marz|mar|marzo",
    "Avril": r"avril|april|apr|aprile|abril",
    "Mai": r"mai|may|maggio|mayo",
    "Juin": r"juin|june|juni|jun|giugno|junio",
    "Juillet": r"juillet|july|juli|jul|luglio|julio",
    "Août": r"août|aout|august|aug|agosto",
    "Septembre": r"septembre|september|sept|sep|settembre|septiembre",
    "Octobre": r"octobre|october|oktober|oct|okt|ottobre|octubre",
    "Novembre": r"novembre|november|nov|noviembre",
    "Décembre": r"décembre|decembre|december|dezember|dec|dez|dicembre|diciembre",
}
_SEASONS = {
    "Printemps": r"printemps|spring|frühling|primavera",
    "Été": r"été|summer|sommer|estate|verano",
    "Automne": r"automne|fall|autumn|herbst|autunno|otoño",
    "Hiver": r"hiver|winter|inverno|invierno",
}
_YEAR = r"(?:20[2-3]\d|'?[2-3]\d)"
_MONTH_RE = re.compile(r"\b(" + "|".join(_MONTHS.values()) + r")\.?\b", re.IGNORECASE)
_SEASON_RE = re.compile(r"\b(" + "|".join(_SEASONS.values()) + r")\b", re.IGNORECASE)
_MONTH_OR_SEASON = "|".join(list(_MONTHS.values()) + list(_SEASONS.values()))

DURATION_RE = re.compile(
    r"\b(\d{1,2})(?:\s*(?:-|–|à|a|to|bis|or|ou)\s*(\d{1,2}))?\s*"
    r"-?(mois|months?|monate?n?|mesi|meses|semaines|weeks?|wochen)\b", re.IGNORECASE)
PERIOD_RE = re.compile(
    r"(?:\b(?:start(?:ing)?|début|debut|dès|from|à partir de|ab|starting date)\s*:?\s*)?"
    r"(?:"
    r"\b(asap|dès que possible|des que possible|immédiatement|immediately|immediate start|sofort)\b"
    rf"|\b(?:(?:{_MONTH_OR_SEASON})\.?\s*(?:/|-|–|et|and|&|ou|or)\s*)?(?:{_MONTH_OR_SEASON})\.?(?:\s+{_YEAR})?\b"
    rf"|\b(?:H[12]|Q[1-4]|S[12])\s*{_YEAR}\b"
    r"|\b20[2-3]\d\b"
    r")", re.IGNORECASE)
GENDER_RE = re.compile(
    r"\(?\s*\b(?:[HFMWDX]\s*/\s*){1,3}[HFMWDX]\b\s*\)?"
    r"|\(\s*(?:all genders?|tous genres?)\s*\)", re.IGNORECASE)
_UNITS = {"mois": "mois", "month": "mois", "months": "mois", "monat": "mois", "monate": "mois", "monaten": "mois",
          "mesi": "mois", "meses": "mois", "semaines": "semaines", "week": "semaines", "weeks": "semaines",
          "wochen": "semaines"}

def _pretty_period(raw):
    text = " ".join(raw.split())
    if re.fullmatch(r"(?i)asap|dès que possible|des que possible|immédiatement|immediately|immediate start|sofort", text):
        return "ASAP"
    text = re.sub(r"(?i)^(start(ing)?|début|debut|dès|from|à partir de|ab|starting date)\s*:?\s*", "", text)
    for canonical, pattern in {**_MONTHS, **_SEASONS}.items():
        text = re.sub(rf"(?i)\b({pattern})\.?(?=\W|$)", canonical, text)
    text = re.sub(r"'?\b([2-3]\d)\b(?!\d)", r"20\1", text) if not re.search(r"20[2-3]\d", text) else text
    return text[:1].upper() + text[1:]

def parse_title(title):
    text = " ".join(title.split())
    duration = ""
    m = DURATION_RE.search(text)
    if m:
        unit = _UNITS.get(m.group(3).lower(), m.group(3).lower())
        duration = f"{m.group(1)}-{m.group(2)} {unit}" if m.group(2) else f"{m.group(1)} {unit}"
        text = text[:m.start()] + " " + text[m.end():]
    periods, years = [], []
    for m in PERIOD_RE.finditer(text):
        raw = m.group(0).strip()
        if _MONTH_RE.fullmatch(raw) and not re.search(r"\d", raw):
            continue
        (years if raw.isdigit() else periods).append((m.start(), m.end(), raw))
    labels = [_pretty_period(raw) for _, _, raw in periods]
    if years:
        year = years[0][2]
        labels = [f"{l} {year}" if l != "ASAP" and not re.search(r"\d", l) else l for l in labels] or [year]
    period = " / ".join(dict.fromkeys(labels))
    for start, end, _ in sorted(periods + years, reverse=True):
        text = text[:start] + " " + text[end:]
    text = GENDER_RE.sub(" ", text)
    text = re.sub(rf"(?i)\(\s*(?:{_MONTH_OR_SEASON})\.?\s*(?:to|à|-|–)?\s*\)", " ", text)     # « (July to ) »
    text = re.sub(r"\s[-–|]\s+(?=—)", " ", text)                                            # « EMEA - — Maison »
    text = re.sub(r"(?i)[(\[]\s*(?:start(?:ing)?(?: date)?|d[ée]but|d[ée]marrage|à partir de|d[èe]s|from)\b[^)\]]{0,20}[)\]]", " ", text)
    text = re.sub(r"[(\[]\s*(?:20\d\d)?\s*[)\]]", " ", text)
    text = re.sub(r"\(\s*[-–,/|·]*\s*\)|\[\s*[-–,/|·]*\s*\]", " ", text)
    text = re.sub(r"\s*([-–|·,/])\s*(?=[-–|·,/]|$)", " ", text)
    text = re.sub(r"^\s*[-–|·,/:]+\s*", "", text)
    text = re.sub(r"\s+", " ", text).strip(" -–|·,/:")
    return (text or title.strip()), period, duration

# --------------------------------------------------------------------------- date de publication

_MONTH_NUM = {alias: i for i, aliases in enumerate(_MONTHS.values(), 1) for alias in aliases.split("|")}
_MONTH_NAMES = "|".join(sorted(_MONTH_NUM, key=len, reverse=True))
_RELATIVE_UNITS = [
    (r"min(?:ute)?s?|minuten?", timedelta(minutes=1)),
    (r"h|hrs?|hours?|heures?|stunden?", timedelta(hours=1)),
    (r"d|days?|jours?|j|tagen?|tage", timedelta(days=1)),
    (r"w|weeks?|semaines?|wochen?", timedelta(weeks=1)),
    (r"months?|mois|monaten?|monate", timedelta(days=30)),
]
RELATIVE_RE = re.compile(r"(\d+)\s*\+?\s*(" + "|".join(u for u, _ in _RELATIVE_UNITS) + r")\b", re.IGNORECASE)
RELATIVE_HINT_RE = re.compile(r"(?i)\b(ago|il y a|vor|posted|publi\w*|mis en ligne|ver(ö|oe)ffentlicht)\b")
TODAY_RE = re.compile(r"(?i)\b(today|aujourd.hui|heute|just posted|à l.instant)\b")
YESTERDAY_RE = re.compile(r"(?i)\b(yesterday|hier|gestern)\b")
NUMERIC_DATE_RE = re.compile(r"\b(\d{1,2})[./](\d{1,2})[./](20\d\d)\b")
DAY_MONTH_RE = re.compile(rf"(?i)\b(\d{{1,2}})(?:er|st|nd|rd|th)?\.?\s+({_MONTH_NAMES})\.?,?\s+(20\d\d)\b")
MONTH_DAY_RE = re.compile(rf"(?i)\b({_MONTH_NAMES})\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?,?\s+(20\d\d)\b")

# Workday ne donne pas la date au-delà de 30 jours : « Posted 30+ Days Ago ». Ce marqueur la remplace, sans rien inventer.
OVER_30_DAYS = "30+"
OVER_30_RE = re.compile(r"(?i)\b(?:\d+\s*\+\s*(?:days?|jours?|tagen?|tage)"
                        r"|(?:plus de|more than|over|mehr als|vor über)\s+\d+\s+(?:days?|jours?|tagen?|tage))\b")

def is_older_than_year(posted, now=None):
    """Vrai si la date de publication exacte dépasse un an. Une date absente ou approximative ne prouve rien."""
    d = parse_date(posted)
    return bool(d) and (now or utc_now()) - d > timedelta(days=rules.ANCIENNETE["jours"])

def _iso(d):
    return d.astimezone(timezone.utc).isoformat(timespec="seconds")

def _safe_date(year, month, day):
    try:
        return datetime(int(year), int(month), int(day), tzinfo=PARIS)
    except ValueError:
        return None

def posted_iso(value, now=None):
    """Date de publication ISO, OVER_30_DAYS si le site dit seulement « plus de 30 jours », ou "" si elle est inconnue."""
    now = now or utc_now()
    if value in (None, ""):
        return ""
    if isinstance(value, (int, float)):
        return _iso(datetime.fromtimestamp(value / 1000 if value > 1e11 else value, timezone.utc))
    text = " ".join(str(value).split())
    iso = re.sub(r"\s*UTC$", "+00:00", text).replace("Z", "+00:00")
    try:
        d = datetime.fromisoformat(iso)
        return _iso(d.replace(tzinfo=PARIS) if d.tzinfo is None else d)
    except ValueError:
        pass
    if TODAY_RE.search(text):
        return _iso(now)
    if YESTERDAY_RE.search(text):
        return _iso(now - timedelta(days=1))
    if OVER_30_RE.search(text) and RELATIVE_HINT_RE.search(text):
        return OVER_30_DAYS
    m = RELATIVE_RE.search(text)
    if m and RELATIVE_HINT_RE.search(text):
        unit = next(delta for pattern, delta in _RELATIVE_UNITS if re.fullmatch(pattern, m.group(2), re.IGNORECASE))
        return _iso(now - int(m.group(1)) * unit)
    candidates = []
    for m in NUMERIC_DATE_RE.finditer(text):
        a, b, year = m.groups()
        candidates += [_safe_date(year, b, a), _safe_date(year, a, b)]
    for m in DAY_MONTH_RE.finditer(text):
        candidates.append(_safe_date(m.group(3), _MONTH_NUM[m.group(2).lower()], m.group(1)))
    for m in MONTH_DAY_RE.finditer(text):
        candidates.append(_safe_date(m.group(3), _MONTH_NUM[m.group(1).lower()], m.group(2)))
    candidates = [d for d in candidates if d and d <= now + timedelta(days=1)]
    return _iso(max(candidates)) if candidates else ""

# --------------------------------------------------------------------------- déduplication

TRACKING_PARAM_RE = re.compile(r"(?i)^(utm_\w+|gh_src|trk|tracking\w*|src|source)=")

def canonical_url(url):
    p = urlparse(url.split("#")[0])
    host = p.netloc.lower().removeprefix("www.")
    path = re.sub(r"(_[A-Za-z]*\d+)-\d+$", r"\1", p.path.rstrip("/"))
    query = "&".join(sorted(q for q in p.query.split("&") if q and not TRACKING_PARAM_RE.match(q)))
    return f"{host}{path}" + (f"?{query}" if query else "")

def _norm(text):
    text = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode().lower()
    return " ".join(re.findall(r"[a-z0-9]+", text))

def _norm_city(location):
    return _norm(clean_location(location).split(",")[0])

def fingerprint(company, title, location=""):
    key = "|".join((_norm(company), _norm(GENDER_RE.sub(" ", title or "")), _norm_city(location)))
    return hashlib.sha1(key.encode("utf-8")).hexdigest()[:16]

# --------------------------------------------------------------------------- date de début du stage

TARGET_YEAR = 2027
TARGET_MONTHS = range(7, 11)                # juillet à octobre : tag « Rentrée 2027 »
TARGET, EXCLUDED, OTHER, UNKNOWN = "target", "excluded", "other", "unknown"

_MONTH_LABELS = list(_MONTHS)
_FULL_MONTHS = {
    1: "janvier january januar gennaio enero", 2: "fevrier february februar febbraio febrero", 3: "mars march marz marzo",
    4: "avril april aprile abril", 5: "mai may maggio mayo", 6: "juin june juni giugno junio",
    7: "juillet july juli luglio julio", 8: "aout august agosto", 9: "septembre september settembre septiembre",
    10: "octobre october oktober ottobre octubre", 11: "novembre november noviembre",
    12: "decembre december dezember dicembre diciembre"}
_ABBR_MONTHS = {1: "janv jan", 2: "fevr fev feb", 3: "mar", 4: "avr apr", 6: "jun", 7: "juil jul", 8: "aug",
                9: "sept sep", 10: "oct okt", 11: "nov", 12: "dec dez"}
_MONTH_OF = {w: n for table in (_FULL_MONTHS, _ABBR_MONTHS) for n, words in table.items() for w in words.split()}
# Mots qui ne désignent un mois que s'ils sont accompagnés d'une année (ou reliés à un autre mois daté)
_NEEDS_YEAR = {w for words in _ABBR_MONTHS.values() for w in words.split()} | {"may"}
_SEASON_OF = {"printemps": "Printemps", "spring": "Printemps", "ete": "Été", "summer": "Été",
              "automne": "Automne", "fall": "Automne", "autumn": "Automne", "hiver": "Hiver", "winter": "Hiver"}
_WORD_ALT = "|".join(sorted(_MONTH_OF, key=len, reverse=True))
_SEASON_ALT = "|".join(_SEASON_OF)
_Y = r"20[2-3]\d"
_INTERN = r"(?:internships?|interns?|stages?|stagiaires?|trainees?|placements?|semester)"
START_TOKEN_RE = re.compile(
    rf"\b(?P<asap>asap|as soon as possible|des que possible|immediate start|immediate(?:ment)?|immediat|immediately|sofort)\b"
    rf"|\b(?P<month>{_WORD_ALT})\b(?!\.?\s*(?:19|20[01])\d)\.?(?:\s*(?P<my>{_Y})\b|\s*'?(?P<my2>2[5-9])\b(?!\s*(?:mois|month|h\b|%)))?"
    rf"|\b(?P<numm>0?[1-9]|1[0-2])/(?P<numy>{_Y})\b"
    rf"|\b(?P<isoy>{_Y})-(?P<isom>0[1-9]|1[0-2])\b"
    rf"|\b(?P<sy0>{_Y})\s+(?P<season0>{_SEASON_ALT})\b"
    rf"|\b(?P<season>{_SEASON_ALT})\b(?:\s*(?P<sy>{_Y})\b|(?=\s+{_INTERN}\b))"
    rf"|\b(?:stages?|internships?)\s+(?:d['’ ]|de |du |of )?\s*(?P<season1>printemps|ete|automne|hiver)\b(?:\s*(?P<sy1>{_Y})\b)?"
    rf"|\b(?P<rentree>rentree)\b(?:\s+(?:scolaire|universitaire))?(?!\s+(?:de |d['’ ]?)?(?:{_WORD_ALT})\b)(?:\s*(?P<ry>{_Y})\b)?"
    rf"|\b(?P<half>second semestre|deuxieme semestre|2(?:e|eme|nd|nde) semestre|semestre 2|semester 2|second semester|second half|2nd half)"
    rf"\b(?:\s+(?:of\s+|de\s+)?(?P<hy>{_Y})\b)?"
    rf"|\b(?P<first>premier semestre|1(?:er|st) (?:semestre|semester|half)|(?:semestre|semester) 1|first half)\b(?:\s+(?:of\s+|de\s+)?(?P<fy>{_Y})\b)?"
    rf"|\b(?P<part>[qt][1-4]|[hs][12])\s*[-/]?\s*(?P<py>{_Y})\b"
    rf"|\b(?P<py0>{_Y})\s*[-/]?\s*(?P<part0>[qt][1-4]|[hs][12])\b")
_RANGE_LINK_RE = re.compile(r"^\s*(?:-|–|—|a|au|to|until|till|through|jusqu['’ ]?(?:a|en|au)?|bis)\s*(?:fin |debut |mi-?|end of )?$")
_ALT_LINK_RE = re.compile(r"^\s*(?:/|,|&|\+|\||ou|or|et|and|et/ou)\s*(?:de |en |a partir de |fin |debut |mi-?|(?:late|early) )?$")
_PART_MONTHS = {"q1": 1, "q2": 4, "q3": 7, "q4": 10, "t1": 1, "t2": 4, "t3": 7, "t4": 10, "s1": 1, "h1": 1, "s2": 7, "h2": 7}
# Dans une description, une date ne compte que juste après une formule de début de stage
START_CUE_RE = re.compile(
    r"\b(?:a partir d[eu']|a compter d[eu']|date de (?:debut|demarrage|prise de poste|prise de fonctions?)|debut|demarrage"
    r"|prise de (?:poste|fonctions?)|disponib\w+|(?:poste |stage )?a pourvoir|commenc\w+|starting|starts?|start date"
    r"|beginning|begins?|commencing|available (?:from|as of)|availability|pour la|a la"
    rf"|des(?=\s+(?:que possible|(?:le |la |l'|mi-?|debut |fin )*(?:{_WORD_ALT}|rentree|1er|\d))))\b")
_CUE_WINDOW = 55

def _fold(text):
    text = unicodedata.normalize("NFKD", (text or "").replace("’", "'"))
    return " ".join("".join(c for c in text if not unicodedata.combining(c)).lower().split())

def _infer_year(month, ref):
    """Année la plus proche pour un mois cité sans année, à partir de la date de publication."""
    return ref.year if month >= ref.month - 1 else ref.year + 1

def _start_mentions(text, ref, in_description=False):
    """Débuts possibles cités dans un texte normalisé : liste de {label, month, year, dated}."""
    found = []
    for m in START_TOKEN_RE.finditer(text):
        g = m.groupdict()
        item = {"start": m.start(), "end": m.end(), "month": None, "year": None, "name": "", "weak": False}
        if g["asap"]:
            item["name"] = "ASAP"
        elif g["month"]:
            year = g["my"] or (g["my2"] and f"20{g['my2']}")
            item.update(month=_MONTH_OF[g["month"]], year=year and int(year), word=g["month"])
            item["name"] = _MONTH_LABELS[item["month"] - 1]
        elif g["numm"] or g["isom"]:
            item.update(month=int(g["numm"] or g["isom"]), year=int(g["numy"] or g["isoy"]))
            item["name"] = _MONTH_LABELS[item["month"] - 1]
        elif g["season"] or g["season0"] or g["season1"]:
            name = _SEASON_OF[g["season"] or g["season0"] or g["season1"]]
            year = g["sy"] or g["sy0"] or g["sy1"]
            item.update(name=name, month={"Printemps": 3, "Automne": 9}.get(name), year=year and int(year),
                        weak=name in ("Été", "Hiver"))
        elif g["rentree"]:
            item.update(name="Rentrée", month=9, year=g["ry"] and int(g["ry"]))
        elif g["half"]:
            item.update(name="S2", month=7, year=g["hy"] and int(g["hy"]))
        elif g["first"]:
            item.update(name="S1", month=1, year=g["fy"] and int(g["fy"]))
        else:
            part = g["part"] or g["part0"]
            item.update(name=part.upper().replace("T", "Q"), month=_PART_MONTHS[part], year=int(g["py"] or g["py0"]))
        found.append(item)
    bare_year = re.search(rf"\b{_Y}\b", text)
    for item in found:
        if item["weak"] and not item["year"] and bare_year and not in_description:
            item["year"] = int(bare_year.group(0))       # « Summer Internship 2027 »

    # « Janvier ou Juillet 2027 » : l'année vaut pour tous les mois reliés (on remonte depuis la fin)
    links = [text[a["end"]:b["start"]] for a, b in zip(found, found[1:])]
    ranges = [bool(_RANGE_LINK_RE.match(link)) for link in links]
    alts = [bool(_ALT_LINK_RE.match(link)) for link in links]
    for i in range(len(links) - 1, -1, -1):
        a, b = found[i], found[i + 1]
        if (ranges[i] or alts[i]) and b["year"] and not a["year"] and a["month"]:
            wraps = ranges[i] and b["month"] and a["month"] > b["month"]      # « Sept. - Févr. 2027 »
            a["year"] = b["year"] - (1 if wraps else 0)
    # D'une plage « May – Jul/Aug 2027 », seul le début compte
    kept, in_range_end = [], False
    for i, item in enumerate(found):
        if i and ranges[i - 1] and found[i - 1]["name"] != "ASAP":
            in_range_end = True
        elif not (i and in_range_end and alts[i - 1]):
            in_range_end = False
        if not in_range_end:
            kept.append(item)

    out = []
    for item in kept:
        if item.get("word") in _NEEDS_YEAR and not item["year"]:
            continue
        if in_description and item["year"] and item["year"] < TARGET_YEAR - 1:
            continue                         # « fondée en janvier 2015 » n'est pas une date de stage
        out.append(item)
    return out

def _status_of(item, ref):
    if item["name"] == "ASAP":
        return EXCLUDED
    if item["weak"]:                         # été / hiver : trop vague pour trancher, sauf année passée
        return EXCLUDED if item["year"] and item["year"] < TARGET_YEAR else OTHER
    month, year = item["month"], item["year"]
    if not year:
        if month <= 6:
            return EXCLUDED
        year = _infer_year(month, ref)
    if year < TARGET_YEAR or (year == TARGET_YEAR and month <= 6):
        return EXCLUDED
    return TARGET if year == TARGET_YEAR and month in TARGET_MONTHS else OTHER

def _resolve(mentions, ref):
    if not mentions:
        return None
    statuses = [_status_of(m, ref) for m in mentions]
    firm = [s for s, m in zip(statuses, mentions) if not m["weak"]]
    # Une offre ouverte à plusieurs dates reste valable dès qu'une seule convient
    status = (TARGET if TARGET in statuses else OTHER if OTHER in (firm or statuses) else EXCLUDED)
    shown = [m for m, s in zip(mentions, statuses) if s == status][:3]
    # Une date cible sans année est, par définition, en 2027
    years = [m["year"] or (TARGET_YEAR if status == TARGET else None) for m in shown]
    labels = [f"{m['name']} {y}" if y else m["name"] for m, y in zip(shown, years)]
    return status, " / ".join(dict.fromkeys(labels))

def detect_start(title, description="", ref=None):
    """(statut, libellé) du début de stage. Le titre fait foi ; la description n'est lue qu'à défaut."""
    ref = ref or utc_now()
    result = _resolve(_start_mentions(_fold(title), ref), ref)
    if result:
        return result
    text, mentions = _fold(description), []
    for cue in START_CUE_RE.finditer(text):
        window = re.split(r"[;!?]|\.\s(?!20)", text[cue.end():cue.end() + _CUE_WINDOW])[0]
        near = _start_mentions(window, ref, in_description=True)
        if cue.group(0) in ("pour la", "a la"):
            near = [m for m in near if m["name"] == "Rentrée"]
        mentions += near[:3]
    return _resolve(mentions, ref) or (UNKNOWN, "")

_DESC_DURATION_RE = re.compile(
    r"\b(?:stages?|duree|internship|duration|contrat|mission|periode|period)\b[^.;]{0,40}?\b(\d{1,2})"
    r"(?:\s*(?:-|–|a|to|ou|or)\s*(\d{1,2}))?[\s-]*(?:mois|months?)\b"
    r"|\b(\d{1,2})(?:\s*(?:-|–|a|to|ou|or)\s*(\d{1,2}))?[\s-]*(?:mois|months?)\s+(?:de stage|internship|placement)")

def detect_duration(title, description=""):
    duration = parse_title(title)[2]
    if duration:
        return duration
    text = re.sub(r"periode d.essai[^.;]{0,40}?mois", " ", _fold(description))
    m = _DESC_DURATION_RE.search(text)
    if not m:
        return ""
    low, high = (m.group(1), m.group(2)) if m.group(1) else (m.group(3), m.group(4))
    if not 1 <= int(low) <= 24:
        return ""
    return f"{low}-{high} mois" if high else f"{low} mois"

# --------------------------------------------------------------------------- note de compatibilité
# Les critères sont dans scoring_rules.py ; ici, seulement la façon de les appliquer. Les mots sont cherchés
# dans le texte normalisé par _plain() : minuscules, sans accents ni ponctuation.

def _plain(text):
    return _norm(re.sub(r"[’‘`´·]", " ", text or ""))      # sinon « fin d’études » devient « fin detudes »

def _words(words):
    parts = (re.escape(w).replace(r"\ ", " ").replace(r"\*", r"\w*") for w in words)
    return re.compile(r"\b(?:" + "|".join(parts) + r")(?!\w)")

class _Rule:
    """Une règle « mots / sauf » de scoring_rules.py."""

    def __init__(self, rule):
        self.words = _words(rule["mots"])
        self.ignored = _words(rule["sauf"]) if rule.get("sauf") else None

    def search(self, text):
        return bool(self.words.search(self.ignored.sub(" | ", text) if self.ignored else text))

_MISSION_RES = [(m, _Rule(m)) for m in rules.MISSIONS]
_SECTOR_RES = [(s, _words(s["mots"]) if s.get("mots") else None) for s in rules.SECTEURS]
_ZONE_RES = [(key, _words(z["mots"])) for key, z in rules.ZONES.items() if z.get("mots")]
_TECH, _SHOP, _FINANCE, _OFF = (_Rule(r) for r in (rules.TECHNIQUE, rules.BOUTIQUE, rules.FINANCE, rules.HORS_CIBLE))
_END_TITLE, _END_DESC, _GAP = (_words(rules.FIN_ETUDES[k]) for k in ("titre", "description", "accepte_si"))
_LANG_RES = {name: _words(words) for name, words in rules.LANGUES["langues"].items()}
_LANG_ADS = {name: _words(words) for name, words in rules.LANGUES["titres"].items()}
_LANG_NEED, _LANG_OPTIONAL = _words(rules.LANGUES["exige"]), _words(rules.LANGUES["facultatif"])
_EN_FR = r"(?:anglais|english|francais|french)"

def zone_of(location):
    """Clé de scoring_rules.ZONES. Une ville prioritaire l'emporte quand l'offre est ouverte à plusieurs lieux."""
    text = _plain(location)
    for key, pattern in _ZONE_RES:
        if pattern.search(text):
            return key
    return location_tier(location)

def sector_of(company, sector, title=""):
    text = _plain(title)
    for rule, words in _SECTOR_RES:
        if (company in rule.get("entreprises", ()) or sector in rule.get("secteurs", ())
                or (words and sector in rule["dans"] and words.search(text))):
            return rule
    return None

def required_languages(text):
    """Langues autres que le français et l'anglais exigées par un texte, phrase par phrase."""
    found = []
    for sentence in re.split(r"[.;!?•\n]+", _fold(text)):
        sentence = _plain(sentence)
        if _LANG_OPTIONAL.search(sentence):
            continue
        for name, pattern in _LANG_RES.items():
            for m in pattern.finditer(sentence):
                near = sentence[max(0, m.start() - 45):m.end() + 45]
                either = re.search(rf"{_EN_FR} (?:ou|or) (?:\w+ )?{re.escape(m.group(0))}|{re.escape(m.group(0))} (?:ou|or) (?:\w+ )?{_EN_FR}", near)
                if name not in found and _LANG_NEED.search(near) and not either:
                    found.append(name)
    return found

def description_flags(description):
    """Ce que la note retient d'une description. Seuls ces mots-clés sont mis en mémoire, jamais le texte."""
    text = _plain(description)
    flags = []
    if _GAP.search(text):
        flags.append("cesure")
    if _END_DESC.search(text):
        flags.append("fin_etudes")
    if any(rule.get("cible") and pattern.search(text) for rule, pattern in _MISSION_RES if rule["label"] != "conseil"):
        flags.append("mission")
    return flags + [f"langue:{name}" for name in required_languages(description)]

def analysis_of(title, description="", ref=None):
    """Début, durée et mots-clés d'une offre : tout ce que la note utilise en plus du titre, du lieu et de l'entreprise."""
    status, start = detect_start(title, description, ref)
    return {"status": status, "start": start, "duration": detect_duration(title, description), "flags": description_flags(description)}

def _months(duration):
    """(min, max) en mois d'un libellé de detect_duration : « 4-6 mois », « 12 semaines »."""
    numbers = [int(n) for n in re.findall(r"\d+", duration or "")]
    if not numbers:
        return None
    if "semaine" in duration:
        numbers = [n / 4 for n in numbers]
    return min(numbers), max(numbers)

def rate_offer(title, location="", company="", sector="", analysis=None, posted=""):
    """Note d'une offre selon scoring_rules.py, sans réseau ni IA. `posted` : date de publication, si elle est connue.

    Renvoie {base, points, eliminated, reasons}. `base` ne compte pas le bonus de rentrée, ajouté par final_score ;
    `points` est le total non plafonné, qui départage les ex æquo ; `reasons` est public (libellés neutres).
    """
    analysis = analysis or {}
    flags = analysis.get("flags") or []
    # "Titre — Maison" (LVMH) : le nom de la maison ("Christian Dior Couture") n'est pas le métier
    job_title = GENDER_RE.sub(" ", title.split(" — ")[0])
    text = _plain(job_title)
    zone, sector_rule = zone_of(location), sector_of(company, sector, title)
    sector_id = sector_rule["id"] if sector_rule else ""
    plus, minus, out = [], [], []
    points = rules.BASE + rules.ZONES[zone]["points"]
    if zone == "france":
        out.append(rules.ZONES[zone]["label"])
    elif zone:
        plus.append(rules.ZONES[zone]["label"])

    status, start = analysis.get("status"), (analysis.get("start") or "").lower()
    if status == TARGET:
        plus.append(start or "rentrée 2027")
        if "septembre" in start:
            points += rules.BONUS_SEPTEMBRE
    elif status == OTHER:
        minus.append(f"début : {start}" if start else "début hors période")
        points += rules.MALUS_AUTRE_DATE

    if sector_rule:
        plus.append(sector_rule["label"])
        points += sector_rule["points"]

    best = None
    for rule, pattern in _MISSION_RES:
        if pattern.search(text):
            value = rules.POINTS_CONSEIL_STRATEGIE if rule["label"] == "conseil" and sector_id == "strategie" else rule["points"]
            if best is None or value > best[1]:
                best = (rule, value)
    target_mission = bool(best and best[0].get("cible"))
    if _FINANCE.search(text) and not target_mission:
        if sector_id in rules.FINANCE["secteurs_acceptes"] and zone in rules.FINANCE["zones_acceptees"]:
            best = (rules.FINANCE, rules.FINANCE["points_exception"])
            plus.append(rules.FINANCE["label_exception"])
        else:
            out.append(rules.FINANCE["label"])
    elif best:
        plus.append(best[0]["label"])
    if best:
        points += best[1]
    elif "mission" in flags:
        points += rules.POINTS_MISSION_DESCRIPTION
    if _OFF.search(text):
        minus.append(rules.HORS_CIBLE["label"])
        points += rules.HORS_CIBLE["points"]

    gap = "cesure" in flags or _GAP.search(text)
    if not gap and (_END_TITLE.search(text) or "fin_etudes" in flags):
        out.append(rules.FIN_ETUDES["label"])
    if gap:
        plus.append("césure")
        points += rules.BONUS_CESURE
    if VIE_RE.search(job_title):
        plus.append("VIE")
        points += rules.BONUS_VIE
    months = _months(analysis.get("duration"))
    if months and months[1] < rules.DUREE_MIN_MOIS:
        out.append(f"moins de {rules.DUREE_MIN_MOIS} mois")
    elif months and months[0] <= rules.DUREE_IDEALE_MOIS[1] and months[1] >= rules.DUREE_IDEALE_MOIS[0]:
        plus.append(analysis["duration"])
        points += rules.BONUS_DUREE
    if _TECH.search(text):
        out.append(rules.TECHNIQUE["label"])
    if _SHOP.search(text):
        out.append(rules.BOUTIQUE["label"])
    languages = [f[7:] for f in flags if f.startswith("langue:")] + required_languages(job_title)
    languages += [name for name, pattern in _LANG_ADS.items() if pattern.search(text)]
    if languages:
        out.append(f"{rules.LANGUES['label']} : {languages[0]}")
    if is_older_than_year(posted):
        out.append(rules.ANCIENNETE["label"])

    base = min(10.0, points)
    if out:                                  # chaque élimination de plus éloigne encore l'offre
        base = min(base, rules.PLAFOND) - 0.5 * (len(out) - 1)
    total = points + (rules.BONUS_RENTREE if status == TARGET else 0)
    return {"base": round(max(1.0, base), 1), "points": round(total, 2), "eliminated": out,
            "reasons": [f"– {r}" for r in out] + [f"+ {r}" for r in plus] + [f"– {r}" for r in minus]}

def final_score(base, start_status, eliminated=False):
    """Bonus de +1 pour un début à la rentrée 2027 ; plafond de 10, ou de 4 si l'offre est éliminée."""
    bonus = rules.BONUS_RENTREE if start_status == TARGET else 0
    return round(min(rules.PLAFOND if eliminated else 10.0, base + bonus), 1)

def final_note(rating, start_status, ai_score=None):
    """(note, source). L'IA a déjà tenu compte des dates : pas de bonus en plus. Le plafond s'applique à elle aussi."""
    if ai_score is None:
        return final_score(rating["base"], start_status, bool(rating["eliminated"])), "rules"
    if rating["eliminated"] and ai_score > rules.PLAFOND:
        return float(rules.PLAFOND), "rules"
    return round(float(ai_score), 1), "ai"
