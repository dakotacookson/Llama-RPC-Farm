---
name: public-site
description: The sibling static marketing site repository (index/docs/theme studio, live Markdown docs viewer, release-driven downloads) deployed with GitHub Pages. Load when mirroring user-facing changes to the public site, editing its nav/install/docs pages, or when a feature needs marketing/docs-site coverage.
area: infra
files:
  - ../llama-rpc-farm-site/index.html
  - ../llama-rpc-farm-site/docs.html
  - ../llama-rpc-farm-site/docs.js
  - ../llama-rpc-farm-site/main.js
  - ../llama-rpc-farm-site/styles.css
  - ../llama-rpc-farm-site/docs.css
  - ../llama-rpc-farm-site/README.md
  - ../llama-rpc-farm-site/assets/
  - ../llama-rpc-farm-site/.github/workflows/pages.yml
---

# Public site (sibling repo)
## What it is

A **separate repository** at `../llama-rpc-farm-site`, hosted with
GitHub Pages from the repo root. No backend, no build step, no framework
(`../llama-rpc-farm-site/README.md:4-11`). It must mirror user-facing changes
from the main repo (`AGENTS.md:74-77`).

> The site's "theme studio" is **unrelated** to the farm app's theme system.
> Changing one never changes the other. Do not try to sync them
> (`agents/themes/SKILL.md` scope note).

## Ownership map

| File | Owns |
|---|---|
| `index.html` | Marketing page: hero, platform/features/addons, theme-studio section, quickstart, farm downloads, agent downloads, CLI showcase. |
| `main.js` | Dot-matrix backdrop, nav, theme-studio palette/background preview, download/release resolution. |
| `docs.html` | Docs viewer shell + **manual sidebar navigation**. |
| `docs.js` | Fetches Markdown from the main repo's `docs/` at runtime and renders it. |
| `styles.css` | Marketing site styles. |
| `docs.css` | Docs viewer styles. |
| `README.md` | Repo description + deploy instructions. |
| `assets/` | Logo, favicon, screenshots, `marked.min.js` (with license). |
| `.github/workflows/pages.yml` | Pages build/deploy on push to `main`. |

Single sources of truth: the main repo's `docs/*.md` are the content source
for `docs.js`; `index.html` is the source for marketing copy.

## Invariants & traps

- **Separate repo, separate commit/push.** Changes here deploy independently
  on push to this repo's `main` (`../llama-rpc-farm-site/.github/workflows/pages.yml:3-5`).
  Never assume a main-repo commit publishes the site.
- **Downloads resolve from the latest GitHub release at runtime**, ignoring
  the asset-less `main-latest` pointer (`README.md:8`); buttons use
  `data-download` keys (`index.html:529-596`, `615-696`). Do not hard-code
  asset URLs that break release naming.
- **The docs viewer pulls from `main`**, not a local copy:
  `docs.js:5-7` builds raw GitHub URLs from
  `dakotacookson/Llama-RPC-Farm` / `main` / `docs/`. A doc that is not on
  `main` will not render.
- **`docs.html` nav is manual and easy to miss.** Each link is a
  `data-doc="<slug>"` entry grouped under Getting started / Using the farm /
  Farm addons / Under the hood / Reference (`docs.html:69-121`). Adding a
  doc page without adding a nav link leaves it discoverable only by the
  auto-enhancement path.
- **`docs.js` auto-enhances from `docs/README.md` and the GitHub contents
  API** (`docs.js:114-155`): it parses the README index table and appends
  missing docs. This is a fallback, not a replacement for explicit nav/
  grouping — update `docs.html` for anything important.
- **The theme studio is cosmetic preview only, no persistence**
  (`index.html:409-460`, `main.js:350+`). Do not wire it to
  `config/custom_themes.json` or the app's theme APIs.
- **One-line install snippets must match the main repo scripts.**
  `index.html` embeds quickstart/agent commands (`index.html:503`,
  `709`); a renamed script or flag requires editing both repos.
- **No build step**: editing files and pushing is the deploy. Local preview
  is `python3 -m http.server 8080` (`README.md:13-19`).
- **Do not copy proprietary/secret content into the site.** Use the same
  generic examples as the docs (fake IPs/MACs/keys).

## Recipes

### Mirror a user-facing feature

1. Decide which `index.html` sections change (features, addons, CLI,
   install/download, platform, FAQ-like copy).
2. Update `index.html`; update `main.js` only if behavior/data is involved.
3. If a doc page is new: it exists in the main repo `docs/`, add a
   `data-doc` link to `docs.html`, and confirm the main `docs/README.md`
   table lists it (the viewer parses that table).
4. Update this repo's `README.md` feature summary if the site scope changed.
5. Commit and push this repo separately; verify the Pages workflow succeeds.

### Change downloads / release assets

1. Keep button `data-download` keys aligned with whatever `main.js` resolves.
2. Check all platform cards (Linux x64/arm64, macOS, Windows, source) and the
   agent equivalents (`index.html:529-696`).
3. Confirm names match the main repo's release asset naming
   (`docs/release.md:50-61`).

### Change the docs viewer

1. Edit `docs.html` nav and/or `docs.js` fetch/render logic.
2. Keep the raw URL base pointed at the main repo's `main` branch.
3. Test locally with `python3 -m http.server 8080` and click through several
   docs, including one with images and one added to the README table.
4. Run `node --check docs.js` and `node --check main.js`.

### Edit the theme studio

1. Only touch `index.html` theme section, `main.js` theme functions, and
   related CSS.
2. It is a preview; do not add persistence or app-theme coupling.

## Persistence / config / secrets

- No storage, cookies, or backend. All state is in-page JS.
- Content is static HTML/JS/CSS plus `assets/`. No secrets.
- Release/download links point at the public GitHub releases of the main
  repo.

## Verify

```bash
cd ../llama-rpc-farm-site
node --check main.js
node --check docs.js
python3 -m http.server 8080   # manual: index, theme studio, docs nav, downloads
```

In the main repo, confirm the doc slug exists and is indexed:

```bash
ls docs/<topic>.md
grep -n "<topic>" docs/README.md
```
## Sync obligations

This repo is the public-site half of the main repo's sync rule
(`AGENTS.md:74-77`); the other halves are the main repo docs and `farmctl`.
Update all three and push this repository separately. See `docs-site-sync`.
