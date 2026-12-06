# Staging and promotion

Production builds are intentional; staging builds are disposable.

## Flow

1. Feature/fix PRs target `staging`.
2. Push to `staging` runs CI plus the staging build.
3. Staging publishes a **prerelease** tagged `stage-<version>-<run>` with
   downloadable installers. It never creates `release-*` tags and never moves
   `main-latest`.
4. Test the downloaded installers on a clean machine/VM.
5. The **auto-promote** workflow waits for every check on the pushed staging
   commit, groups duplicate push/PR check runs by name, ignores intentional
   cancelled/skipped duplicates, then opens or reuses the `staging -> main` PR
   and enables auto-merge. It exits without merging if staging moved to a newer
   SHA during the wait.
6. The manual **Promote staging to main** workflow remains available; it opens
   or reuses the PR and queues auto-merge instead of bypassing branch
   protection.
7. Main requires a PR. Direct pushes to `main` are blocked; the promotion
   workflow needs the `PROMOTE_TOKEN` secret.
8. Push to `main` runs the production rolling release and publishes
   `release-3.0.x` + `main-latest`.

## Farm stage artifacts

The `stage-*` prerelease contains the same platform assets as production:
Linux x64/arm64 `.deb`, macOS `.pkg`, Windows setup, agent packages, wheels,
checksums, and `stage-manifest.json`.

## Rules

- Never publish from a feature branch.
- Never create `release-*` tags from staging.
- Do not merge staging until the stage installers pass testing.
- `main` stays branch-protected; use the promotion PR/auto-merge.
- macOS jobs are skipped unless Apple signing secrets exist. Set the repository
  variable `ALLOW_UNSIGNED_MACOS=1` only for a deliberate unsigned build; remove
  it before shipping signed macOS artifacts.
