---
name: area-name
description: "One or two sentences: what codebase area this covers and exactly when an agent should load it (the trigger phrases / files / symptoms)."
area: path/or/group
files:
  - path/to/owner.py
  - path/to/other.js
---

# <Area> — codebase editing skill

One paragraph: what this area is and its mental model.

## Ownership map

| File | Owns |
|---|---|
| `path/file.py` | … |
| `path/other.js` | … |

Call out single sources of truth explicitly (e.g. "X has ONE source of truth:
`foo()`; everything else derives from it").

## Invariants & traps

- Verified, non-obvious rule. Why it matters. `file:line`.
- Another. What breaks if violated.

## Recipes

### Edit <common thing>

1. Change `file:line` …
2. Also update `other-file` because …
3. Run …

### Add <new thing>

1. …
2. …

### Remove <thing>

1. …

## Persistence / config / secrets

Where state lives; what is generated vs source of truth; what is git-ignored;
where secrets go (never in YAML/scripts).

## Verify

```bash
.venv/bin/python -m py_compile path/to/file.py
.venv/bin/python -m pytest tests/relevant_test.py
node --check ui/static/app.js
```

## Sync obligations

If this change is user-facing: update `docs/*`, `farmctl` (if scriptable), and
the sibling `../llama-rpc-farm-site`. See `AGENTS.md` ("CLI, docs, and
public-site sync").
