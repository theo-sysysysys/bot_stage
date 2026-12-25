import os
import json
import re
import time

from scoring_rules import ai_criteria
from site_export import public_summary

# Modèle Flash stable le plus récent ; surchargeable via la variable GEMINI_MODEL
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.8-flash")

# Nouveaux essais sur les erreurs passagères : quota dépassé (429) ou serveur surchargé (5xx)
MAX_ATTEMPTS = 3
RETRY_DELAYS_S = [10, 30]
RETRY_STATUS_CODES = {429, 500, 502, 503, 504}
MAX_RETRY_DELAY_S = 90          # si l'API demande d'attendre plus, on reprendra au prochain passage
# Clé refusée, modèle inconnu... : aucune autre offre ne passerait
BLOCKING_STATUS_CODES = {401, 403, 404}

_client = None

# Utilisé quand CANDIDATE_PROFILE n'est pas définie (en local, en test). Ce dépôt est public : aucune donnée personnelle ici.
GENERIC_PROFILE = (
    "Étudiant à la recherche d'un stage. Aucun parcours détaillé n'est fourni : "
    "n'invente ni nom, ni école, ni expérience, et laisse des crochets à compléter dans la lettre.")

def candidate_profile():
    """Profil du candidat, lu dans la variable d'environnement CANDIDATE_PROFILE (secret GitHub)."""
    return os.environ.get("CANDIDATE_PROFILE", "").strip() or GENERIC_PROFILE

def _get_client(api_key):
    # Import paresseux : le récap et le bilan hebdo (sans appel IA) tournent même sans google-genai installé
    global _client
    if _client is None:
        from google import genai
        _client = genai.Client(api_key=api_key)
    return _client

class GeminiUnavailable(Exception):
    """Gemini ne répondra plus pendant ce passage (quota du jour, clé, modèle) : inutile d'essayer d'autres offres."""

def _find(node, key):
    """Toutes les valeurs de `key` dans une réponse JSON imbriquée."""
    if isinstance(node, dict):
        return ([node[key]] if key in node else []) + [v for child in node.values() for v in _find(child, key)]
    if isinstance(node, list):
        return [v for child in node for v in _find(child, key)]
    return []

def _redact(text):
    """Les journaux GitHub Actions d'un dépôt public sont lisibles par tous : ni clé, ni profil."""
    for name in ("GEMINI_API_KEY", "GOOGLE_API_KEY"):
        key = os.environ.get(name, "").strip()
        if key:
            text = text.replace(key, "***")
    text = re.sub(r"AIza[\w-]{10,}|(?<=key=)[^\s&\"']+", "***", text)
    # Comparaison sans ponctuation ni casse : un extrait du profil peut être échappé ou coupé
    letters = lambda t: "".join(c for c in t.lower() if c.isalnum())
    profile, message = letters(os.environ.get("CANDIDATE_PROFILE", "")), letters(text)
    if profile and (profile in message or any(profile[i:i + 10] in message for i in range(len(profile) - 9))):
        return "(message masqué : il cite le profil)"
    return text

def quota_info(error):
    """(quota journalier épuisé ?, « identifiant (limite N) », délai demandé en secondes) d'une erreur 429."""
    details = getattr(error, "details", None)
    violations = [v for group in _find(details, "violations") if isinstance(group, list) for v in group if isinstance(v, dict)]
    names = [f"{v.get('quotaId', '?')} (limite {v.get('quotaValue', '?')})" for v in violations]
    delays = [float(m.group(1)) for d in _find(details, "retryDelay") if (m := re.match(r"([\d.]+)s", str(d)))]
    # Une limite à 0 : ce modèle n'est pas ouvert à l'offre gratuite
    daily = bool(re.search(r"(?i)per ?day|limit: 0\b|limite 0\)", f"{names} {getattr(error, 'message', '')}"))
    return daily, ", ".join(names), max(delays, default=0)

def describe_error(error):
    """Cause courte et exploitable : type, code HTTP, statut de l'API, quota touché, modèle, début du message."""
    code, status = getattr(error, "code", None), getattr(error, "status", None)
    head = " ".join(str(p) for p in (type(error).__name__, code and f"HTTP {code}", status) if p)
    quota = quota_info(error)[1] if code == 429 else ""
    message = _redact(" ".join(str(getattr(error, "message", None) or error).split()))
    return f"{head} · modèle {GEMINI_MODEL}" + (f" · quota {quota}" if quota else "") + f" · {message[:200].rstrip('. ')}"

def _as_text(value):
    # Le modèle renvoie parfois les bullet points sous forme de liste plutôt que de chaîne
    if isinstance(value, list):
        return "\n".join(f"• {str(v).strip().lstrip('•-* ')}" for v in value if str(v).strip())
    return str(value or "").strip()

def _words(text):
    return re.findall(r"\w+", text or "")

