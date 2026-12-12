# Llama RPC Farm — UI Design Guide

The Farm UI is a dense operator console written in vanilla HTML, CSS, and
JavaScript. There is no frontend build step. This guide describes the patterns
the current UI already uses so new screens and controls stay consistent.

Primary files:

- `ui/templates/index.html` — page shell, tabs, dialogs, static structure.
- `ui/static/style.css` — tokens, layout, cards, chips, forms, states.
- `ui/static/app.js` — behavior, rendering, polling, API calls.
- `ui/static/board.js` — Kanban board surface.

## 1. Design principles

1. **Density with breathing room.** Operator screens show a lot of state, but
   every card, row, and control keeps clear spacing and a readable hierarchy.
2. **Layered surfaces.** Use the existing surface ladder instead of flat white
   boxes: page background → surface → raised → hover/inset.
3. **One accent, semantic status colors.** Accent is for selection and primary
   action. Green/yellow/red are only for success/warning/failure.
4. **Controls look like controls.** Selection is a chip or segmented control.
   Do not use a radio button or raw checkbox for a binary UI state such as
   "Isolated memory"; use the `.hw-chip` pattern.
5. **State is always visible.** Active tab, selected chip, current model,
   connection status, and destructive actions must be visually obvious.
6. **No new framework.** Use existing HTML, CSS, and helper functions.

## 2. Tokens

Use the CSS variables in `:root`. Do not hard-code colors or spacing in new
components.

```css
/* surfaces */
--bg, --surface, --raised, --hover, --inset

/* lines */
--border, --border-soft, --border-strong

/* text */
--text        /* primary */
--text-2      /* secondary */
--muted       /* hints, metadata */

/* semantics */
--accent, --accent-dim
--ok, --ok-dim
--warn, --warn-dim
--bad, --bad-dim

/* spacing: 8pt scale */
--s-1 4px  --s-2 8px  --s-3 12px  --s-4 16px
--s-5 24px --s-6 32px --s-7 48px

/* radius */
--r-sm 8px  --r-md 12px  --r-lg 16px  --r-full 999px

/* type */
--font  /* Inter, system-ui */
--mono  /* JetBrains Mono, ui-monospace */
```

Themes override only token values. Components must work in every theme
because they consume tokens, not literal colors.

## 3. Page shell

- Fixed sidebar for primary navigation; grouped, collapsible sections.
- Main content owns its own scroll; never make the whole page scroll when a
  panel can scroll internally.
- Every tab starts with a compact hero row: icon, title, one-line description,
  status indicator, and primary actions.
- Use `.tab` for tab panels and the existing `data-tab` wiring. Do not invent a
  second navigation mechanism.
- Utility actions (refresh, copy URL, export) belong in the hero row, not
  buried below a list.

## 4. Typography

- Headings: primary text, 1.2–1.4em for page titles, bold but not oversized.
- Body: `--text`; secondary explanation: `--text-2`; metadata: `--muted`.
- Monospace for commands, paths, logs, IDs, endpoints, and generated scripts.
- Keep prose short. Use `.hint` for explanatory text and avoid paragraph walls.
- Code and command output belong in `.log-box` or a fenced code block, never in
  normal body text.

## 5. Buttons

Base:

```html
<button class="small"><i class="fa-solid fa-rotate"></i> Refresh</button>
```

Rules:

- `.small` is the default for toolbar/list actions.
- Primary action: accent treatment; one per panel or dialog.
- Destructive action: use the existing danger treatment and require an in-app
  confirmation.
- Include an icon when it improves scanning; keep the label when the icon is
  not universally understood.
- Disabled buttons must be visually muted and non-interactive.
- Never use browser `confirm()` or `prompt()` for Farm UI actions.

## 6. Chips and selectable state

Chips are the standard control for filters, multi-select, toggles, and
segmented choices.

```html
<button type="button" class="hw-chip active" aria-pressed="true">
  <i class="fa-solid fa-shield-halved"></i>
  <span class="chip-name">Isolated memory</span>
</button>
```

Rules:

- **Selected state:** add `.active` and set `aria-pressed="true"`.
- **Unselected state:** no `.active`, `aria-pressed="false"`.
- **Do not** place a radio or checkbox inside a chip unless the chip is a
  multi-select grid where the existing card pattern explicitly calls for it.
- Binary settings (isolated/shared, enabled/disabled) are chips, not radio
  groups.
- Keep the label stable; the `active` state carries the value. If the label
  must change, keep both labels one or two words and parallel.
