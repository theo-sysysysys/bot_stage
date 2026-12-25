'use strict';

const PAGE_SIZE = 40;
const DAY = 864e5;
const STORE_KEY = 'radar.tracking';
const FILTERS_KEY = 'radar.filters';
const DEFAULT_FILTERS = { q: '', zone: '', period: '', score: 0, company: '', sort: 'score', fresh: false };

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const fold = s => String(s ?? '').normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase();
const safeUrl = u => (/^https?:\/\//i.test(u) ? u : '#');

// ------------------------------------------------------------------ stockage local

function load(key, fallback) {
  try { return JSON.parse(localStorage.getItem(key)) ?? fallback; } catch { return fallback; }
}
function save(key, value) {
  try { localStorage.setItem(key, JSON.stringify(value)); } catch { /* navigation privée : le suivi reste en mémoire */ }
}

// {id: {favorite?, applied?, hidden?: date ISO, job: copie de l'offre}} : la copie garde l'offre visible après son retrait
let tracking = load(STORE_KEY, {});
let jobs = [];
let health = null;
let filters = { ...DEFAULT_FILTERS, ...load(FILTERS_KEY, {}) };
let tab = 'offers';
let shown = PAGE_SIZE;

const marked = (id, what) => Boolean(tracking[id]?.[what]);
const isFresh = j => Boolean(j.fresh_at) && Date.now() - Date.parse(j.fresh_at) < 2 * DAY;

function toggleMark(id, what) {
  const job = jobs.find(j => j.id === id) || tracking[id]?.job;
  if (!job) return;
  const entry = { ...tracking[id] };
  if (entry[what]) delete entry[what]; else entry[what] = new Date().toISOString();
  if (entry.favorite || entry.applied || entry.hidden) {
    const { _text, ...copy } = job;
    tracking[id] = { ...entry, job: copy };
  } else {
    delete tracking[id];
  }
  save(STORE_KEY, tracking);
}

// ------------------------------------------------------------------ dates

const relative = new Intl.RelativeTimeFormat('fr', { numeric: 'auto' });
function ago(iso) {
  const t = Date.parse(iso);
  if (!t) return '';
  const diff = t - Date.now();
  if (Math.abs(diff) < 36e5) return relative.format(Math.round(diff / 6e4), 'minute');
  if (Math.abs(diff) < DAY) return relative.format(Math.round(diff / 36e5), 'hour');
  if (Math.abs(diff) < 45 * DAY) return relative.format(Math.round(diff / DAY), 'day');
  return new Date(t).toLocaleDateString('fr-FR', { day: 'numeric', month: 'short', year: 'numeric' });
}

// ------------------------------------------------------------------ filtrage

function visibleJobs() {
  if (tab !== 'offers') {
    const active = new Map(jobs.map(j => [j.id, j]));
    return Object.entries(tracking)
      .filter(([, e]) => e[tab])
      .sort(([, a], [, b]) => b[tab].localeCompare(a[tab]))
      .map(([id, e]) => active.get(id) || { ...e.job, gone: true });
  }
  const words = fold(filters.q).split(/\s+/).filter(Boolean);
  const list = jobs.filter(j =>
    !marked(j.id, 'hidden') &&
    (!filters.zone || j.zone === filters.zone) &&
    (!filters.period || j.rentree_2027) &&
    (!filters.fresh || isFresh(j)) &&
    j.score >= filters.score &&
    (!filters.company || j.company === filters.company) &&
    words.every(w => j._text.includes(w)));
  // « Plus de 30 jours » : date inconnue, au plus tard 30 jours avant la découverte
  const date = j => (Date.parse(j.fresh_at || j.first_seen) || 0) - (j.published_approx ? 30 * DAY : 0);
  return list.sort(filters.sort === 'recent'
    ? (a, b) => date(b) - date(a) || b.score - a.score
    // À score égal : total de points non plafonné, puis rentrée 2027, puis PACA, puis les plus récentes
    : (a, b) => b.score - a.score || (b.score_points || 0) - (a.score_points || 0) || b.rentree_2027 - a.rentree_2027
        || (b.zone === 'PACA') - (a.zone === 'PACA') || date(b) - date(a));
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
  <article data-id="${esc(j.id)}" class="flex flex-col rounded-xl border border-zinc-200 bg-white p-4 dark:border-zinc-800 dark:bg-zinc-900 ${j.gone ? 'opacity-70' : ''}">
    <div class="flex items-start justify-between gap-3">
      <div class="min-w-0">
        <p class="text-sm text-zinc-600 dark:text-zinc-400"><span class="font-semibold text-zinc-800 dark:text-zinc-200">${esc(j.company)}</span> · ${esc(j.sector)}</p>
        <h2 class="mt-0.5 break-words font-semibold leading-snug">
          <a href="${esc(safeUrl(j.url))}" target="_blank" rel="noopener noreferrer" class="hover:underline focus-visible:outline focus-visible:outline-2 focus-visible:outline-brand-500">${esc(j.title)}</a>
        </h2>
      </div>
      <span class="shrink-0 rounded-lg px-2 py-1 text-sm font-bold tabular-nums ${scoreClass(j.score)}" title="Score de compatibilité">${esc(String(j.score).replace('.', ','))}<span class="font-normal">/10</span></span>
    </div>
    <p class="mt-1.5 break-words text-sm text-zinc-600 dark:text-zinc-400">${esc([j.location, j.duration].filter(Boolean).join(' · '))}</p>
    <div class="mb-4 mt-3 flex flex-wrap items-center gap-1.5">
      ${j.gone ? tag('Offre retirée', 'bg-red-100 text-red-900 dark:bg-red-950 dark:text-red-200') : ''}
      ${!j.gone && isFresh(j) ? tag('Nouveau', 'bg-emerald-100 text-emerald-900 dark:bg-emerald-950 dark:text-emerald-200') : ''}
      ${start}${tag(zoneText, zoneCls)}${old}${unverified}
    </div>
    <div class="mt-auto flex flex-wrap items-center gap-1.5 border-t border-zinc-100 pt-3 dark:border-zinc-800">
      ${action('favorite', '⭐', 'Favori', 'Favori')}
      ${action('applied', '✅', 'Postulé', 'Postulé')}
      ${action('hidden', '🗑️', 'Réafficher', 'Masquer')}
      <a class="action" href="${esc(claudeLink(j))}" target="_blank" rel="noopener noreferrer" title="Rédiger la candidature avec Claude">✨ Lettre</a>
      <span class="ml-auto text-xs text-zinc-500 dark:text-zinc-400">${esc(published)}</span>
    </div>
  </article>`;
}

const EMPTY = {
  offers: 'Aucune offre ne correspond à ces filtres.',
  favorite: 'Aucun favori. Marque une offre avec ⭐ pour la retrouver ici.',
  applied: 'Aucune candidature. Marque une offre « Postulé » pour la suivre ici.',
  hidden: 'Aucune offre masquée.',
};

function renderStats() {
  const visible = jobs.filter(j => !marked(j.id, 'hidden'));
  const stats = [
    ['Offres actives', visible.length, {}],
    ['Offres PACA 💙💙', visible.filter(j => j.zone === 'PACA').length, { zone: 'PACA' }],
    ['Rentrée 2027 🎯', visible.filter(j => j.rentree_2027).length, { period: 'target' }],
    ['Nouvelles < 48 h', visible.filter(isFresh).length, { fresh: true, sort: 'recent' }],
  ];
  $('#stats').innerHTML = stats.map(([label, n, f]) => `
    <button class="stat" data-stat="${esc(JSON.stringify(f))}">
      <span class="block text-2xl font-bold tabular-nums sm:text-3xl">${n.toLocaleString('fr-FR')}</span>
      <span class="text-sm text-zinc-600 dark:text-zinc-400">${label}</span>
    </button>`).join('');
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
  $$('#tabs [data-tab]').forEach(b => b.setAttribute('aria-selected', b.dataset.tab === tab));
  for (const what of ['favorite', 'applied', 'hidden']) {
    $(`[data-count="${what}"]`).textContent = Object.values(tracking).filter(e => e[what]).length;
  }
  $('[data-count="health"]').textContent = health ? health.summary.error : '–';
  renderStats();
  $('#offers-view').classList.toggle('hidden', isHealth);
  $('#health-view').classList.toggle('hidden', !isHealth);
  if (isHealth) return renderHealth();

  $('#filters').classList.toggle('hidden', tab !== 'offers');
  $('#q').value = filters.q;
  $('#sort').value = filters.sort;
  $('#company').value = filters.company;
  $$('[data-filter]').forEach(group => $$('button', group).forEach(b =>
    b.setAttribute('aria-pressed', b.dataset.value === String(filters[group.dataset.filter]))));

  const list = visibleJobs();
  const filtered = tab === 'offers' && Object.keys(DEFAULT_FILTERS).some(k => k !== 'sort' && filters[k] !== DEFAULT_FILTERS[k]);
  $('#reset').classList.toggle('hidden', !filtered);
  $('#result-count').textContent = `${list.length.toLocaleString('fr-FR')} offre${list.length > 1 ? 's' : ''}`
    + (tab === 'offers' && filters.fresh ? ' de moins de 48 h' : '');
  $('#list').innerHTML = list.slice(0, shown).map(card).join('')
    || `<p class="col-span-full py-12 text-center text-zinc-600 dark:text-zinc-400">${EMPTY[tab]}</p>`;
  const rest = list.length - shown;
  $('#more').classList.toggle('hidden', rest <= 0);
  $('#more').textContent = `Afficher ${Math.min(rest, PAGE_SIZE)} offres de plus`;
}

function setFilters(patch) {
  filters = { ...filters, ...patch };
  shown = PAGE_SIZE;
  save(FILTERS_KEY, filters);
  render();
}

function setTab(next) {
  tab = next;
  shown = PAGE_SIZE;
  render();
}

// ------------------------------------------------------------------ événements

let typing;
$('#q').addEventListener('input', e => {
  clearTimeout(typing);
  const q = e.target.value;
  typing = setTimeout(() => setFilters({ q }), 120);
});
$('#company').addEventListener('change', e => setFilters({ company: e.target.value }));
$('#sort').addEventListener('change', e => setFilters({ sort: e.target.value }));
$('#reset').addEventListener('click', () => setFilters({ ...DEFAULT_FILTERS, sort: filters.sort }));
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
$('#stats').addEventListener('click', e => {
  const b = e.target.closest('[data-stat]');
  if (!b) return;
  tab = 'offers';
  setFilters({ ...DEFAULT_FILTERS, sort: filters.sort, ...JSON.parse(b.dataset.stat) });
});
$('#list').addEventListener('click', e => {
  const b = e.target.closest('[data-mark]');
  if (!b) return;
  const id = b.closest('[data-id]').dataset.id;
  toggleMark(id, b.dataset.mark);
  render();
  $(`[data-id="${CSS.escape(id)}"] [data-mark="${b.dataset.mark}"]`)?.focus();
});
$('#theme').addEventListener('click', () => {
  const dark = document.documentElement.classList.toggle('dark');
  try { localStorage.setItem('radar.theme', dark ? 'dark' : 'light'); } catch { /* sans mémoire */ }
});
// Deux onglets ouverts : garder le même suivi
addEventListener('storage', e => {
  if (e.key === STORE_KEY) { tracking = load(STORE_KEY, {}); render(); }
});

// ------------------------------------------------------------------ démarrage

async function fetchJson(path) {
  const r = await fetch(path, { cache: 'no-cache' });
  if (!r.ok) throw new Error(`${path} : HTTP ${r.status}`);
  return r.json();
}

(async () => {
  const [offers, report] = await Promise.allSettled([fetchJson('jobs.json'), fetchJson('health.json')]);
  if (report.status === 'fulfilled') health = report.value;
  if (offers.status === 'rejected') {
    $('#updated').textContent = 'Les offres n’ont pas pu être chargées. Recharge la page dans un instant.';
    console.error(offers.reason);
  } else {
    jobs = offers.value.jobs.map(j => ({ ...j, _text: fold(`${j.title} ${j.company} ${j.sector} ${j.location} ${j.zone}`) }));
    $('#updated').textContent = `Mis à jour ${ago(offers.value.generated_at)}`;
    const companies = [...new Set(jobs.map(j => j.company))].sort((a, b) => a.localeCompare(b, 'fr'));
    $('#company').insertAdjacentHTML('beforeend', companies.map(c => `<option value="${esc(c)}">${esc(c)}</option>`).join(''));
    if (filters.company && !companies.includes(filters.company)) filters.company = '';
  }
  render();
})();
