'use strict';
// Tests du site, sans réseau : node --test test_ui_logic.test.js
const { test } = require('node:test');
const assert = require('node:assert/strict');
const Radar = require('./docs/logic.js');

const NOW = Date.parse('2026-12-25T12:00:00Z');
let nextId = 0;
const job = (over = {}) => ({
  id: `j${++nextId}`, title: 'Stage Stratégie', company: 'Alpha', sector: 'Conseil', location: 'Paris, FR', countries: ['France'], zone: 'France',
  score: 6, score_points: 0, rentree_2027: false, duration: null, end_of_studies_only: false, first_seen: '2026-12-01', fresh_at: null, ...over,
});
const pick = (jobs, over = {}, extra = {}) => Radar.select(jobs, { tab: 'offers', filters: { ...Radar.DEFAULT_FILTERS, ...over }, now: NOW, ...extra });
const found = (text, q) => Radar.matches(Radar.words(text), q);

test('recherche : « ia » ne trouve que le mot entier', () => {
  for (const t of ['Financial analyst', 'Stage commercial', 'Social media', 'Sopra Steria', 'Stagiaire', 'Sophia Antipolis', 'Christian Dior']) assert.equal(found(t, 'ia'), false, t);
  for (const t of ['Stage IA', 'Data/IA', 'Projet « IA »', 'IA-générative', 'Consultant (IA)', "Chef de projet d'IA"]) assert.equal(found(t, 'ia'), true, t);
});

test('recherche : accents, casse et ligatures', () => {
  assert.ok(found('Stage Stratégie', 'STRATEGIE'));
  assert.ok(found('Strategie', 'stratégie'));
  assert.ok(found("Chef d'œuvre", 'oeuvre'));
  assert.equal(found('Stratégies', 'stratégie'), false);
});

test('recherche : tous les mots, dans n’importe quel ordre', () => {
  assert.ok(found('Stage Marketing Luxe - Milan', 'milan marketing'));
  assert.equal(found('Stage Marketing Luxe', 'marketing finance'), false);
  assert.ok(found('Stage', '   '));
  assert.ok(found('Stage', '- !'));
});

test('recherche : termes spéciaux', () => {
  for (const t of ['Stage M&A', 'Stage M & A - Paris', 'Analyst, M&A/Valuation']) {
    assert.ok(found(t, 'm&a'), t);
    assert.ok(found(t, 'M & A'), t);
  }
  assert.equal(found('Stage à M. Andrieu', 'm&a'), false);
  for (const q of ["l'occitane", 'L’Occitane', 'occitane']) assert.ok(found("L'Occitane", q), q);
  assert.ok(found('Aix-en-Provence', 'aix-en-provence'));
  assert.ok(found('Aix en Provence', 'aix-en-provence'));
  assert.equal(found('Provence, puis Aix en train', 'aix-en-provence'), false);
  assert.ok(found('V.I.E. Finance', 'vie'));
  assert.ok(found('Développeur C++', 'c++'));
});

test('« Pour toi » : 25 offres au plus, au-dessus de 4, visibles, les meilleures d’abord', () => {
  assert.ok(Radar.FOR_YOU_MAX >= 20 && Radar.FOR_YOU_MAX <= 30);
  const jobs = [...Array(60)].map((_, i) => job({ score: (i % 10) + 0.5, score_points: i, company: `E${i}` }));
  const best = [...jobs].sort((a, b) => b.score - a.score || b.score_points - a.score_points);
  const tracking = { [best[0].id]: { hidden: 'x' } };
  best[1].company = 'Masquée';
  const { list, total } = Radar.select(jobs, { tab: 'foryou', filters: Radar.DEFAULT_FILTERS, tracking, companies: { Masquée: 'x' }, now: NOW });
  assert.equal(list.length, 25);
  assert.equal(total, 34);
  assert.deepEqual(list.map(j => j.id), best.slice(2, 27).map(j => j.id));
  assert.equal(Radar.select([job({ score: 4 })], { tab: 'foryou', filters: Radar.DEFAULT_FILTERS }).total, 0);
  // Le tri par date ne s'applique pas à cette vue
  assert.equal(Radar.select(jobs, { tab: 'foryou', filters: { ...Radar.DEFAULT_FILTERS, sort: 'recent' } }).list[0].id, best[0].id);
});

