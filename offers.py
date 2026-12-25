"""Règles métier sur les offres : filtrage, localisation, dates, score, empreintes. Aucun accès réseau."""

import hashlib
import html
import re
import unicodedata
from datetime import datetime, timedelta, timezone
from urllib.parse import unquote, urlparse
from zoneinfo import ZoneInfo

PARIS = ZoneInfo("Europe/Paris")

KEYWORDS = ["stage", "intern", "internship", "trainee", "césure", "placement"]
EXCLUDE = ["audit", "accounting", "comptabilité", "tax", "assurance"]
MATCH_CONTRACT_TYPE = False

MATCH_ONLY_KEYWORDS = ["stages", "stagiaire", "stagiaires", "interns", "internships", "cesure", "gap year",
                       "praktikum", "praktikant", "praktikantin", "stagista", "tirocinio", "prácticas"]
KEYWORD_RE = re.compile(r"\b(" + "|".join(map(re.escape, KEYWORDS + MATCH_ONLY_KEYWORDS)) + r")\b", re.IGNORECASE)
EXCLUDE_RE = re.compile(r"\b(" + "|".join(map(re.escape, EXCLUDE)) + r")", re.IGNORECASE)

# --------------------------------------------------------------------------- nettoyage du texte

def clean_location(text):
    text = " ".join(str(text or "").replace("\xa0", " ").split())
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
    "vendome", "cognac", "epernay", "ay", "saint jean de braye", "gien", "chartres", "evreux", "troyes",
]
_PLACES_RE = {tier: re.compile(r"\b(" + "|".join(map(re.escape, places)) + r")\b")
              for tier, places in (("paca", PACA_PLACES), ("france", FRANCE_PLACES))}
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
    for tier, pattern in _PLACES_RE.items():
        if pattern.search(norm):
            return tier
    return "international"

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

def _iso(d):
    return d.astimezone(timezone.utc).isoformat(timespec="seconds")

def _safe_date(year, month, day):
    try:
        return datetime(int(year), int(month), int(day), tzinfo=PARIS)
    except ValueError:
        return None

def posted_iso(value, now=None):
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
    m = _DESC_DURATION_RE.search(_fold(description))
    if not m:
        return ""
    low, high = (m.group(1), m.group(2)) if m.group(1) else (m.group(3), m.group(4))
    if not 1 <= int(low) <= 24:
        return ""
    return f"{low}-{high} mois" if high else f"{low} mois"

# --------------------------------------------------------------------------- note de compatibilité
# Note sur 10 de l'adéquation avec un profil Finance / Stratégie / Data / Gestion, calculée
# sur le titre (et, en bonus léger, sur la description quand l'API la fournit). Les motifs
# s'appliquent au texte normalisé par _norm() : minuscules, sans accents ni ponctuation.

PROFILE_DOMAINS = {
    "Finance": r"financ\w*|corporate finance|m a|fusions?|acquisitions?|invest\w*|private equity|venture capital"
               r"|banking|banque|bancaire|tresorerie|treasury|fp a|consolidation|valuation|valorisation"
               r"|asset management|gestion d actifs|credit|risks?|risques?|capital markets|marches financiers"
               r"|funds?|fundraising|fonds|controle interne|internal control|compliance|conformite",
    "Stratégie": r"strat\w*|corporate development|consult\w*|conseil|transformation|business analys\w*"
                 r"|market research|etudes? de marche|market intelligence|pricing|business plan|due diligence"
                 r"|growth|business development",
    "Data": r"data|donnees|analytics?|analyst|analyste|business intelligence|bi|power bi|sql|python"
            r"|machine learning|ai|ia|intelligence artificielle|statisti\w*|quantitati\w*|quant|insights?"
            r"|reporting|kpis?|dashboards?|tableaux? de bord",
    "Gestion": r"controle de gestion|controleur|controlling|controller|gestion|management control|performance"
               r"|budget\w*|pilotage|planning|planner|planification|operations?|project management"
               r"|chef de projet|pmo|procurement|achats?|purchasing|supply chain|business management",
}
# Intitulés qui correspondent pile au profil : bonus
PROFILE_STRONG = (r"m a|private equity|corporate finance|fp a|controle de gestion|controleur de gestion|strateg\w*"
                  r"|strategy|corporate development|data analyst|data scientist|business analyst|investment banking"
                  r"|transaction services|due diligence|pricing|revenue management|financial analyst"
                  r"|analyste financier")
# Métiers éloignés du profil : malus
OFF_PROFILE = (r"design\w*|graphi\w*|stylis\w*|boutique|retail|store|vente|vendeu\w*|sales associate"
               r"|client advisor|conseillere? de vente|visual merchandis\w*|atelier|couture|artisan\w*|craft\w*"
               r"|communication|relations presse|press|pr|public relations|social media|influence\w*|events?"
               r"|evenement\w*|rh|hr|human resources|ressources humaines|talent acquisition|recrut\w*|recruit\w*"
               r"|juridique|legal|juriste|droit|(?<!data )engineer\w*|ingenieur\w*|mecani\w*|aero\w*"
               r"|electroni\w*|electrotech\w*|it support|helpdesk|logisti\w*|warehouse|entrepot|cuisine"
               r"|culinary|conferencier\w*|photo\w*|video\w*|content|contenu|seo|textile")
_DOMAIN_RES = {name: re.compile(rf"\b(?:{p})\b") for name, p in PROFILE_DOMAINS.items()}
_STRONG_RE = re.compile(rf"\b(?:{PROFILE_STRONG})\b")
_OFF_RE = re.compile(rf"\b(?:{OFF_PROFILE})\b")
PROFILE_SECTORS = {"Conseil", "Big 4", "Institutions"}  # un stage y est presque toujours stratégie / finance

def score_offer(title, description="", sector=""):
    """Note sur 10, arrondie au demi-point.
    Base 3 · +3.5 pour le premier domaine du profil reconnu dans le titre, +1.5 par domaine en plus ·
    +1 intitulé phare (M&A, contrôle de gestion, data analyst...) · +1 secteur conseil / Big 4 /
    institutions · +0.5 par domaine que seule la description évoque (max +1) · malus métier éloigné
    (-3 sans domaine du profil, -1.5 sinon)."""
    # "Titre — Maison" (LVMH) : le nom de la maison ("Christian Dior Couture") n'est pas le métier
    text = _norm(GENDER_RE.sub(" ", title.split(" — ")[0]))
    desc = _norm(description)
    domains = [name for name, pattern in _DOMAIN_RES.items() if pattern.search(text)]
    score = 3.0 + (3.5 + 1.5 * (len(domains) - 1) if domains else 0)
    if _STRONG_RE.search(text):
        score += 1
    if sector in PROFILE_SECTORS:
        score += 1
    if desc:
        score += min(1.0, 0.5 * sum(1 for name, p in _DOMAIN_RES.items() if name not in domains and p.search(desc)))
    if _OFF_RE.search(text):
        score -= 1.5 if domains else 3
    return max(1.0, min(10.0, round(score * 2) / 2))

START_BONUS = 1

def final_score(base, start_status):
    """Bonus de +1 pour un début de stage à la rentrée 2027, plafonné à 10."""
    return min(10.0, base + (START_BONUS if start_status == TARGET else 0))
