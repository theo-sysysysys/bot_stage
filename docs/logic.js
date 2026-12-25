'use strict';
// Logique du site sans affichage ni réseau, testée par test_ui_logic.test.js (node --test).

const Radar = (() => {
  const FOR_YOU_MAX = 25;
  const FOR_YOU_PER_COMPANY = 5;
  const FOR_YOU_ABOVE = 4;             // au-dessus de la note plafond des offres éliminées
  const DAY = 864e5;
  const TABS = ['foryou', 'offers', 'favorite', 'applied', 'hidden', 'health'];

  // ---------------------------------------------------------------- recherche par mots entiers

  const fold = s => String(s ?? '').normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase().replace(/œ/g, 'oe').replace(/æ/g, 'ae');

  /** Suite de mots entourée d'espaces : « L'Oréal — M&A » devient " l oreal m&a ". */
  function words(text) {
    const t = fold(text)
      .replace(/\b(?:[a-z]\.){2,}[a-z]?(?![a-z])/g, m => m.replace(/\./g, ''))                    // V.I.E. → vie
      .replace(/(?<![a-z0-9])([a-z]{1,2}) ?& ?([a-z]{1,2})(?![a-z0-9])/g, '$1&$2');               // M & A → m&a
    const found = t.match(/(?<![a-z0-9])[a-z0-9]{1,2}(?:&[a-z0-9]{1,2})+(?![a-z0-9])|[a-z]\+\+|[\p{L}\p{N}]+/gu) || [];
    return ` ${found.join(' ')} `;
  }

  /** Vrai si chaque mot cherché existe en entier. Un mot composé (« aix-en-provence », « l'occitane ») garde son ordre. */
  function matches(indexed, query) {
    const joined = fold(query).replace(/(?<![a-z0-9])([a-z]{1,2}) & ([a-z]{1,2})(?![a-z0-9])/g, '$1&$2');
    return joined.split(/\s+/).map(words).every(w => !w.trim() || indexed.includes(w));
  }

  const jobText = j => words([j.title, j.company, j.sector, j.location, (j.countries || []).join(' '), j.zone].join(' | '));
  const placeText = j => words([j.location, (j.countries || []).join(' '), j.zone === 'PACA' ? 'PACA' : ''].join(' | '));

  // ---------------------------------------------------------------- filtres

  const DEFAULT_FILTERS = {
    q: '', zone: '', period: '', score: 0, sector: '', place: '', duration: '', company: '', noEnd: false, fresh: false, sort: 'score',
  };
  // Nom dans l'adresse, et valeurs acceptées (une adresse partagée peut contenir n'importe quoi)
  const URL_NAMES = {
    q: 'q', zone: 'zone', period: 'periode', score: 'score', sector: 'secteur', place: 'lieu', duration: 'duree', company: 'entreprise',
    noEnd: 'sans_fin_etudes', fresh: 'nouvelles', sort: 'tri',
  };
  const ALLOWED = {
    zone: ['', 'PACA', 'France', 'International'], period: ['', 'target'], score: [0, 7, 8, 9],
    duration: ['', 'short', 'ideal', 'long', 'unknown'], sort: ['score', 'recent'],
  };

  function toQuery(tab, filters) {
    const p = new URLSearchParams();
    if (tab !== 'foryou') p.set('vue', tab);
    for (const [key, name] of Object.entries(URL_NAMES)) {
      if (filters[key] !== DEFAULT_FILTERS[key]) p.set(name, filters[key] === true ? '1' : String(filters[key]));
    }
    return p.toString();
  }

  function fromQuery(query) {
    const p = new URLSearchParams(query);
    const filters = { ...DEFAULT_FILTERS };
    for (const [key, name] of Object.entries(URL_NAMES)) {
      if (!p.has(name)) continue;
      const raw = p.get(name).slice(0, 120);
      const value = typeof DEFAULT_FILTERS[key] === 'boolean' ? raw === '1' : key === 'score' ? Number(raw) : raw;
      if (!ALLOWED[key] || ALLOWED[key].includes(value)) filters[key] = value;
    }
    return { tab: TABS.includes(p.get('vue')) ? p.get('vue') : 'foryou', filters };
  }

  /** Nombre de filtres du panneau repliable : ni la recherche, toujours visible, ni le tri. */
  const activeFilters = f => Object.keys(DEFAULT_FILTERS).filter(k => k !== 'q' && k !== 'sort' && f[k] !== DEFAULT_FILTERS[k]).length;

  /** « 4-6 mois », « 12 semaines » → 'short' (< 4 mois), 'ideal' (compatible avec 4 à 6 mois), 'long' (> 6 mois) ou 'unknown'. */
  function durationKind(duration) {
    let n = (String(duration ?? '').match(/\d+/g) || []).map(Number);
    if (!n.length) return 'unknown';
    if (/semaine/.test(duration)) n = n.map(x => x / 4);
    return Math.max(...n) < 4 ? 'short' : Math.min(...n) > 6 ? 'long' : 'ideal';
  }

  const isFresh = (j, now = Date.now()) => Boolean(j.fresh_at) && now - Date.parse(j.fresh_at) < 2 * DAY;

  function passes(j, f, now) {
    return (!f.zone || j.zone === f.zone) && (!f.period || j.rentree_2027) && (!f.fresh || isFresh(j, now)) && j.score >= f.score
      && (!f.sector || j.sector === f.sector) && (!f.company || j.company === f.company)
      && (!f.duration || durationKind(j.duration) === f.duration) && (!f.noEnd || !j.end_of_studies_only)
      && (!f.place || matches(j._place ?? placeText(j), f.place)) && (!f.q || matches(j._text ?? jobText(j), f.q));
  }

  // « Plus de 30 jours » : date inconnue, au plus tard 30 jours avant la découverte
  const date = j => (Date.parse(j.fresh_at || j.first_seen) || 0) - (j.published_approx ? 30 * DAY : 0);
  // À score égal : total de points non plafonné, puis rentrée 2027, puis PACA, puis les plus récentes
  const byScore = (a, b) => b.score - a.score || (b.score_points || 0) - (a.score_points || 0) || b.rentree_2027 - a.rentree_2027
    || (b.zone === 'PACA') - (a.zone === 'PACA') || date(b) - date(a);
  const byDate = (a, b) => date(b) - date(a) || b.score - a.score;

  const isHidden = (j, tracking, companies) => Boolean(tracking[j.id]?.hidden || Object.hasOwn(companies, j.company));

  /** Les mieux classées, sans qu'une entreprise prenne toute la place : les suivantes complètent la liste. */
  function forYouList(sorted) {
    const taken = new Map();
    return sorted.filter(j => {
      const n = (taken.get(j.company) || 0) + 1;
      taken.set(j.company, n);
      return n <= FOR_YOU_PER_COMPANY;
    }).slice(0, FOR_YOU_MAX);
  }

  /** Offres d'un onglet « Pour toi » ou « Toutes les offres » : {list, total}, total avant les limites de « Pour toi ». */
  function select(jobs, { tab, filters, tracking = {}, companies = {}, now = Date.now() }) {
    const forYou = tab === 'foryou';
    const list = jobs.filter(j => !isHidden(j, tracking, companies) && (!forYou || j.score > FOR_YOU_ABOVE) && passes(j, filters, now))
      .sort(!forYou && filters.sort === 'recent' ? byDate : byScore);
    return { list: forYou ? forYouList(list) : list, total: list.length };
  }

  // ---------------------------------------------------------------- suivi : favoris, candidatures, masquage

  /** Bascule une marque. Renvoie {tracking, undo} sans modifier l'objet reçu ; undo(actuel) ne touche que cette offre. */
  function toggleMark(tracking, job, what, now = new Date()) {
    const before = tracking[job.id];
    const entry = { ...before };
    if (entry[what]) delete entry[what]; else entry[what] = now.toISOString();
    const next = { ...tracking };
    if (entry.favorite || entry.applied || entry.hidden) {
      const { _text, _place, ...copy } = job;                      // la copie garde l'offre visible après son retrait
      next[job.id] = { ...entry, job: copy };
    } else {
      delete next[job.id];
    }
    return { tracking: next, undo: current => restore(current, job.id, before) };
  }

  function toggleCompany(companies, name, now = new Date()) {
    const before = Object.hasOwn(companies, name) ? companies[name] : undefined;
    return { companies: restore(companies, name, before ? undefined : now.toISOString()), undo: current => restore(current, name, before) };
  }

  function restore(object, key, value) {
    const next = { ...object };
    if (value === undefined) delete next[key]; else next[key] = value;
    return next;
  }

  // ---------------------------------------------------------------- collecte : horaires et GitHub Actions

  const REPO = 'theo-sysysysys/bot_stage';
  const WORKFLOW_PAGE = `https://github.com/${REPO}/actions/workflows/scraper.yml`;
  const WORKFLOW_API = `https://api.github.com/repos/${REPO}/actions/workflows/scraper.yml`;
  const CRON = '17 */3 * * *';         // identique à .github/workflows/scraper.yml, en UTC

  /** Prochain créneau du cron, strictement après `now`. */
  function nextRun(now = new Date()) {
    const [minute, step] = CRON.match(/\d+/g).map(Number);
    const next = new Date(Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate(), Math.floor(now.getUTCHours() / step) * step, minute));
    if (next <= now) next.setUTCHours(next.getUTCHours() + step);  // passe minuit tout seul
    return next;
  }

  function countdown(ms) {
    const s = Math.max(0, Math.ceil(ms / 1000));
    const two = n => String(n).padStart(2, '0');
    return s >= 3600 ? `${Math.floor(s / 3600)} h ${two(Math.floor(s % 3600 / 60))} min ${two(s % 60)} s` : `${Math.floor(s / 60)} min ${two(s % 60)} s`;
  }

  const githubHeaders = token => ({
    Accept: 'application/vnd.github+json', 'X-GitHub-Api-Version': '2022-11-28', ...(token ? { Authorization: `Bearer ${token}` } : {}),
  });

  const dispatchRequest = token => ({
    url: `${WORKFLOW_API}/dispatches`,
    options: { method: 'POST', headers: { ...githubHeaders(token), 'Content-Type': 'application/json' }, body: JSON.stringify({ ref: 'main' }) },
  });

  const runsRequest = token => ({ url: `${WORKFLOW_API}/runs?per_page=10`, options: { headers: githubHeaders(token), cache: 'no-store' } });

  /** Collecte à suivre : la première lancée après `afterId`, ou la plus récente encore active si `afterId` est absent. */
  function pickRun(runs, afterId) {
    const newer = afterId == null ? runs.filter(r => r.status !== 'completed') : runs.filter(r => r.id > afterId);
    return newer.sort((a, b) => a.id - b.id)[0] || null;
  }

  function githubError(status) {
    if (status === 401) return 'Token GitHub refusé (401) : il est faux ou expiré. Remplace-le dans les réglages.';
    if (status === 403) return 'Accès refusé par GitHub (403) : le token doit avoir le droit « Actions : Read and write », ou la limite de requêtes est atteinte.';
    if (status === 404) return 'Dépôt introuvable avec ce token (404) : donne-lui accès à bot_stage.';
    if (status === 422) return 'GitHub refuse le lancement (422) : le workflow est peut-être désactivé.';
    return status ? `GitHub a répondu une erreur ${status}. Réessaie dans un instant.` : 'GitHub est injoignable. Vérifie ta connexion.';
  }

  // ---------------------------------------------------------------- résumé estimé par Gemini

  const DEFAULT_MODEL = 'gemini-3.8-flash';      // identique à ai_evaluator.py ; jobs.json donne le modèle réel du bot

  function geminiRequest(job, key, model) {
    const name = /^[\w.-]+$/.test(model || '') ? model : DEFAULT_MODEL;
    const facts = [['Titre', job.title], ['Entreprise', job.company], ['Secteur', job.sector], ['Lieu', job.location], ['Durée', job.duration]]
      .filter(([, v]) => v).map(([k, v]) => `- ${k} : ${v}`).join('\n');
    const prompt = 'Explique en français, en 1 à 2 phrases courtes (160 caractères au maximum), en quoi consiste probablement ce stage.\n'
      + 'Reste neutre et factuel. N’invente ni chiffre, ni nom de produit, ni avantage. Ne t’adresse à personne. Réponds seulement par ces phrases.\n\n' + facts;
    return {
      url: `https://generativelanguage.googleapis.com/v1beta/models/${name}:generateContent`,
      options: {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'x-goog-api-key': key },
        body: JSON.stringify({ contents: [{ role: 'user', parts: [{ text: prompt }] }] }),
      },
    };
  }

  function geminiText(data) {
    const text = (data?.candidates?.[0]?.content?.parts || []).filter(p => !p.thought).map(p => p.text || '').join(' ')
      .replace(/[*_`#]/g, '').replace(/\s+/g, ' ').trim();
    if (text.length <= 240) return text;
    return `${text.slice(0, 240).replace(/\s+\S*$/, '')}…`;
  }

  function geminiError(status, body = '') {
    if (status === 401 || status === 403 || /API_KEY_INVALID|API key not valid/i.test(body)) return 'Clé Gemini refusée. Vérifie-la dans les réglages.';
    if (status === 404) return 'Le modèle Gemini du bot n’est pas disponible avec cette clé.';
    if (status === 429) return 'Quota Gemini atteint. Réessaie dans une minute, ou demain si le quota du jour est épuisé.';
    return status ? `Gemini a répondu une erreur ${status}. Réessaie dans un instant.` : 'Gemini est injoignable. Vérifie ta connexion.';
  }

  /** Cache local des résumés estimés : les 300 plus récents. */
  function cacheSummary(cache, id, text, now = Date.now()) {
    return Object.fromEntries(Object.entries({ ...cache, [id]: { text, at: now } }).sort(([, a], [, b]) => b.at - a.at).slice(0, 300));
  }

  /** {text, estimated} : le vrai résumé du bot passe toujours avant l'estimation. */
  function summaryOf(job, cache) {
    if (job.role_summary) return { text: job.role_summary, estimated: false };
    return Object.hasOwn(cache, job.id) ? { text: cache[job.id].text, estimated: true } : null;
  }

  // ---------------------------------------------------------------- divers

  function initials(company) {
    const parts = String(company ?? '').replace(/\(.*?\)/g, ' ').match(/[\p{L}\p{N}]+/gu) || ['?'];
    return (parts.length > 1 ? parts[0][0] + parts[1][0] : parts[0].slice(0, 2)).toUpperCase();
  }

  const logoUrl = domain => (/^[a-z0-9.-]+\.[a-z]{2,}$/.test(domain || '') ? `logos/${domain}.png` : '');

  /** Pays, puis villes citées au moins trois fois, pour les suggestions du filtre « Pays ou ville ». */
  function placeSuggestions(jobs) {
    const countries = new Map();
    const cities = new Map();
    const add = (map, name) => name && map.set(name, (map.get(name) || 0) + 1);
    const title = s => s.toLowerCase().replace(/(^|[\s'’-])(\p{L})/gu, (m, a, b) => a + b.toUpperCase());
    for (const j of jobs) {
      (j.countries || []).forEach(c => add(countries, c));
      add(cities, title((j.location || '').split(/,| - |\(|\//)[0].trim()));
    }
    const top = map => [...map].sort((a, b) => b[1] - a[1]).map(([name]) => name);
    return [...new Set([...top(countries), ...top(new Map([...cities].filter(([, n]) => n >= 3)))])];
  }

  return {
    FOR_YOU_MAX, FOR_YOU_PER_COMPANY, FOR_YOU_ABOVE, TABS, DEFAULT_FILTERS, CRON, REPO, WORKFLOW_PAGE, DEFAULT_MODEL,
    fold, words, matches, jobText, placeText, toQuery, fromQuery, activeFilters, durationKind, isFresh, isHidden, select, toggleMark, toggleCompany,
    nextRun, countdown, dispatchRequest, runsRequest, pickRun, githubError, geminiRequest, geminiText, geminiError, cacheSummary, summaryOf,
    initials, logoUrl, placeSuggestions,
  };
})();

if (typeof module !== 'undefined') module.exports = Radar;