test('« Pour toi » : 5 offres au plus par entreprise, complétées par les suivantes', () => {
  assert.equal(Radar.FOR_YOU_PER_COMPANY, 5);
  const top = [...Array(20)].map((_, i) => job({ company: 'Beta', score: 9, score_points: 100 - i }));
  const rest = [...Array(30)].map((_, i) => job({ company: `E${i}`, score: 6, score_points: 50 - i }));
  const view = (jobs, extra = {}) => Radar.select(jobs, { tab: 'foryou', filters: Radar.DEFAULT_FILTERS, ...extra });
  const ids = list => list.map(j => j.id);
  const { list, total } = view([...rest, ...top]);
  assert.equal(total, 50);
  assert.deepEqual(ids(list), ids([...top.slice(0, 5), ...rest.slice(0, 20)]));
  // Une offre masquée laisse sa place à la suivante de la même entreprise
  assert.deepEqual(ids(view([...top, ...rest], { tracking: { [top[0].id]: { hidden: 'x' } } }).list.slice(0, 5)), ids(top.slice(1, 6)));
  assert.equal(view(top).list.length, 5);
  assert.equal(pick(top).list.length, 20);         // « Toutes les offres » n'est pas limitée
});

test('filtres : secteur, lieu, durée, fin d’études', () => {
  const milan = job({ sector: 'Luxe', location: 'Milan, Italy', countries: ['Italie'], zone: 'International', duration: '6 mois' });
  const nice = job({ location: 'Nice, FR', zone: 'PACA', duration: '2 mois', end_of_studies_only: true });
  const paris = job();
  const all = [milan, nice, paris];
  const ids = f => pick(all, f).list.map(j => j.id).sort();
  assert.deepEqual(ids({ sector: 'Luxe' }), [milan.id]);
  for (const place of ['italie', 'MILAN', 'milan italie']) assert.deepEqual(ids({ place }), [milan.id], place);
  assert.deepEqual(ids({ place: 'paca' }), [nice.id]);
  assert.deepEqual(ids({ place: 'france' }), [nice.id, paris.id].sort());
  assert.deepEqual(ids({ duration: 'ideal' }), [milan.id]);
  assert.deepEqual(ids({ duration: 'short' }), [nice.id]);
  assert.deepEqual(ids({ duration: 'unknown' }), [paris.id]);
  assert.deepEqual(ids({ noEnd: true }), [milan.id, paris.id].sort());
  assert.deepEqual(ids({ sector: 'Luxe', noEnd: true, place: 'nice' }), []);
});

test('durées', () => {
  const kinds = { '6 mois': 'ideal', '4-6 mois': 'ideal', '3-6 mois': 'ideal', '6-12 mois': 'ideal', '3-4 mois': 'ideal', '12 mois': 'long',
    '2 mois': 'short', '12 semaines': 'short', '24 semaines': 'ideal', '': 'unknown' };
  for (const [d, kind] of Object.entries(kinds)) assert.equal(Radar.durationKind(d), kind, d);
  assert.equal(Radar.durationKind(null), 'unknown');
});

test('adresse : aller-retour de la vue, de la recherche et de tous les filtres', () => {
  const filters = { q: 'm&a l’été', zone: 'PACA', period: 'target', score: 8, sector: 'Big 4', place: 'Hong Kong', duration: 'ideal',
    company: "L'Occitane", noEnd: true, fresh: true, sort: 'recent' };
  assert.deepEqual(Object.keys(filters).sort(), Object.keys(Radar.DEFAULT_FILTERS).sort());
  for (const tab of Radar.TABS) assert.deepEqual(Radar.fromQuery(`?${Radar.toQuery(tab, filters)}`), { tab, filters });
  assert.equal(Radar.toQuery('foryou', Radar.DEFAULT_FILTERS), '');
  assert.equal(Radar.activeFilters(filters), 9);
  assert.equal(Radar.activeFilters(Radar.DEFAULT_FILTERS), 0);
});

