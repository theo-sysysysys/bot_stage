'use strict';
// Chargé avant le premier affichage, pour éviter un flash du mauvais thème
try {
  const saved = localStorage.getItem('radar.theme');
  const dark = saved ? saved === 'dark' : matchMedia('(prefers-color-scheme: dark)').matches;
  document.documentElement.classList.toggle('dark', dark);
} catch { /* stockage bloqué : thème clair */ }

tailwind.config = {
  darkMode: 'class',
  theme: { extend: {
    fontFamily: { sans: ['Inter', 'ui-sans-serif', 'system-ui', '-apple-system', 'Segoe UI', 'sans-serif'] },
    colors: { brand: { 50: '#fffbea', 200: '#ffe98a', 400: '#ffcd00', 500: '#f2b800', 700: '#8a6500' } },
  } },
};
