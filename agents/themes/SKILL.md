---
name: themes
description: Llama RPC Farm dashboard theme system — how built-in and custom themes are defined, applied, persisted, and how to add/edit/delete them. Use when changing anything under Settings → Theme, theme tokens in style.css/app.js, or custom_themes.json.
area: ui/theming
files:
  - ui/static/app.js
  - ui/static/style.css
  - ui/templates/index.html
  - src/routes/ui_state.py
  - src/routes/settings.py
  - config/settings.yaml
  - tests/test_theme_contrast.py
---

# Themes — Llama RPC Farm theme system

Agent-focused reference for the **dashboard theme system** (Settings → Theme).
Read this before adding, editing, or removing a theme. It covers the two
independent theme kinds, every file that owns them, the token contract, and
exact recipes. Only non-obvious, verified facts.

> Scope: this is the **farm app** theme system. The public marketing site
> (`../llama-rpc-farm-site`) has its own unrelated "theme studio" in
> `main.js`/`index.html`. Do not mix the two — changing one never changes
> the other. (The site studio is cosmetic preview only, no persistence.)

---

## TL;DR mental model

There are **two kinds of themes**, with different storage and ownership:

1. **Built-in themes** — static, shipped in the repo.
   - Defined in **two places that must stay in sync**:
     - `ui/static/app.js` — the `THEMES` array (registry: id, name, CSS
       suffixes, swatch colors, optional genre).
     - `ui/static/style.css` — one `:root[data-theme="<id>-dark"] { … }` and
       one `:root[data-theme="<id>-light"] { … }` block per theme, each
       setting the full color-token set.
   - Selected by writing `document.documentElement.dataset.theme = "<id>-dark"`
     (or `-light`). No backend involved.
   - **Adding one needs no Python/backend change.**

2. **Custom themes** — user-built palettes, created at runtime in the UI.
   - Stored as JSON in `config/custom_themes.json` (git-ignored).
   - Applied as **inline CSS custom properties on `<html>`** over the base
     `:root` tokens; `data-theme="custom"`. No CSS regeneration.
   - Served by `src/routes/ui_state.py`. Ids are prefixed `custom:` in
     selection (`custom:<id>`).

Both kinds persist the *selection* (not the palette) in `localStorage` +
per-identity settings — see **Persistence** below.

---

## File map

| File | Role |
|---|---|
| `ui/static/style.css` | Base token block (`:root, :root[data-theme="dark"]`) **and** every built-in `:root[data-theme="<id>-dark"/"-light"]` block. Also the `.theme-*` UI classes. |
| `ui/static/app.js` | `THEMES` registry (~line 7777), apply logic (`applyTheme`, `currentTheme`, retired-id remap), custom-theme builder + grid (`renderThemeGrid`, `openThemeBuilder`, `saveThemeBuilder`, `deleteThemeBuilder`), `THEME_TOKENS`/`THEME_FX`/`THEME_DERIVED`, `derivedTokens`, `loadCustomThemes`. |
| `ui/templates/index.html` | Settings → Theme markup (~line 1281): `#theme-mode-seg`, `#theme-genre`, `#set-ribbons-mode`, `#set-theme-random`, `#theme-grid`, `#theme-builder-wrap` + inputs. |
| `src/routes/ui_state.py` | Custom-theme CRUD API + file persistence (`CUSTOM_THEMES_FILE`, `CUSTOM_THEME_TOKENS`, `CUSTOM_THEME_NUMERIC`). |
| `src/routes/settings.py` | `GET/POST /api/settings` — persists `theme_family` / `theme_mode`; per-key `ui:` write path for scoped identities. |
| `config/settings.yaml` | Farm-wide default selection (`theme_family`, `theme_mode`); per-key `access_keys.<key>.ui` override. |
| `tests/test_theme_contrast.py` | WCAG gate that parses every `:root[data-theme]` block. **Adding a built-in theme must pass this.** |

The marketing site (separate repo): `../llama-rpc-farm-site/{index.html,main.js}` —
unrelated studio, ignore unless asked to change the public page.

