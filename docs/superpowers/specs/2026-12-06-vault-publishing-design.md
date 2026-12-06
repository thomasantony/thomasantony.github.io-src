# Publish Obsidian vault notes as blog posts

## Goal
Notes in the private `mdvault` repo with `publish: true` in their properties appear on the site as ordinary posts (`/posts/<slug>/`), with tags.

## Note properties
`publish: true` (required), `title` (default: filename), `date` (default: first git commit date of the file, with a warning), `tags` (list), `slug` (default: slugified title), `description`, `latex` (default: auto-detected from `$` math).

## Converter: `scripts/publish_vault.py --vault DIR --out content/posts/vault --static static/vault-assets`
- Writes Zola front matter: title, date, `path = "posts/<slug>"`, `[taxonomies] tags`, `[extra] latex`.
- `[[Note]]`/`[[Note|alias]]`/`[[Note#H]]` -> `@/posts/vault/<slug>.md` links if the target is published, otherwise plain text (alias if present).
- `![[img]]` -> `![](/vault-assets/img)`, file copied from vault `assets/` (missing -> warning, dropped). PDF links -> plain text. `%%comments%%` stripped.
- Fails only on malformed front matter or slug collisions; everything else warns.

## Site
Tags shown on posts and index; tag pages list posts. Generated dirs are gitignored.

## CI
`deploy.yml` checks out `VAULT_REPO` (lfs, full depth) and runs the converter before the Zola build. mdvault gets `trigger_deploy.yml` (needs its own `PRIVATE_TOKEN` secret).

## Out of scope
Backlinks, graph, callouts, Dataview, PDF publishing.