- Chips wrap rather than shrinking below a readable width.

Chip anatomy:

```html
<button type="button" class="hw-chip active">
  <i class="fa-solid fa-check"></i>
  <span class="chip-name">Selected</span>
  <span class="chip-sub">Optional metadata</span>
</button>
```

## 7. Cards

Cards group related state and actions on a layered surface.

- Use `.card` for panels and `.skill-card` / existing list-card pattern for
  repeatable rows.
- Card header: icon, title, ID/metadata chips, primary actions on the right.
- Card body: description, status, and secondary details.
- Do not nest cards deeply. Use rows, dividers, or inset surfaces instead.
- Long lists scroll inside their panel.

## 8. Forms

- Label every input; place the label above the field when the form is dense.
- Use the existing input, select, textarea, and `.small` styles.
- Group related fields in a row with `gap: 8px` and `flex-wrap: wrap`.
- Placeholder text is a hint, not a replacement for a label.
- Validate on the server and show the exact error near the action.
- Destructive changes require an explicit confirmation with the object name.
- A save action should report success/failure in the adjacent message area and
  refresh the affected list.

Agent profile editor pattern:

- Name and model share the first row.
- Description is a full-width input.
- Prompt body is a full-width textarea with a monospace-friendly height.
- Edit/shell policy and memory isolation sit in one wrapped row.
- Model is a separate picker; memory isolation is a chip.
- Built-in agents are read-only for body/policies/isolation; their model may
  still be selected.

## 9. Dialogs and modals

- Use the existing `.modal`, `.modal-backdrop`, `.modal-dialog` pattern.
- Header: title, close button.
- Body: content and controls.
- Footer: primary action, cancel, adjacent status message.
- Escape closes the modal; clicking the backdrop closes it.
- Focus the first meaningful control when opening.
- Never open a browser-native dialog for a task that belongs in the app.

## 10. Status and feedback

- Inline status: `.serving-ind`, `.addon-chip`, status dots/pulses.
- Use `--ok` for healthy/connected, `--warn` for degraded/unknown, `--bad` for
  failed. Never use accent for status.
- Toasts are for transient confirmation; persistent state belongs in the panel.
- Loading states use a muted "loading…" hint or skeleton-like text, not a blank
  panel.
- Empty states must say what is missing and where to add it, e.g.
  "No agents yet — create one above."

## 11. Tables, lists, and logs

- Lists use compact rows with a clear primary label and secondary metadata.
- Tables are for comparison, not normal result summaries. Prefer headings and
  bullets for ordinary output.
- Logs and command output go in `.log-box`, preserve whitespace, and scroll
  inside the box.
- IDs, paths, and endpoints are monospace and selectable.

## 12. Accessibility

- Every icon-only button needs an `aria-label` and `title`.
- Chips use `aria-pressed`; tabs and modals update `aria-hidden`/`aria-expanded`.
- Preserve visible focus rings; never remove focus styles without a replacement.
- Keep contrast at WCAG AA using theme tokens.
- Touch targets should be at least 40–44px where practical.
- Do not rely on color alone: pair status color with text/icon.

## 13. Responsive behavior

- The sidebar collapses on narrow widths; content becomes single-column.
- Toolbars wrap instead of overflowing.
- Cards and forms use `min-width` and `flex-wrap`; avoid fixed widths that
  break at ~360–430px.
- Long lists scroll inside their own container; the page itself should not
  gain horizontal scroll.

## 14. Naming and copy

- Sentence case for labels and descriptions.
- Buttons use verbs: Save, Refresh, Create agent, Delete.
- Statuses are short: connected, not configured, loading, ready, failed.
- Errors say what failed and what to do next; never expose secrets or stack
  traces in the UI.
- Keep IDs and slugs visible in monospace when they are part of the contract.

## 15. Implementation checklist

Before shipping a UI change:

- [ ] Uses existing tokens, not literal colors/spacing.
- [ ] Uses `.hw-chip` for selectable/binary state; no radio/checkbox for a chip.
- [ ] Works in light/dark and the curated themes.
- [ ] Has hover, focus-visible, active, disabled, loading, empty, and error states.
- [ ] Wraps at narrow widths without horizontal page scroll.
- [ ] Icons have labels/titles; chips have `aria-pressed`.
- [ ] Destructive actions use the in-app confirmation modal.
- [ ] Lists refresh after a successful mutation.
- [ ] Status uses semantic colors plus text.
- [ ] `node --check ui/static/app.js` passes.