---

## Token contract

Every color in `style.css` comes from CSS custom properties. A theme is just
a set of overrides for these. Three token groups:

### 1. Color tokens (16) — every built-in block and every custom theme must set all

```
--bg --surface --raised --hover --inset
--border --border-soft --border-strong
--text --text-2 --muted
--accent --ribbon --ok --warn --bad
```

Canonical list in JS is `THEME_TOKENS` (app.js ~8092); canonical list for the
backend is `CUSTOM_THEME_TOKENS` (ui_state.py:21). **Keep these two identical.**

### 2. Derived tokens (8) — computed, never user-edited or stored as user input

`THEME_DERIVED` / `derivedTokens()` (app.js ~8067) derive these from the color
tokens so custom themes don't leave stale base colors behind:

```
--accent-dim --ribbon-dim --ok-dim --warn-dim --bad-dim
--header-blur --row-hover --bar-track
```

Built-in `style.css` blocks may set some of these explicitly; custom themes get
them computed. When you add a built-in theme, either set the `*-dim`,
`--header-blur`, `--row-hover` values yourself (matching the pattern in
neighboring blocks) or let the test/`derivedTokens` expectations guide you —
existing blocks set them explicitly.

### 3. Ribbon FX scalars (3) — numeric, not color

`THEME_FX` / `CUSTOM_THEME_NUMERIC`:

```
--ribbon-glow   (0–2,   default 1)
--ribbon-sat    (0–2.5, default 1)
--ribbon-alpha  (0.2–2.5, default 1)
```

Also in the base block: `--shadow`, spacing/`--s-*`, `--r-*`, `--font`,
`--mono` — these are **not** per-theme and are not part of the token contract.

---

## How selection & application work

`document.documentElement.dataset.theme` drives everything.

- **Built-in:** `applyTheme(family, mode)` (app.js ~8008) → sets
  `data-theme="<id>-dark"` or `"<id>-light"`, first calling
  `clearInlineTheme()` to drop any leftover custom inline props.
- **Custom:** family is `"custom:<id>"`. `applyTheme` resolves
  `customThemes[id]`, sets `data-theme="custom"`, then writes **every** token
  (`{...tokens, ...derivedTokens(tokens)}`) inline on `<html>`. Custom themes
  are **absolute palettes** — the Dark/Light toggle does not apply and its
  chips are disabled (`paintModeChips`).
- **Retired ids are remapped** in `applyTheme` (~8010):
  `mynecraft`→`obsidian`, `mocha`→`obsidian`, `cobalt`→`obsidian`,
  `fiery`→`ruby`, `wicked`→`topaz`. Keep this in mind before deleting/renaming
  a built-in id — add a remap so old stored selections don't break.

`currentTheme()` defaults to `"nord"`; `currentMode()` defaults to `"dark"`.
Boot order (app.js ~8424): paint from `localStorage` instantly → `loadCustomThemes()`
→ `GET /api/settings` and `applyServerUiSettings()` (backend selection wins if
another browser changed it). **Never POST settings during boot.**

### Genres (built-in only)

`THEMES` entries may carry `genre`; missing = `"geology"` (`THEME_GENRE_DEFAULT`).
The Genre `<select>` filters which swatches `renderThemeGrid()` shows. Genres in
use: `geology`, `retro`, `shows`, `books`, `famous`. Genre is stored only in
`localStorage["theme-genre"]` (not sent to the backend).

### Background / ribbons (separate from theme palette)

`RIBBON_MODES` (app.js ~10421) + `applyRibbons()` pick an animated backdrop
(Ribbons, Starfield, Point Map, Topography, Dot Matrix, Hex Mesh, Floating
Shapes, Voronoi, Circuit Board, None). It reuses the theme's `--ribbon`,
`--ribbon-glow/sat/alpha`, so a theme looks different per backdrop. Stored in
`localStorage["ui-ribbons-mode"]` (+ legacy `ui-ribbons`) and persisted as
`ribbon_mode` / `ribbon_random` in settings. This is **not** part of a theme's
color palette.