def role_summary(text, offer_text):
    """Résumé public du poste, ou "" au moindre doute : le site est public et le modèle a lu le profil du candidat.

    Refusé s'il cite un nom propre ou un nombre du profil absent de l'annonce, ou quatre mots de suite du profil.
    """
    summary, profile = public_summary(text), os.environ.get("CANDIDATE_PROFILE", "")
    if not summary or not profile.strip():
        return summary
    offer = {w.lower() for w in _words(offer_text)}
    words, known = _words(profile), set(_words(profile))
    proper = {w.lower() for w in words if len(w) > 1 and (w.isdigit() or w[0].isupper() and w.lower() not in known)} - offer
    said = [w.lower() for w in _words(summary)]
    runs = lambda ws: {tuple(ws[i:i + 4]) for i in range(len(ws) - 3)}
    copied = runs([w.lower() for w in words]) & runs(said) - runs([w.lower() for w in _words(offer_text)])
    return "" if proper & set(said) or copied else summary

def evaluate_job_with_gemini(job_title, company, location, full_job_description):
    """Note et candidature rédigée par Gemini, ou None si cette offre n'a pas pu être notée.

    Lève GeminiUnavailable quand plus aucune offre ne passerait (quota du jour épuisé, clé refusée, modèle inconnu).
    """
    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key:
        return None                          # sans IA, le bot garde sa note par mots-clés

    prompt = f"""
    Tu es un recruteur expert ET un coach carrière chargé de filtrer des offres de stage pour un candidat, et de préparer ses candidatures.

    Voici les informations de l'offre à analyser :
    - Titre : {job_title}
    - Entreprise : {company}
    - Lieu : {location}
    - Description complète :
    {full_job_description}

    Voici les CRITÈRES DE FILTRAGE du candidat :

    {ai_criteria()}

    ## PROFIL DU CANDIDAT (Pour la rédaction)
    {candidate_profile()}

    INSTRUCTIONS DE RÉPONSE :
    1. Note l'offre strictement selon les règles de scoring.
    2. SI LA NOTE EST >= 8 :
       - Rédige "lettre_motivation" : une lettre de motivation percutante, qui répond au besoin de l'entreprise en piochant dans le profil du candidat. Le ton doit s'adapter à la culture de l'entreprise (formel/structuré pour Conseil/Big4, exclusif/passionné pour Luxe/Horlogerie, orienté performance/équipe pour Sport/F1). Rédige dans la langue de l'annonce.
       - Rédige "conseils_cv" : 3 bullet points ultra-concis indiquant quelles expériences du profil mettre en haut du CV.
    3. SI LA NOTE EST < 8 : laisse "lettre_motivation" et "conseils_cv" vides (chaînes vides).
    4. Dans tous les cas, rédige "resume_poste" : 1 à 2 phrases courtes en français, 160 caractères au maximum, qui décrivent uniquement les missions du poste d'après la description. Ce texte est PUBLIC : reste neutre et factuel, ne parle ni du candidat, ni de son profil, ni de son adéquation, ni de la note, et ne t'adresse à personne.

    Renvoie UNIQUEMENT un objet JSON valide avec cette structure exacte :
    {{
        "score": <nombre entre 0 et 10, avec une décimale>,
        "resume_poste": "<1 à 2 phrases, 160 caractères max>",
        "justification": "<2-3 lignes max>",
        "lettre_motivation": "<string ou vide>",
        "conseils_cv": "<string ou vide>"
    }}
    """

    from google.genai import errors, types
    last_error = None
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            response = _get_client(api_key).models.generate_content(
                model=GEMINI_MODEL,
                contents=prompt,
                config=types.GenerateContentConfig(response_mime_type="application/json"),
            )
            if not response.text:
                raise ValueError("réponse vide de Gemini")
            clean_response = response.text.replace('```json', '').replace('```', '').strip()
            result = json.loads(clean_response)

            if result.get("score") is None:
                raise ValueError("réponse de Gemini sans note")
            score = round(max(0.0, min(10.0, float(str(result["score"]).replace(",", ".")))), 1)
            pass_filter = score >= 8

            return {
                "score": score,
                "justification": result.get("justification", "Pas de justification fournie."),
                "pass_filter": pass_filter,
                "resume_poste": role_summary(result.get("resume_poste"), f"{job_title} {company} {location} {full_job_description}"),
                # Ne garde la candidature que pour les offres retenues, même si le modèle en a rédigé une
                "lettre_motivation": _as_text(result.get("lettre_motivation")) if pass_filter else "",
                "conseils_cv": _as_text(result.get("conseils_cv")) if pass_filter else "",
            }

        except Exception as e:
            last_error = e
            code = getattr(e, "code", None)
            daily, _, asked = quota_info(e) if code == 429 else (False, "", 0)
            if daily or code in BLOCKING_STATUS_CODES or "API_KEY_INVALID" in str(e):
                raise GeminiUnavailable(describe_error(e)) from None
            # Seules les erreurs passagères (limite par minute, surcharge, réponse illisible) méritent un nouvel essai
            transient = isinstance(e, json.JSONDecodeError) or (isinstance(e, errors.APIError) and code in RETRY_STATUS_CODES)
            if not transient or attempt == MAX_ATTEMPTS or asked > MAX_RETRY_DELAY_S:
                break
            delay = max(RETRY_DELAYS_S[attempt - 1], asked)
            print(f"⏳ Gemini : {describe_error(e)}. Essai {attempt + 1}/{MAX_ATTEMPTS} dans {delay:.0f} s")
            time.sleep(delay)

    if getattr(last_error, "code", None) == 429:
        raise GeminiUnavailable(describe_error(last_error))
    print(f"⚠️ Offre non notée par Gemini : {describe_error(last_error)}")
    return None
