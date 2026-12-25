'use strict';

const PAGE_SIZE = 40;
const POLL_MS = 20_000;
const RUN_MAX_MS = 90 * 60_000;         // une collecte dure 5 à 45 min, publication comprise
const TOAST_MS = 8000;
const STORE_KEY = 'radar.tracking';
const COMPANIES_KEY = 'radar.companies';
const SUMMARIES_KEY = 'radar.summaries';
const RUN_KEY = 'radar.run';
// Clés personnelles : lues et écrites ici seulement, jamais dans l'adresse ni dans un message
const SECRET_KEYS = { github: 'radar.secret.github', gemini: 'radar.secret.gemini' };

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const safeUrl = u => (/^https?:\/\//i.test(u) ? u : '#');

// ------------------------------------------------------------------ stockage local

function load(key, fallback) {
  try { return JSON.parse(localStorage.getItem(key)) ?? fallback; } catch { return fallback; }
}
function save(key, value) {
  try { localStorage.setItem(key, JSON.stringify(value)); return true; } catch { return false; /* navigation privée : en mémoire seulement */ }
}
function secret(name) {
  try { return localStorage.getItem(SECRET_KEYS[name]) || ''; } catch { return ''; }
}

let tracking = load(STORE_KEY, {});     // {id: {favorite?, applied?, hidden?: date ISO, job: copie de l'offre}}
let companies = load(COMPANIES_KEY, {}); // {entreprise masquée: date ISO}
let summaries = load(SUMMARIES_KEY, {}); // {id: {text, at}} : résumés estimés
let jobs = [];
let health = null;
let generatedAt = '';
let aiModel = '';
let { tab, filters } = Radar.fromQuery(location.search);
let shown = PAGE_SIZE;
let loadError = '';
const summarizing = new Set();
try { localStorage.removeItem('radar.filters'); } catch { /* ancien emplacement des filtres, désormais dans l'adresse */ }

const marked = (id, what) => Boolean(tracking[id]?.[what]);
const isFresh = j => Radar.isFresh(j);
const isHidden = j => Radar.isHidden(j, tracking, companies);

function setTracking(next) { tracking = next; save(STORE_KEY, tracking); }
function setCompanies(next) { companies = next; save(COMPANIES_KEY, companies); }

// ------------------------------------------------------------------ message temporaire

let toastTimer;
let toastUndo = null;
function toast(text, undo = null) {
  toastUndo = undo;
  $('#toast-text').textContent = text;
  $('#toast-undo').classList.toggle('hidden', !undo);
  $('#toast').classList.replace('hidden', 'flex');
  armToast();
}
function armToast() {
  clearTimeout(toastTimer);
  toastTimer = setTimeout(hideToast, TOAST_MS);
}
function hideToast() {
  clearTimeout(toastTimer);
  toastUndo = null;
  $('#toast').classList.replace('flex', 'hidden');
}

// ------------------------------------------------------------------ dates

const relative = new Intl.RelativeTimeFormat('fr', { numeric: 'auto' });
function ago(iso) {
  const t = Date.parse(iso);
  if (!t) return '';
  const diff = t - Date.now();
  if (Math.abs(diff) < 36e5) return relative.format(Math.round(diff / 6e4), 'minute');
  if (Math.abs(diff) < 864e5) return relative.format(Math.round(diff / 36e5), 'hour');
  if (Math.abs(diff) < 45 * 864e5) return relative.format(Math.round(diff / 864e5), 'day');
  return new Date(t).toLocaleDateString('fr-FR', { day: 'numeric', month: 'short', year: 'numeric' });
}

// ------------------------------------------------------------------ filtrage

function visibleJobs() {
  if (tab === 'foryou' || tab === 'offers') return Radar.select(jobs, { tab, filters, tracking, companies });
  const active = new Map(jobs.map(j => [j.id, j]));
  const list = Object.entries(tracking)
    .filter(([, e]) => e[tab])
    .sort(([, a], [, b]) => b[tab].localeCompare(a[tab]))
    .map(([id, e]) => active.get(id) || { ...e.job, gone: true });
  return { list, total: list.length };
}

// ------------------------------------------------------------------ rendu

const ZONE_TAGS = {
  PACA: ['💙💙 PACA', 'bg-blue-100 text-blue-900 dark:bg-blue-950 dark:text-blue-200'],
  France: ['France', 'bg-zinc-100 text-zinc-700 dark:bg-zinc-800 dark:text-zinc-300'],
  International: ['International', 'bg-zinc-100 text-zinc-700 dark:bg-zinc-800 dark:text-zinc-300'],
};
const tag = (text, cls) => `<span class="tag ${cls}">${esc(text)}</span>`;

function scoreClass(score) {
  if (score >= 8) return 'bg-emerald-100 text-emerald-900 dark:bg-emerald-950 dark:text-emerald-200';
  if (score >= 6) return 'bg-amber-100 text-amber-900 dark:bg-amber-950 dark:text-amber-200';
  return 'bg-zinc-100 text-zinc-600 dark:bg-zinc-800 dark:text-zinc-400';
}

function claudeLink(j) {
  const prompt = `Je veux postuler à cette offre : ${j.title} chez ${j.company} (${j.location || 'lieu non précisé'}).\n${j.url}\n\n`
    + 'En te basant sur mon profil, rédige-moi une lettre de motivation sur-mesure et dis-moi quels points de mon CV mettre en avant.';
  return `https://claude.ai/new?q=${encodeURIComponent(prompt)}`;
}

function logo(company, domain) {
  const url = Radar.logoUrl(domain);
  // Les initiales sont dessous : si l'image manque, on la retire (voir l'écouteur « error »)
  return `<span class="relative grid h-10 w-10 shrink-0 place-items-center overflow-hidden rounded-lg border border-zinc-200 bg-zinc-100 text-xs font-bold text-zinc-600 dark:border-zinc-700 dark:bg-zinc-800 dark:text-zinc-300" aria-hidden="true">${esc(Radar.initials(company))}${
    url ? `<img src="${esc(url)}" alt="" loading="lazy" width="40" height="40" data-logo class="absolute inset-0 h-full w-full bg-white object-contain p-1">` : ''}</span>`;
}

function reasons(j) {
  const list = j.score_reasons || [];
  if (!list.length && !j.score_source) return '';
  const source = j.score_source === 'ai' ? ['IA', 'Note donnée par l’IA d’après l’annonce ; critères relevés par les règles'] : ['Règles', 'Note calculée par les règles du bot'];
  return `<ul class="mt-2 flex flex-wrap gap-1" aria-label="Raisons du score">
      <li class="reason border-zinc-300 font-semibold text-zinc-700 dark:border-zinc-600 dark:text-zinc-300" title="${source[1]}">${source[0]}</li>
      ${list.map(r => `<li class="reason ${/^\+/.test(r) ? 'reason-plus' : 'reason-minus'}">${esc(r)}</li>`).join('')}
    </ul>`;
}

function summary(j) {
  const s = Radar.summaryOf(j, summaries);
  if (s) return `<p class="mt-2 break-words text-sm">${esc(s.text)}${s.estimated ? ' <span class="text-xs italic text-zinc-500 dark:text-zinc-400">Résumé estimé (d’après le titre)</span>' : ''}</p>`;
  if (j.gone) return '';
  const busy = summarizing.has(j.id);
  return `<p class="mt-2"><button class="link min-h-8" data-summarize ${busy ? 'disabled' : ''}>${busy ? '⏳ Résumé en cours…' : '✨ Résumer (IA)'}</button></p>`;
}

function card(j) {
  const [zoneText, zoneCls] = ZONE_TAGS[j.zone] || ['Lieu non précisé', 'bg-zinc-100 text-zinc-500 dark:bg-zinc-800 dark:text-zinc-400'];
  const start = j.rentree_2027
    ? tag(`🎯 Rentrée 2027${/^Rentrée/.test(j.start_date) ? '' : ` · ${j.start_date}`}`, 'bg-brand-200 text-zinc-900 dark:bg-brand-400 dark:text-zinc-950')
    : j.start_date ? tag(j.start_date, 'bg-zinc-100 text-zinc-700 dark:bg-zinc-800 dark:text-zinc-300')
      : '<span class="text-xs text-zinc-500 dark:text-zinc-400">Date non précisée</span>';
  const days = j.gone ? 0 : j.unverified_days || 0;
  const unverified = days >= 1
    ? tag(`Non revérifiée depuis ${days} jour${days > 1 ? 's' : ''}`, 'bg-amber-100 text-amber-900 dark:bg-amber-950 dark:text-amber-200') : '';
  const old = j.older_than_year
    ? tag(`⚠️ Publiée en ${new Date(j.published_at).getFullYear()} (> 1 an)`, 'bg-red-100 text-red-900 dark:bg-red-950 dark:text-red-200') : '';
  const published = j.published_approx ? 'Publiée il y a plus de 30 jours' : j.published_at ? `Publiée ${ago(j.published_at)}` : j.first_seen ? `Repérée ${ago(j.first_seen)}` : '';
  const action = (what, icon, on, off) => {
    const active = marked(j.id, what);
    return `<button class="action" data-mark="${what}" aria-pressed="${active}">${icon} ${active ? on : off}</button>`;
  };
  return `
  <article data-id="${esc(j.id)}" class="flex min-w-0 flex-col rounded-xl border border-zinc-200 bg-white p-4 dark:border-zinc-800 dark:bg-zinc-900 ${j.gone ? 'opacity-70' : ''}">
    <div class="flex items-start gap-3">
      ${logo(j.company, j.company_domain)}
      <div class="min-w-0 flex-1">
        <p class="text-sm text-zinc-600 dark:text-zinc-400"><span class="font-semibold text-zinc-800 dark:text-zinc-200">${esc(j.company)}</span> · ${esc(j.sector)}</p>
        <h2 class="mt-0.5 break-words font-semibold leading-snug">
          <a href="${esc(safeUrl(j.url))}" target="_blank" rel="noopener noreferrer" class="hover:underline focus-visible:outline focus-visible:outline-2 focus-visible:outline-brand-500">${esc(j.title)}</a>
        </h2>
      </div>
      <span class="shrink-0 rounded-lg px-2 py-1 text-sm font-bold tabular-nums ${scoreClass(j.score)}" title="Score de compatibilité">${esc(String(j.score).replace('.', ','))}<span class="font-normal">/10</span></span>
    </div>
    <p class="mt-1.5 break-words text-sm text-zinc-600 dark:text-zinc-400">${esc([j.location, j.duration].filter(Boolean).join(' · '))}</p>
    ${summary(j)}
    <div class="mt-3 flex flex-wrap items-center gap-1.5">
      ${j.gone ? tag('Offre retirée', 'bg-red-100 text-red-900 dark:bg-red-950 dark:text-red-200') : ''}
      ${!j.gone && isFresh(j) ? tag('Nouveau', 'bg-emerald-100 text-emerald-900 dark:bg-emerald-950 dark:text-emerald-200') : ''}
      ${start}${tag(zoneText, zoneCls)}${old}${unverified}
    </div>
    ${reasons(j)}
    <div class="mt-auto pt-4">
      <div class="flex flex-wrap items-center gap-1.5 border-t border-zinc-100 pt-3 dark:border-zinc-800">
        ${action('favorite', '⭐', 'Favori', 'Favori')}
        ${action('applied', '✅', 'Postulé', 'Postulé')}
        ${action('hidden', '🗑️', 'Réafficher', 'Masquer')}
        <a class="action" href="${esc(claudeLink(j))}" target="_blank" rel="noopener noreferrer" title="Rédiger la candidature avec Claude">✨ Lettre</a>
      </div>
      <div class="mt-2 flex items-center justify-between gap-3 text-xs text-zinc-500 dark:text-zinc-400">
        <span>${esc(published)}</span>
        ${Object.hasOwn(companies, j.company) ? '' : `<button class="link min-h-8 text-right" data-hide-company>Masquer l’entreprise</button>`}
      </div>
    </div>
  </article>`;
}

const EMPTY = {
  foryou: 'Aucune offre de plus de 4/10 ne correspond. Efface les filtres ou ouvre « Toutes les offres ».',
  offers: 'Aucune offre ne correspond. La recherche porte sur des mots entiers : essaie « stratégie » plutôt que « strat ».',
  favorite: 'Aucun favori. Marque une offre avec ⭐ pour la retrouver ici.',
  applied: 'Aucune candidature. Marque une offre « Postulé » pour la suivre ici.',
  hidden: 'Aucune offre masquée.',
};

function renderStats() {
  const visible = jobs.filter(j => !isHidden(j));
  const stats = [
    ['Offres', ' actives', visible.length, {}],
    ['PACA', ' 💙💙', visible.filter(j => j.zone === 'PACA').length, { zone: 'PACA' }],
    ['Rentrée', ' 2027 🎯', visible.filter(j => j.rentree_2027).length, { period: 'target' }],
    ['< 48 h', ' (nouvelles)', visible.filter(isFresh).length, { fresh: true, sort: 'recent' }],
  ];
  $('#stats').innerHTML = stats.map(([label, more, n, f]) => `
    <button class="stat" data-stat="${esc(JSON.stringify(f))}">
      <span class="block text-base font-bold tabular-nums sm:text-3xl">${n.toLocaleString('fr-FR')}</span>
      <span class="block truncate text-xs text-zinc-600 sm:text-sm dark:text-zinc-400">${esc(label)}<span class="hidden sm:inline">${esc(more)}</span></span>
    </button>`).join('');
}

function renderHiddenCompanies() {
  const names = Object.keys(companies).sort((a, b) => a.localeCompare(b, 'fr'));
  const box = $('#hidden-companies');
  box.classList.toggle('hidden', tab !== 'hidden' || !names.length);
  box.innerHTML = `<h2 class="font-semibold">Entreprises masquées</h2>
    <ul class="mt-2 flex flex-wrap gap-2">${names.map(n => `
      <li class="flex items-center gap-2 rounded-lg border border-zinc-200 bg-white py-1 pl-3 pr-1 text-sm dark:border-zinc-800 dark:bg-zinc-900">
        ${esc(n)} <span class="text-zinc-500 dark:text-zinc-400">${jobs.filter(j => j.company === n).length} offres</span>
        <button class="action" data-show-company="${esc(n)}">Réafficher</button></li>`).join('')}</ul>
    <h2 class="mt-5 font-semibold">Offres masquées une par une</h2>`;
}

function renderHealth() {
  const view = $('#health-view');
  if (!health) {
    view.innerHTML = '<p class="py-10 text-center text-zinc-600 dark:text-zinc-400">Le rapport de santé n’est pas disponible.</p>';
    return;
  }
  const rank = { error: 0, empty: 1, postponed: 2, ok: 3 };
  const LABELS = {
    error: ['En erreur', 'bg-red-100 text-red-900 dark:bg-red-950 dark:text-red-200'],
    empty: ['Vide', 'bg-amber-100 text-amber-900 dark:bg-amber-950 dark:text-amber-200'],
    postponed: ['Reporté', 'bg-zinc-100 text-zinc-700 dark:bg-zinc-800 dark:text-zinc-300'],
    ok: ['OK', 'bg-emerald-100 text-emerald-900 dark:bg-emerald-950 dark:text-emerald-200'],
  };
  const s = health.summary;
  const manual = health.scrapers.filter(r => r.status === 'manual').sort((a, b) => a.company.localeCompare(b.company, 'fr'));
  const rows = health.scrapers.filter(r => r.status !== 'manual').sort((a, b) => rank[a.status] - rank[b.status] || a.company.localeCompare(b.company, 'fr'));
  view.innerHTML = `
    <p class="text-sm text-zinc-600 dark:text-zinc-400">Dernier passage ${esc(ago(health.generated_at))} :
      <strong class="text-zinc-900 dark:text-white">${s.ok} sites sur ${s.total}</strong> répondent normalement, ${s.error} en erreur, ${s.empty} sans aucune offre lue${s.postponed ? `, ${s.postponed} reporté${s.postponed > 1 ? 's' : ''} à un prochain passage` : ''}.
      ${Object.entries(s.by_error).map(([k, n]) => `${esc(/^\d+$/.test(k) ? 'HTTP ' + k : k)} : ${n}`).join(', ')}</p>
    <p class="mt-1 text-sm text-zinc-600 dark:text-zinc-400">Quand un site tombe ou attend son tour, ses dernières offres connues restent affichées jusqu’à 30 jours, avec la mention « Non revérifiée depuis X jours ».</p>
    ${manual.length ? `
    <h2 class="mt-5 font-semibold">À consulter à la main</h2>
    <p class="mt-1 text-sm text-zinc-600 dark:text-zinc-400">Ces sites n’acceptent pas les robots : le bot ne les lit pas. Ouvre-les de temps en temps.</p>
    <ul class="mt-2 grid gap-2">
      ${manual.map(r => `
      <li class="rounded-xl border border-zinc-200 bg-white px-4 py-3 text-sm dark:border-zinc-800 dark:bg-zinc-900">
        <a class="font-medium underline" href="${esc(safeUrl(r.url))}" target="_blank" rel="noopener noreferrer">${esc(r.company)} ↗</a>
        <span class="text-zinc-500 dark:text-zinc-400">${esc(r.message)}</span>
      </li>`).join('')}
    </ul>
    <h2 class="mt-5 font-semibold">Sites lus par le bot</h2>` : ''}
    <ul class="mt-4 divide-y divide-zinc-200 rounded-xl border border-zinc-200 bg-white dark:divide-zinc-800 dark:border-zinc-800 dark:bg-zinc-900">
      ${rows.map(r => `
      <li class="flex flex-wrap items-center gap-x-3 gap-y-1 px-4 py-2.5 text-sm">
        <span class="tag w-20 justify-center ${LABELS[r.status][1]}">${LABELS[r.status][0]}</span>
        <span class="font-medium">${esc(r.company)}</span>
        <span class="text-zinc-500 dark:text-zinc-400">${esc(r.source)}</span>
        <span class="ml-auto text-right text-zinc-600 dark:text-zinc-400">${r.status === 'ok' ? `${r.matched} stages sur ${r.analyzed} offres` : r.last_ok ? `dernier succès ${esc(ago(r.last_ok))}` : 'aucun succès enregistré'}</span>
        ${r.message ? `<span class="w-full break-all text-xs text-zinc-500 dark:text-zinc-400">${esc(r.message)}</span>` : ''}
      </li>`).join('')}
    </ul>`;
}

function render() {
  const isHealth = tab === 'health';
  const listing = tab === 'foryou' || tab === 'offers';
  const query = Radar.toQuery(tab, filters);
  history.replaceState(null, '', query ? `?${query}` : location.pathname);

  $$('#tabs [data-tab]').forEach(b => b.setAttribute('aria-selected', b.dataset.tab === tab));
  const count = what => Object.values(tracking).filter(e => e[what]).length;
  $('[data-count="favorite"]').textContent = count('favorite');
  $('[data-count="applied"]').textContent = count('applied');
  $('[data-count="hidden"]').textContent = count('hidden') + Object.keys(companies).length;
  $('[data-count="health"]').textContent = health ? health.summary.error : '–';
  renderStats();
  $('#offers-view').classList.toggle('hidden', isHealth);
  $('#health-view').classList.toggle('hidden', !isHealth);
  if (isHealth) return renderHealth();

  $('#filters').classList.toggle('hidden', !listing);
  $('#sort-field').classList.toggle('hidden', tab === 'foryou');
  for (const id of ['q', 'place']) if ($(`#${id}`).value.trim() !== filters[id]) $(`#${id}`).value = filters[id];
  $$('[data-select]').forEach(s => { s.value = filters[s.dataset.select]; });
  $('#no-end').checked = filters.noEnd;
  $$('[data-filter]').forEach(group => $$('button', group).forEach(b =>
    b.setAttribute('aria-pressed', b.dataset.value === String(filters[group.dataset.filter]))));
  const active = Radar.activeFilters(filters);
  $('#filter-count').textContent = active;
  $('#filter-count').classList.toggle('hidden', !active);
  $('#reset').classList.toggle('hidden', !listing || !(active || filters.q));
  renderHiddenCompanies();

  const { list, total } = visibleJobs();
  const n = x => `${x.toLocaleString('fr-FR')} offre${x > 1 ? 's' : ''}`;
  $('#result-count').innerHTML = loadError ? '' : tab === 'foryou' && total > list.length
    ? `Les ${list.length} meilleures sur ${n(total)} au-dessus de 4/10, ${Radar.FOR_YOU_PER_COMPANY} par entreprise au plus. <button class="link text-sm" data-goto="offers">Tout voir</button>`
    : esc(n(list.length) + (listing && filters.fresh ? ' de moins de 48 h' : ''));
  $('#list').innerHTML = list.slice(0, shown).map(card).join('')
    || `<p class="col-span-full py-12 text-center text-zinc-600 dark:text-zinc-400">${esc(loadError || (generatedAt ? EMPTY[tab] : 'Chargement…'))}</p>`;
  const rest = list.length - shown;
  $('#more').classList.toggle('hidden', rest <= 0);
  $('#more').textContent = `Afficher ${Math.min(rest, PAGE_SIZE)} offres de plus`;
}

function setFilters(patch) {
  filters = { ...filters, ...patch };
  shown = PAGE_SIZE;
  render();
}

function setTab(next) {
  tab = next;
  shown = PAGE_SIZE;
  render();
}

// ------------------------------------------------------------------ données

async function fetchJson(path) {
  const r = await fetch(`${path}?t=${Date.now()}`, { cache: 'no-store' });
  if (!r.ok) throw new Error(`${path} : HTTP ${r.status}`);
  return r.json();
}

function fillSelect(id, values, current) {
  const first = $(`#${id} option`);
  $(`#${id}`).replaceChildren(first, ...values.map(v => new Option(v, v)));
  return values.includes(current) ? current : '';
}

/** Recharge les données. Renvoie true si une collecte plus récente est arrivée. */
async function loadData() {
  const [offers, report] = await Promise.allSettled([fetchJson('jobs.json'), fetchJson('health.json')]);
  if (report.status === 'fulfilled') health = report.value;
  if (offers.status === 'rejected') {
    console.error(offers.reason);
    if (!jobs.length) {
      loadError = 'Les offres n’ont pas pu être chargées. Vérifie ta connexion, puis touche « Actualiser ».';
      $('#updated').textContent = 'Offres non chargées';
      render();
    }
    throw offers.reason;
  }
  loadError = '';
  const data = offers.value;
  const newer = Boolean(generatedAt) && Date.parse(data.generated_at) > Date.parse(generatedAt);
  generatedAt = data.generated_at;
  aiModel = data.ai_model || '';
  jobs = data.jobs.map(j => ({ ...j, _text: Radar.jobText(j), _place: Radar.placeText(j) }));
  const sorted = key => [...new Set(jobs.map(j => j[key]))].sort((a, b) => a.localeCompare(b, 'fr'));
  filters.company = fillSelect('company', sorted('company'), filters.company);
  filters.sector = fillSelect('sector', sorted('sector'), filters.sector);
  $('#places').replaceChildren(...Radar.placeSuggestions(jobs).map(p => new Option(p, p)));
  $('#updated').textContent = `Mis à jour ${ago(generatedAt)}`;
  render();
  return newer;
}

async function refresh() {
  const button = $('#refresh');
  button.disabled = true;
  $('#updated').textContent = 'Actualisation…';
  try {
    toast(await loadData() ? 'Nouvelles offres chargées.' : `Déjà à jour : dernière collecte ${ago(generatedAt)}.`);
  } catch {
    $('#updated').textContent = generatedAt ? `Mis à jour ${ago(generatedAt)}` : 'Offres non chargées';
    toast('Actualisation impossible. Vérifie ta connexion et réessaie.');
  }
  button.disabled = false;
}

// ------------------------------------------------------------------ collecte à la demande

let pollTimer;
function runStatus(text, link = '') {
  const box = $('#run-status');
  box.classList.toggle('hidden', !text);
  box.innerHTML = text ? `${esc(text)}${link ? ` <a class="underline" href="${esc(safeUrl(link))}" target="_blank" rel="noopener noreferrer">Voir sur GitHub ↗</a>` : ''}` : '';
}

/** Appel à GitHub. Lève une erreur dont le message est affichable, avec le code HTTP dans `status`. */
async function github({ url, options }) {
  let r;
  try { r = await fetch(url, options); } catch { throw Object.assign(new Error(Radar.githubError(0)), { status: 0 }); }
  if (!r.ok) throw Object.assign(new Error(Radar.githubError(r.status)), { status: r.status });
  return r.status === 204 ? null : r.json().catch(() => null);
}

function stopFollowing(text, link) {
  clearTimeout(pollTimer);
  save(RUN_KEY, null);
  $('#collect').disabled = false;
  runStatus(text, link);
}

/** run : {afterId, id?, startedAt, before} ; gardé en mémoire locale pour reprendre le suivi après un rechargement. */
async function follow(run) {
  clearTimeout(pollTimer);
  $('#collect').disabled = true;
  save(RUN_KEY, run);
  const elapsed = Date.now() - run.startedAt;
  if (elapsed > RUN_MAX_MS) return stopFollowing('La collecte dure plus longtemps que prévu. Le suivi s’arrête ici.', Radar.WORKFLOW_PAGE);
  try {
    if (!run.done) {
      const { workflow_runs: runs = [] } = await github(Radar.runsRequest(secret('github'))) || {};
      const current = run.id ? runs.find(r => r.id === run.id) : Radar.pickRun(runs, run.afterId);
      if (current) run = { ...run, id: current.id, url: current.html_url };
      if (!current || current.status !== 'completed') {
        const minutes = Math.floor(elapsed / 60_000);
        runStatus(current?.status === 'in_progress' ? `Collecte en cours depuis ${minutes} min. Compte 5 à 45 min.` : 'Collecte en file d’attente…', run.url);
      } else if (current.conclusion !== 'success') {
        return stopFollowing(current.conclusion === 'cancelled' ? 'La collecte a été annulée.' : 'La collecte a échoué.', run.url);
      } else {
        run = { ...run, done: true };
      }
    }
    if (run.done) {
      runStatus('Collecte terminée, publication des offres…', run.url);
      const { generated_at: stamp } = await fetchJson('jobs.json');
      if (Date.parse(stamp) > Date.parse(run.before || 0)) {
        await loadData();
        stopFollowing('');
        return toast('Collecte terminée : les offres sont à jour.');
      }
    }
  } catch (e) {
    if ([401, 403, 404].includes(e.status)) return stopFollowing(e.message, run.url || Radar.WORKFLOW_PAGE);
    runStatus('Suivi interrompu un instant, nouvel essai dans 20 s…', run.url);       // réseau : on réessaie
  }
  save(RUN_KEY, run);
  pollTimer = setTimeout(() => follow(run), POLL_MS);
}

async function collect() {
  const token = secret('github');
  if (!token) return openSettings('github', 'Pour lancer une collecte d’ici, enregistre un token GitHub. Tu peux aussi la lancer depuis GitHub, sans token.');
  $('#collect').disabled = true;
  runStatus('Envoi de la demande à GitHub…');
  try {
    const { workflow_runs: runs = [] } = await github(Radar.runsRequest(token)) || {};
    const active = Radar.pickRun(runs);
    // Une collecte tourne déjà : la suivre plutôt que d'en empiler une deuxième
    if (active) return follow({ id: active.id, url: active.html_url, startedAt: Date.parse(active.created_at) || Date.now(), before: generatedAt });
    await github(Radar.dispatchRequest(token));
    return follow({ afterId: Math.max(0, ...runs.map(r => r.id)), startedAt: Date.now(), before: generatedAt });
  } catch (e) {
    stopFollowing(e.message, Radar.WORKFLOW_PAGE);
  }
}

function tick() {
  const now = new Date();
  $('#countdown').textContent = Radar.countdown(Radar.nextRun(now) - now);
}

// ------------------------------------------------------------------ résumé à la demande

async function summarize(job) {
  const key = secret('gemini');
  if (!key) return openSettings('gemini', 'Pour résumer une offre avec l’IA, enregistre une clé Gemini : elle reste dans ce navigateur.');
  if (summarizing.has(job.id)) return;
  summarizing.add(job.id);
  render();
  let message = '';
  try {
    const { url, options } = Radar.geminiRequest(job, key, aiModel);
    const r = await fetch(url, options).catch(() => null);
    const text = r?.ok ? Radar.geminiText(await r.json()) : '';
    if (text) {
      summaries = Radar.cacheSummary(summaries, job.id, text);
      save(SUMMARIES_KEY, summaries);
    } else {
      message = r?.ok ? 'Gemini n’a pas renvoyé de résumé. Réessaie.' : Radar.geminiError(r?.status || 0, r ? await r.text() : '');
    }
  } catch {
    message = 'La réponse de Gemini est illisible. Réessaie.';
  }
  summarizing.delete(job.id);
  render();
  if (message) toast(message);
}

// ------------------------------------------------------------------ réglages

function renderSettings() {
  $$('[data-secret]').forEach(form => {
    const set = Boolean(secret(form.dataset.secret));
    const state = $('[data-state]', form);
    state.textContent = set ? '✓ Configuré' : 'Non configuré';
    state.className = `tag ${set ? 'bg-emerald-100 text-emerald-900 dark:bg-emerald-950 dark:text-emerald-200' : 'bg-zinc-100 text-zinc-700 dark:bg-zinc-800 dark:text-zinc-300'}`;
    $('[data-clear]', form).disabled = !set;
    $('input', form).value = '';          // une clé enregistrée n'est jamais réaffichée
  });
}

function openSettings(name, reason = '') {
  renderSettings();
  $('#settings-reason').textContent = reason;
  $('#settings-reason').classList.toggle('hidden', !reason);
  if (!$('#settings').open) $('#settings').showModal();
  if (name) $(`#secret-${name}`).focus();
}

$$('[data-secret]').forEach(form => {
  const name = form.dataset.secret;
  form.addEventListener('submit', e => {
    e.preventDefault();
    const value = $('input', form).value.trim();
    if (!value) return;
    if (!/^[\w.-]{20,300}$/.test(value)) return toastInSettings('Cette clé ne semble pas complète. Copie-la de nouveau.');
    try { localStorage.setItem(SECRET_KEYS[name], value); } catch { return toastInSettings('Ce navigateur bloque l’enregistrement (navigation privée ?).'); }
    renderSettings();
    toastInSettings('Clé enregistrée dans ce navigateur.');
  });
  $('[data-clear]', form).addEventListener('click', () => {
    try { localStorage.removeItem(SECRET_KEYS[name]); } catch { /* rien n'était enregistré */ }
    renderSettings();
    toastInSettings('Clé effacée de ce navigateur.');
  });
});
// La fenêtre de réglages passe au-dessus de la page, message temporaire compris
function toastInSettings(text) {
  $('#settings-reason').textContent = text;
  $('#settings-reason').classList.remove('hidden');
}
$('#open-settings').addEventListener('click', () => openSettings());
$('#close-settings').addEventListener('click', () => $('#settings').close());
$('#settings').addEventListener('click', e => { if (e.target === $('#settings')) $('#settings').close(); });

// ------------------------------------------------------------------ événements

const typing = {};
for (const key of ['q', 'place']) {
  $(`#${key}`).addEventListener('input', e => {
    clearTimeout(typing[key]);
    const value = e.target.value.trim();
    typing[key] = setTimeout(() => setFilters({ [key]: value }), 150);
  });
}
$$('[data-select]').forEach(s => s.addEventListener('change', () => setFilters({ [s.dataset.select]: s.value })));
$('#no-end').addEventListener('change', e => setFilters({ noEnd: e.target.checked }));
$('#toggle-filters').addEventListener('click', e => {
  const open = $('#filter-panel').classList.toggle('grid');
  $('#filter-panel').classList.toggle('hidden', !open);
  e.currentTarget.setAttribute('aria-expanded', open);
});
$('#reset').addEventListener('click', () => {
  Object.values(typing).forEach(clearTimeout);
  setFilters({ ...Radar.DEFAULT_FILTERS, sort: filters.sort });
});
$('#more').addEventListener('click', () => { shown += PAGE_SIZE; render(); });
$$('[data-filter]').forEach(group => group.addEventListener('click', e => {
  const b = e.target.closest('button');
  if (!b) return;
  const key = group.dataset.filter;
  setFilters({ [key]: key === 'score' ? Number(b.dataset.value) : b.dataset.value });
}));
$('#tabs').addEventListener('click', e => {
  const b = e.target.closest('[data-tab]');
  if (b) setTab(b.dataset.tab);
});
$('#result-count').addEventListener('click', e => {
  const b = e.target.closest('[data-goto]');
  if (b) setTab(b.dataset.goto);
});
$('#stats').addEventListener('click', e => {
  const b = e.target.closest('[data-stat]');
  if (!b) return;
  tab = 'offers';
  setFilters({ ...Radar.DEFAULT_FILTERS, sort: filters.sort, ...JSON.parse(b.dataset.stat) });
});

$('#list').addEventListener('click', e => {
  const id = e.target.closest('[data-id]')?.dataset.id;
  const job = id && (jobs.find(j => j.id === id) || tracking[id]?.job);
  if (!job) return;
  const mark = e.target.closest('[data-mark]')?.dataset.mark;
  if (mark) {
    const change = Radar.toggleMark(tracking, job, mark);
    setTracking(change.tracking);
    render();
    if (mark === 'hidden' && marked(id, 'hidden')) toast('Offre masquée.', () => setTracking(change.undo(tracking)));
    $(`[data-id="${CSS.escape(id)}"] [data-mark="${mark}"]`)?.focus();
  } else if (e.target.closest('[data-hide-company]')) {
    const change = Radar.toggleCompany(companies, job.company);
    setCompanies(change.companies);
    render();
    toast(`${job.company} : toutes les offres sont masquées.`, () => setCompanies(change.undo(companies)));
  } else if (e.target.closest('[data-summarize]')) {
    summarize(job);
  }
});
$('#hidden-companies').addEventListener('click', e => {
  const name = e.target.closest('[data-show-company]')?.dataset.showCompany;
  if (!name) return;
  setCompanies(Radar.toggleCompany(companies, name).companies);
  render();
});
// « error » ne remonte pas dans la page : on l'écoute à la descente
document.addEventListener('error', e => { if (e.target.matches?.('[data-logo]')) e.target.remove(); }, true);

$('#toast-undo').addEventListener('click', () => {
  const undo = toastUndo;
  hideToast();
  undo?.();
  render();
});
$('#toast').addEventListener('pointerenter', () => clearTimeout(toastTimer));
$('#toast').addEventListener('pointerleave', armToast);
$('#toast').addEventListener('focusin', () => clearTimeout(toastTimer));
$('#toast').addEventListener('focusout', armToast);

$('#refresh').addEventListener('click', refresh);
$('#collect').addEventListener('click', collect);
$('#theme').addEventListener('click', () => {
  const dark = document.documentElement.classList.toggle('dark');
  try { localStorage.setItem('radar.theme', dark ? 'dark' : 'light'); } catch { /* sans mémoire */ }
});
// Deux onglets ouverts : garder le même suivi
addEventListener('storage', e => {
  if (e.key === STORE_KEY) tracking = load(STORE_KEY, {});
  else if (e.key === COMPANIES_KEY) companies = load(COMPANIES_KEY, {});
  else return;
  render();
});

// ------------------------------------------------------------------ démarrage

tick();
setInterval(tick, 1000);
setInterval(() => { if (generatedAt && !$('#refresh').disabled) $('#updated').textContent = `Mis à jour ${ago(generatedAt)}`; }, 60_000);
render();
loadData().catch(() => {}).then(() => {
  const run = load(RUN_KEY, null);
  if (run?.startedAt) follow(run);
});