test('adresse : valeurs inconnues ignorées', () => {
  assert.deepEqual(Radar.fromQuery('?vue=admin&score=99&zone=Mars&duree=x&tri=y&sans_fin_etudes=oui&token=abc'), { tab: 'foryou', filters: Radar.DEFAULT_FILTERS });
});

test('masquer une offre puis annuler', () => {
  const j = job({ _text: 'x', _place: 'y' });
  const other = job();
  const start = { [j.id]: { favorite: 'hier', job: { id: j.id } } };
  const hide = Radar.toggleMark(start, j, 'hidden');
  assert.ok(Radar.isHidden(j, hide.tracking, {}));
  assert.equal(hide.tracking[j.id].favorite, 'hier');
  assert.ok(!('_text' in hide.tracking[j.id].job) && !('_place' in hide.tracking[j.id].job));
  assert.equal(start[j.id].hidden, undefined);
  // Une autre action faite entre-temps est conservée
  const later = Radar.toggleMark(hide.tracking, other, 'favorite').tracking;
  const undone = hide.undo(later);
  assert.deepEqual(undone[j.id], start[j.id]);
  assert.ok(undone[other.id].favorite);
  assert.deepEqual(Radar.toggleMark({}, j, 'hidden').undo(Radar.toggleMark({}, j, 'hidden').tracking), {});
});

test('masquer une entreprise puis annuler ou réafficher', () => {
  const jobs = [job({ company: 'Beta' }), job({ company: 'Beta' }), job()];
  const hide = Radar.toggleCompany({ Gamma: 'x' }, 'Beta');
  assert.equal(pick(jobs, {}, { companies: hide.companies }).total, 1);
  assert.deepEqual(hide.undo(hide.companies), { Gamma: 'x' });
  assert.deepEqual(Radar.toggleCompany(hide.companies, 'Beta').companies, { Gamma: 'x' });
  assert.equal(Radar.isHidden(job({ company: 'constructor' }), {}, {}), false);
});

test('compte à rebours : prochain « 17 */3 * * * » UTC', () => {
  const next = iso => Radar.nextRun(new Date(iso)).toISOString();
  assert.equal(next('2026-12-25T12:00:00Z'), '2026-12-25T12:17:00.000Z');
  assert.equal(next('2026-12-25T12:16:59Z'), '2026-12-25T12:17:00.000Z');
  assert.equal(next('2026-12-25T12:17:00Z'), '2026-12-25T15:17:00.000Z');
  assert.equal(next('2026-12-25T14:59:00Z'), '2026-12-25T15:17:00.000Z');
  assert.equal(next('2026-12-25T21:17:01Z'), '2026-12-26T00:17:00.000Z');
  assert.equal(next('2026-12-31T23:59:59Z'), '2027-01-01T00:17:00.000Z');
  assert.equal(next('2027-01-01T00:00:00Z'), '2027-01-01T00:17:00.000Z');
  assert.equal(Radar.countdown(2 * 3600e3 + 5 * 60e3 + 9e3), '2 h 05 min 09 s');
  assert.equal(Radar.countdown(59e3), '0 min 59 s');
});

test('Gemini : clé dans l’en-tête seulement, prompt limité à l’offre', () => {
  const KEY = 'cle-de-test-0123456789';
  const { url, options } = Radar.geminiRequest(job({ title: 'Stage Audit', duration: '6 mois' }), KEY, 'gemini-3.8-flash');
  assert.equal(url, 'https://generativelanguage.googleapis.com/v1beta/models/gemini-3.8-flash:generateContent');
  assert.equal(options.headers['x-goog-api-key'], KEY);
  assert.ok(!url.includes(KEY) && !options.body.includes(KEY));
  const text = JSON.parse(options.body).contents[0].parts[0].text;
  for (const part of ['Stage Audit', 'Alpha', 'Conseil', 'Paris, FR', '6 mois', '1 à 2 phrases']) assert.ok(text.includes(part), part);
  for (const bad of ['', undefined, '../x?key=1']) assert.ok(Radar.geminiRequest(job(), KEY, bad).url.includes(`/${Radar.DEFAULT_MODEL}:`));
});

