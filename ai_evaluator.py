import os
import json
import time

# Modèle Flash stable le plus récent ; surchargeable via la variable GEMINI_MODEL
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.8-flash")

# Nouveaux essais sur les erreurs passagères : quota dépassé (429) ou serveur surchargé (5xx)
MAX_ATTEMPTS = 3
RETRY_DELAYS_S = [10, 30]
RETRY_STATUS_CODES = {429, 500, 502, 503, 504}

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

def _as_text(value):
    # Le modèle renvoie parfois les bullet points sous forme de liste plutôt que de chaîne
    if isinstance(value, list):
        return "\n".join(f"• {str(v).strip().lstrip('•-* ')}" for v in value if str(v).strip())
    return str(value or "").strip()

def evaluate_job_with_gemini(job_title, company, location, full_job_description):
    """Note et candidature rédigée par Gemini, ou None si l'IA n'a pas pu répondre."""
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

    ## DEALBREAKERS → Note plafonnée à 4/10 MAX (élimination directe)
    - Localisation : France hors région PACA (y compris Paris).
    - Contrat/Calendrier : CDI, CDD, alternance pure, apprentissage, emploi junior. Stage de moins de 4 mois, ou stage réservé aux fins d'études (convention de fin d'études obligatoire). Démarrage avant juillet 2027, ou après fin 2027.
    - Missions : Saisie de données, administratif pur, assistanat, back-office, support client, call center, télévente, audit financier légal, comptabilité, contrôle de gestion opérationnel. Postes 100% techniques (dev, data engineer). Missions vagues ("aide ponctuelle").
    - Prérequis : Langue autre que FR/EN exigée courant. Diplôme ingénieur ou M2 validé exigé.
    - Secteurs : Hard discount, grande distribution (opérationnel), assurance/banque de détail en agence, recrutement/intérim.

    ## NEUTRE → 5 à 7/10
    - Conseil en management/organisation sans dimension stratégie. Business developer dans secteur sans intérêt. Finance d'entreprise (M&A, corporate) hors secteur coup de cœur.

    ## COUPS DE CŒUR → Boost vers 8–10/10
    - Localisation : Région PACA (Marseille, Aix, Nice, Toulon) → boost max. International (Singapour, Londres, NY, Genève, Dubai, Hong Kong) → boost.
    - Missions (+++) : Conseil en stratégie (due diligence, market entry, plan strat, transformation), Stratégie corporate / Business Dev interne. Contact client/COMEX/CEO office. Projets internationaux. Création de business plans/modélisation.
    - Entreprises (+++) : Cabinets stratégie (MBB, Roland Berger, etc.) et Big 4 (EY-Parthenon, PwC Strategy&...). Horlogerie de luxe (Rolex, AP, Patek, Richemont, LVMH Watches) → boost max, y compris sur un poste Finance. Luxe (LVMH, Kering, Chanel...). Auto premium (Porsche, Ferrari). F1, football.
    - Format (+) : Stage 4-6 mois, VIE court, ouvert aux césures, démarrage septembre 2027.

    RÈGLES DE SCORING IMPORTANTES :
    - Un seul dealbreaker → note max 4/10. (Exception : missions Finance chez Horlogerie/Luxe International NE SONT PAS un dealbreaker).
    - Note ≥ 8 si au moins 2 critères forts réunis.

    ## PROFIL DU CANDIDAT (Pour la rédaction)
    {candidate_profile()}

    INSTRUCTIONS DE RÉPONSE :
    1. Note l'offre strictement selon les règles de scoring.
    2. SI LA NOTE EST >= 8 :
       - Rédige "lettre_motivation" : une lettre de motivation percutante, qui répond au besoin de l'entreprise en piochant dans le profil du candidat. Le ton doit s'adapter à la culture de l'entreprise (formel/structuré pour Conseil/Big4, exclusif/passionné pour Luxe/Horlogerie, orienté performance/équipe pour Sport/F1). Rédige dans la langue de l'annonce.
       - Rédige "conseils_cv" : 3 bullet points ultra-concis indiquant quelles expériences du profil mettre en haut du CV.
    3. SI LA NOTE EST < 8 : laisse "lettre_motivation" et "conseils_cv" vides (chaînes vides).

    Renvoie UNIQUEMENT un objet JSON valide avec cette structure exacte :
    {{
        "score": <entier entre 0 et 10>,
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
            clean_response = response.text.replace('```json', '').replace('```', '').strip()
            result = json.loads(clean_response)

            score = max(0, min(10, int(result.get("score", 0))))
            pass_filter = score >= 8

            return {
                "score": score,
                "justification": result.get("justification", "Pas de justification fournie."),
                "pass_filter": pass_filter,
                # Ne garde la candidature que pour les offres retenues, même si le modèle en a rédigé une
                "lettre_motivation": _as_text(result.get("lettre_motivation")) if pass_filter else "",
                "conseils_cv": _as_text(result.get("conseils_cv")) if pass_filter else "",
            }

        except Exception as e:
            last_error = e
            # Seules les erreurs passagères (quota, surcharge, réponse illisible) méritent un nouvel essai
            transient = isinstance(e, json.JSONDecodeError) or (
                isinstance(e, errors.APIError) and e.code in RETRY_STATUS_CODES)
            if not transient or attempt == MAX_ATTEMPTS:
                break
            delay = RETRY_DELAYS_S[attempt - 1]
            print(f"⏳ Gemini indisponible ({e.__class__.__name__}), nouvel essai {attempt + 1}/{MAX_ATTEMPTS} dans {delay}s...")
            time.sleep(delay)

    # Type et code seulement : les journaux GitHub Actions d'un dépôt public sont lisibles par tous
    print(f"⚠️ Erreur lors de l'évaluation avec Gemini : {type(last_error).__name__} {getattr(last_error, 'code', '') or ''}".rstrip())
    return None
