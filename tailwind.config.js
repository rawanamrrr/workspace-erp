/*
 * Tailwind build for the whole system  ->  static/css/app.css   (npm run css)
 *
 * The pages used to load the 407 KB "Play" build of Tailwind, which works out the CSS
 * inside the browser on every page load and again on every DOM change. This compiles the
 * same Tailwind version (3.4.17) once, ahead of time, so the browser just reads a small
 * cached stylesheet.
 *
 * RULE FOR TEMPLATES: write class names in full. `bg-${color}-50` cannot be seen by the
 * build; either write both full names or add them to `safelist` below.
 * After adding classes that were never used before, run `npm run css`.
 */
const fs = require('fs');
const path = require('path');
const colors = require('tailwindcss/colors');
const plugin = require('tailwindcss/plugin');

// --- Brand colour (Settings > ui_color_theme) --------------------------------------------
// These families are all treated as "the primary colour" by the templates. They are built
// on CSS variables so templates/base.html can re-skin the site by overriding the variables
// (it used to rebuild the whole stylesheet in the browser instead). The defaults below are
// Tailwind's own colours, so with no theme chosen nothing changes.
const THEMED = ['teal', 'indigo', 'emerald', 'green', 'blue', 'purple', 'cyan', 'sky'];
const SHADES = ['50', '100', '200', '300', '400', '500', '600', '700', '800', '900'];

const rgb = (hex) => {
  const n = parseInt(hex.slice(1), 16);
  return `${(n >> 16) & 255} ${(n >> 8) & 255} ${n & 255}`;
};

const themedColors = {};
const defaultVars = {};
for (const family of THEMED) {
  themedColors[family] = {};
  for (const shade of SHADES) {
    defaultVars[`--c-${family}-${shade}`] = rgb(colors[family][shade]);
    themedColors[family][shade] = `rgb(var(--c-${family}-${shade}) / <alpha-value>)`;
  }
}

// --- Where class names are written -------------------------------------------------------
// Templates, plus the Python of every Django app (views/models return class names too).
const SKIP = new Set(['venv', 'node_modules', 'dist', 'build', 'build_pyi', 'static',
  'staticfiles', 'media', 'backups', 'logs', 'installer_output', 'templates']);
const appPython = fs.readdirSync(__dirname, { withFileTypes: true })
  .filter((d) => d.isDirectory() && !d.name.startsWith('.') && !SKIP.has(d.name)
    && fs.existsSync(path.join(__dirname, d.name, '__init__.py')))
  .map((d) => `./${d.name}/**/*.py`);

module.exports = {
  content: ['./templates/**/*.html', ...appPython],
  safelist: [
    // templates/sales/pos.html builds these as `bg-${unitColor}-50` (teal | indigo)
    'bg-teal-50', 'text-teal-700', 'border-teal-100',
    'bg-indigo-50', 'text-indigo-700', 'border-indigo-100',
  ],
  theme: {
    extend: { colors: themedColors },
  },
  plugins: [
    plugin(({ addBase }) => addBase({ ':root': defaultVars })),
  ],
};