test('Gemini : lecture de la réponse et erreurs', () => {
  const reply = parts => ({ candidates: [{ content: { parts } }] });
  assert.equal(Radar.geminiText(reply([{ text: 'réflexion', thought: true }, { text: '**Suivi**\n des ventes.' }])), 'Suivi des ventes.');
  assert.equal(Radar.geminiText({}), '');
  assert.ok(Radar.geminiText(reply([{ text: 'mot '.repeat(200) }])).length <= 241);
  assert.match(Radar.geminiError(400, '{"reason":"API_KEY_INVALID"}'), /refusée/);
  assert.match(Radar.geminiError(429), /Quota/);
  assert.match(Radar.geminiError(0), /injoignable/);
});

test('résumés estimés : cache local, le vrai résumé passe devant', () => {
  const j = job();
  let cache = Radar.cacheSummary({}, j.id, 'Estimation.', 1);
  assert.deepEqual(Radar.summaryOf(j, cache), { text: 'Estimation.', estimated: true });
  assert.deepEqual(Radar.summaryOf({ ...j, role_summary: 'Réel.' }, cache), { text: 'Réel.', estimated: false });
  assert.equal(Radar.summaryOf(job(), cache), null);
  for (let i = 2; i < 400; i++) cache = Radar.cacheSummary(cache, `x${i}`, 't', i);
  assert.equal(Object.keys(cache).length, 300);
  assert.ok(cache.x399 && !cache[j.id]);
});

test('GitHub : lancement, suivi et erreurs', () => {
  const TOKEN = 'token-de-test-0123456789';
  const { url, options } = Radar.dispatchRequest(TOKEN);
  assert.equal(url, 'https://api.github.com/repos/theo-sysysysys/bot_stage/actions/workflows/scraper.yml/dispatches');
  assert.equal(options.method, 'POST');
  assert.deepEqual(JSON.parse(options.body), { ref: 'main' });
  assert.equal(options.headers.Authorization, `Bearer ${TOKEN}`);
  assert.ok(!url.includes(TOKEN) && !options.body.includes(TOKEN));
  assert.equal('Authorization' in Radar.runsRequest('').options.headers, false);
  const runs = [{ id: 9, status: 'queued' }, { id: 8, status: 'in_progress' }, { id: 7, status: 'completed' }];
  assert.equal(Radar.pickRun([...runs], 7).id, 8);
  assert.equal(Radar.pickRun([...runs], 9), null);
  assert.equal(Radar.pickRun([...runs]).id, 8);
  assert.equal(Radar.pickRun([runs[2]]), null);
  for (const [status, text] of [[401, /expiré/], [403, /Read and write/], [404, /bot_stage/], [0, /connexion/], [500, /500/]]) assert.match(Radar.githubError(status), text);
});

test('logos et initiales', () => {
  assert.equal(Radar.logoUrl('lvmh.com'), 'logos/lvmh.com.png');
  for (const bad of [null, '', 'javascript:x', '../x.com/', 'a b.com']) assert.equal(Radar.logoUrl(bad), '', String(bad));
  for (const [name, expected] of Object.entries({ KPMG: 'KP', 'Caisse des Dépôts': 'CD', 'PwC (Strategy&)': 'PW', "L'Occitane": 'LO', 'Émile': 'ÉM', '': '?' })) assert.equal(Radar.initials(name), expected, name);
});

test('suggestions de lieux : pays puis villes fréquentes', () => {
  const jobs = [...Array(3)].map(() => job({ location: 'NICE, FR' })).concat(job({ location: 'Milan, Italy', countries: ['Italie'] }));
  assert.deepEqual(Radar.placeSuggestions(jobs), ['France', 'Italie', 'Nice']);
});