---

## Recipes

### A. Add a new built-in theme

1. **Pick an id** — lowercase `[a-z0-9]` + hyphens, unique. Choose a genre
   (or leave off for `geology`) and a display name.
2. **Add the registry entry** to `THEMES` in `ui/static/app.js`. Every entry
   uses `id`, `name`, `dark: "<id>-dark"`, `light: "<id>-light"`,
   `swatch: [bg, accent, ribbon]`, optional `genre`:
   ```js
   { id: "mytheme", name: "My Theme", genre: "geology",
     dark: "mytheme-dark", light: "mytheme-light",
     swatch: ["#101418", "#5fd0ff", "#c08bff"] },
   ```
3. **Add two CSS blocks** in `ui/static/style.css`, next to the other curated
   pairs, setting the full 16 color tokens (+ the `*-dim`/`--header-blur`/
   `--row-hover`/`--shadow` values, matching neighbors):
   ```css
   :root[data-theme="mytheme-dark"] { --bg: …; --surface: …; /* …all tokens */ }
   :root[data-theme="mytheme-light"] { --bg: …; --surface: …; /* …all tokens */ }
   ```
   Copy the shape from an existing block (e.g. `nord-dark` at style.css:63).
   Both variants are required; the Dark/Light toggle depends on them.
4. **Run the contrast gate** (mandatory — CI enforces it):
   ```bash
   .venv/bin/python -m pytest tests/test_theme_contrast.py
   ```
   Thresholds: `--text`/`--text-2` on `--bg`/`--surface`/`--raised` ≥ 4.5:1;
   `--muted`/`--accent`/`--ok`/`--warn`/`--bad` on `--bg`/`--surface` ≥ 3:1.
   Fix the hex values, never the test thresholds.
5. **Verify JS parses:** `node --check ui/static/app.js`.
6. No backend change, no restart of Python required for CSS/JS. `style.css`
   and `app.js` are cache-busted by `?v={{ asset_v }}` (mtime+boot), but do a
   hard refresh after restarting the UI.
7. If this is a user-facing change, sync docs + the sibling site per
   `AGENTS.md` ("CLI, docs, and public-site sync").

### B. Edit an existing built-in theme

- **Colors:** edit its `:root[data-theme="<id>-dark"/"-light"]` block in
  `style.css`. Re-run the contrast test.
- **Name / swatch / genre:** edit the matching `THEMES` entry only (the CSS
  suffix stays `<id>-dark`).
- Do **not** rename the `id` casually — that is the persisted `theme_family`.
  If you must, add a remap in `applyTheme` (see the retired-id list).

### C. Retire / replace a built-in theme

Two acceptable approaches:
- **Keep the id, restyle it** (safest for existing users), or
- **Remove the id and add a remap** in `applyTheme`:
  `if (family === "old-id") family = "new-id";` before the lookup. Then remove
  the `THEMES` entry and both CSS blocks. Old saved selections migrate on load.

### D. Add a custom theme (end user / no code)

- **In the UI:** Settings → Theme → **Custom…** (the `+` tile) or open the
  **Build a custom theme** panel. Pick a starting point, adjust color wheels and
  FX sliders (live preview), name it, **Save theme**. It is written to
  `config/custom_themes.json` and becomes active as `custom:<id>`.
- **Via API** (what the UI calls):
  ```
  GET    /api/themes/custom            -> {"themes": {id: {name, tokens}}}
  POST   /api/themes/custom            body {id?, name, tokens}  (create/replace)
  DELETE /api/themes/custom/{id}
  ```
  `POST` validation (ui_state.py): id derives from name if omitted;
  id must match `[a-z0-9][a-z0-9-]{0,31}`; **all 16 color tokens required**,
  each `#rrggbb`; **all 3 numeric FX tokens required** (0–2.5). Unknown tokens
  are rejected (`400`). Missing tokens reject with the list.

### E. Edit an existing custom theme

