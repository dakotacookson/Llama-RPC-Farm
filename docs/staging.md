# Staging and promotion

Production builds are intentional; staging builds are disposable.

## Flow

1. Feature/fix PRs target `staging`.
2. Push to `staging` runs CI plus the staging build.
3. Staging publishes a **prerelease** tagged `stage-<version>-<run>` with
   downloadable installers. It never creates `release-*` tags and never moves
   `main-latest`.
4. Test the downloaded installers on a clean machine/VM.
5. Run the **Promote staging to main** workflow manually.
6. The promotion workflow opens/merges the `staging -> main` PR.
7. Push to `main` runs the production rolling release and publishes
   `release-3.0.x` + `main-latest`.

## Farm stage artifacts

The `stage-*` prerelease contains the same platform assets as production:
Linux x64/arm64 `.deb`, macOS `.pkg`, Windows setup, agent packages, wheels,
checksums, and `stage-manifest.json`.

## Rules

- Never publish from a feature branch.
- Never create `release-*` tags from staging.
- Do not merge staging until the stage installers pass testing.
- `main` stays branch-protected.