- UI: click the pen icon on the custom swatch → change colors → Save (same
  `id` replaces in place). Or `POST /api/themes/custom` with the existing `id`.
- **Direct file edit:** `config/custom_themes.json` is
  `{id: {"name": str, "tokens": {css-var: "#hex"|number-string}}}`. Editing it
  by hand is allowed — `_load_custom_themes()` re-reads the file on every GET
  (no in-memory cache). Reload the browser to see it. Keep the token contract.

### F. Delete a custom theme

- UI: open it in the builder → **Delete** (two-click arm; browsers block native
  `confirm()`).
- API: `DELETE /api/themes/custom/{id}` → `404` if missing.
- If the deleted theme was active, the client falls back to `nord`
  (`deleteThemeBuilder`). The builder button is hidden for new drafts.

---

## Persistence (selection state)

- **Browser-local, instant paint** (`localStorage`):
  `ui-theme-family` (`<id>` or `custom:<id>`), `ui-theme-mode` (`dark`/`light`),
  `ui-ribbons-mode`, `ui-ribbons`, `ui-theme-random`, `theme-genre`.
- **Server-side** (`config/settings.yaml`): `theme_family`, `theme_mode`,
  `ribbon_mode`, `ribbon_random`. Written by `POST /api/settings`.
- **Per-identity**: scoped (non-admin) keys store theme choices in their own
  `access_keys.<key>.ui` block, **not** the shared file
  (`settings.py` ~223). `GET /api/settings` overlays `theme_family`/
  `theme_mode`/`ribbon_mode`/`ribbon_random` from that `ui:` block for the
  caller. This is why theme choice is per-key, not farm-wide, for non-admins.
- **Custom palettes** are farm-wide: `config/custom_themes.json` (git-ignored),
  not per-identity.

## Gotchas

- **Registry and CSS must agree.** A `THEMES` entry with no `<id>-dark`/
  `<id>-light` blocks falls back to `THEMES[0]` for the palette but still shows
  in the grid — silent breakage.
- **Both variants required.** Light mode uses `<id>-light`; a missing light
  block makes light mode render the base `:root` (looks wrong, not an error).
- **Custom themes are absolute.** Don't try to make the mode toggle affect
  `custom:*` — `paintModeChips` deliberately disables it.
- **Don't drop derived tokens on customs.** Setting only the 16 color tokens is
  correct; `derivedTokens()` fills the rest. If you add a new *derived* token,
  add it to both `THEME_DERIVED`/`derivedTokens` **and** the base `:root` block,
  or customs will keep a stale base value (the historical "looks like nord"
  bug).
- **Custom seed reads `style.css` directly** (`seedTokensFrom` fetches
  `/static/style.css` and regex-extracts `<id>-dark`). If you change the block
  format/quoting, update that regex (`app.js` ~8173).
- **Builder locks the picker** while a draft is open (`.theme-locked`); a draft
  previews by painting `data-theme="custom"` inline. Save/Cancel unlock. The
  `<summary>` is a second entry point — opening it starts a new draft.
- **Genre filter hides swatches.** A theme whose `genre` is not the selected
  genre will not appear in the grid until the Genre filter matches.
- **No Python restart** for theme CSS/JS/palette changes; frontend assets are
  cache-busted by `asset_v`. Backend changes to `ui_state.py`/`settings.py`
  **do** require `./restart.sh --ui` (no hot reload).
- **Validation is strict by design.** `POST /api/themes/custom` rejects any
  token outside the contract and any non-`#rrggbb` color — do not loosen it;
  the inline writer trusts it.

## Verify

```bash
.venv/bin/python -m pytest tests/test_theme_contrast.py   # built-in palette gate
.venv/bin/python -m py_compile src/routes/ui_state.py      # if backend touched
node --check ui/static/app.js                              # if JS touched
```

Manual: Settings → Theme, cycle a built-in through dark/light, pick a genre,
build/save/adjust/delete a custom theme, reload to confirm persistence, and
confirm the deleted-active theme falls back to `nord`.
