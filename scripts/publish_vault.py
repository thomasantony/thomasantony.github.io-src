#!/usr/bin/env python3
"""Convert Obsidian notes flagged for publishing into Zola content.

`publish: true` (or `post`) -> blog post at /posts/<slug>/
`publish: note`             -> note at /notes/<slug>/
`topics: [Free Text]`       -> a note's topics (the /notes/ taxonomy); without it,
                               a note's `tags` are used as its topics

Usage: publish_vault.py --vault DIR --out content/posts/vault \
           --notes-out content/notes/vault --static static/vault-assets
"""
import argparse
import datetime as dt
import html
import json
import re
import shutil
import subprocess
import sys
import unicodedata
from pathlib import Path

import yaml

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp"}
SKIP_DIRS = {".obsidian", ".git", ".trash", "assets", "node_modules"}
URL_PREFIX = "/vault-assets"
KINDS = {
    "post": {"ref": "@/posts/vault", "path": "posts", "template": "post.html"},
    "note": {"ref": "@/notes/vault", "path": "notes", "template": "note.html"},
}


class PublishError(Exception):
    pass


def warn(msg):
    print(f"warning: {msg}", file=sys.stderr)


def slugify(text):
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def split_frontmatter(text):
    m = re.match(r"\A---[ \t]*\n(.*?)\n---[ \t]*(?:\n|\Z)", text, re.DOTALL)
    if not m:
        return {}, text
    try:
        meta = yaml.safe_load(m.group(1)) or {}
    except yaml.YAMLError as e:
        raise PublishError(f"malformed front matter: {e}")
    if not isinstance(meta, dict):
        raise PublishError("front matter is not a mapping")
    return meta, text[m.end():]


def publish_kind(value):
    """Map the `publish` property to 'post', 'note' or None."""
    if value is True or value == "post":
        return "post"
    if value == "note":
        return "note"
    return None


def extract_inline_tags(body):
    """Pull Obsidian #tags out of the body (outside code).

    Lines made only of tags are removed; tags inside a sentence keep their
    word but lose the '#'. Returns (new_body, [tags]).
    """
    found = []

    def collect(m):
        found.append(m.group(1))
        return m.group(1)

    def tag_line(m):
        found.extend(_INLINE_TAG_RE.findall(m.group(0)))
        return ""

    def clean(seg):
        seg = _TAG_LINE_RE.sub(tag_line, seg)
        return _INLINE_TAG_RE.sub(collect, seg)

    return outside_code(body, clean), [t.replace("/", "-") for t in found]


def merge_tags(*lists):
    """Union of tag lists, deduplicated ignoring case and punctuation."""
    seen, out = set(), []
    for tag in (t for lst in lists for t in lst):
        key = re.sub(r"[^a-z0-9]", "", tag.lower())
        if key and key not in seen:
            seen.add(key)
            out.append(tag)
    return out


def as_list(value):
    """A property as a list of strings; a plain string is ONE entry (spaces allowed)."""
    if value is None:
        return []
    if isinstance(value, str):
        value = [value]
    return [str(v).strip() for v in value if str(v).strip()]


def normalize_tags(value):
    if value is None:
        return []
    if isinstance(value, str):
        value = re.split(r"[,\s]+", value)
    return [str(t).lstrip("#").strip() for t in value if str(t).strip()]


def format_date(value):
    if isinstance(value, dt.datetime):
        return value.isoformat()
    if isinstance(value, dt.date):
        return value.isoformat() + "T00:00:00Z"
    return str(value)


def git_first_commit_date(path, vault):
    try:
        out = subprocess.run(
            ["git", "log", "--follow", "--format=%aI", "--", str(path.relative_to(vault))],
            cwd=vault, capture_output=True, text=True, check=True,
        ).stdout.split()
        if out:
            return out[-1]
    except (subprocess.CalledProcessError, FileNotFoundError):
        pass
    return None


# Segments of markdown that must not be rewritten (code).
_CODE_RE = re.compile(r"(```.*?```|~~~.*?~~~|`[^`\n]+`)", re.DOTALL)
_EMBED_RE = re.compile(r"!\[\[([^\]|]+?)(?:\|([^\]]*))?\]\]")
_LINK_RE = re.compile(r"\[\[([^\]|#]*?)(?:#([^\]|]*))?(?:\|([^\]]*))?\]\]")
_HIGHLIGHT_RE = re.compile(r"==(?=\S)(.+?)(?<=\S)==")
_INLINE_TAG_RE = re.compile(r"(?<!\S)#([A-Za-z_][\w/-]*)")
_TAG_LINE_RE = re.compile(r"^[ \t]*(?:#[A-Za-z_][\w/-]*[ \t]*)+$\n?", re.MULTILINE)
_COMMENT_RE = re.compile(r"%%.*?%%", re.DOTALL)
_BLOCK_MATH_RE = re.compile(r"\$\$.+?\$\$", re.DOTALL)
_INLINE_MATH_RE = re.compile(r"(?<![\\$])\$(?=\S)([^$\n]*?\S)\$(?!\d)")
_FENCE_RE = re.compile(r"^[ \t]*(`{3,}|~{3,})")
_CALLOUT_HEADER_RE = re.compile(r"^>[ \t]*\[!([A-Za-z0-9_-]+)\]([+-])?(?:[ \t]+(.*?))?[ \t]*$")
_QUOTE_PREFIX_RE = re.compile(r"^> ?")


def convert_callouts(text):
    """Convert Obsidian callouts into HTML blocks for Zola.

    Collapsible callouts (`> [!type]-` / `> [!type]+`) become `<details>`
    blocks (collapsed or open respectively); non-collapsible callouts
    (`> [!type]`) become `<div class="callout ...">`.
    """
    lines = text.splitlines()
    out = []
    i = 0
    fence_char, fence_len = None, 0

    while i < len(lines):
        line = lines[i]
        fm = _FENCE_RE.match(line)
        if fence_char is not None:
            if fm and fm.group(1)[0] == fence_char and len(fm.group(1)) >= fence_len and line.strip() == fm.group(1):
                fence_char, fence_len = None, 0
            out.append(line)
            i += 1
            continue
        if fm:
            fence_char, fence_len = fm.group(1)[0], len(fm.group(1))
            out.append(line)
            i += 1
            continue

        cm = _CALLOUT_HEADER_RE.match(line)
        if not cm:
            out.append(line)
            i += 1
            continue

        kind = cm.group(1).lower()
        fold = cm.group(2)
        title = (cm.group(3) or "").strip() or cm.group(1).capitalize()
        i += 1

        body_lines = []
        while i < len(lines) and lines[i].startswith(">"):
            body_lines.append(_QUOTE_PREFIX_RE.sub("", lines[i], count=1))
            i += 1

        while body_lines and body_lines[0] == "":
            body_lines.pop(0)
        while body_lines and body_lines[-1] == "":
            body_lines.pop()

        body_md = "\n".join(body_lines)
        safe_title = html.escape(title, quote=False)
        cls = f"callout callout-{kind}"

        if out and out[-1].strip() != "":
            out.append("")

        if fold in ("-", "+"):
            open_attr = " open" if fold == "+" else ""
            if body_md:
                out.append(f'<details class="{cls}"{open_attr}>\n<summary>{safe_title}</summary>\n\n{body_md}\n\n</details>')
            else:
                out.append(f'<details class="{cls}"{open_attr}>\n<summary>{safe_title}</summary>\n</details>')
        else:
            if body_md:
                out.append(f'<div class="{cls}">\n<div class="callout-title">{safe_title}</div>\n\n{body_md}\n\n</div>')
            else:
                out.append(f'<div class="{cls}">\n<div class="callout-title">{safe_title}</div>\n</div>')

        if i < len(lines) and lines[i].strip() != "":
            out.append("")

    result = "\n".join(out)
    if text.endswith("\n"):
        result += "\n"
    return result


def outside_code(text, fn):
    parts = _CODE_RE.split(text)
    return "".join(p if i % 2 else fn(p) for i, p in enumerate(parts))


def has_math(text):
    found = []
    outside_code(text, lambda p: found.append(bool(_BLOCK_MATH_RE.search(p) or _INLINE_MATH_RE.search(p))) or p)
    return any(found)


class Converter:
    def __init__(self, vault, out, notes_out, static):
        self.vault, self.static = vault, static
        self.outdirs = {"post": out, "note": notes_out}
        self.assets = {}
        for p in (vault / "assets").rglob("*") if (vault / "assets").is_dir() else []:
            if p.is_file():
                self.assets.setdefault(p.name, p)
        self.published = {}  # stem -> (path, meta, body, slug, kind)

    def discover(self):
        slugs = {}  # (kind, slug) -> filename
        for p in sorted(self.vault.rglob("*.md")):
            if SKIP_DIRS & set(p.relative_to(self.vault).parts[:-1]):
                continue
            try:
                meta, body = split_frontmatter(p.read_text(encoding="utf-8"))
            except PublishError as e:
                if p.read_text(encoding="utf-8").startswith("---") and "publish" in p.read_text(encoding="utf-8")[:2000]:
                    raise PublishError(f"{p.name}: {e}")
                continue
            kind = publish_kind(meta.get("publish"))
            if kind is None:
                continue
            title = str(meta.get("title") or p.stem)
            slug = str(meta.get("slug") or slugify(title))
            if not slug:
                raise PublishError(f"{p.name}: cannot derive a slug")
            if (kind, slug) in slugs:
                raise PublishError(f"slug collision '{slug}': {slugs[(kind, slug)]} and {p.name}")
            slugs[(kind, slug)] = p.name
            self.published[p.stem] = (p, meta, body, slug, kind)
        return len(self.published)

    def copy_asset(self, name, note):
        src = self.assets.get(Path(name).name)
        if not src:
            warn(f"{note}: embedded file '{name}' not found in assets/, dropped")
            return None
        with src.open("rb") as fh:
            if fh.read(40).startswith(b"version https://git-lfs"):
                warn(f"{note}: '{name}' is an un-fetched Git LFS pointer, dropped")
                return None
        self.static.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, self.static / src.name)
        return f"{URL_PREFIX}/{src.name}"

    def convert_body(self, body, note):
        body = _COMMENT_RE.sub("", body)

        def embed(m):
            target, alias = m.group(1).strip(), (m.group(2) or "").strip()
            if Path(target).suffix.lower() not in IMAGE_EXTS:
                warn(f"{note}: non-image embed '![[{target}]]' dropped")
                return ""
            url = self.copy_asset(target, note)
            if not url:
                return ""
            alt = "" if alias.isdigit() or re.fullmatch(r"\d+x\d+", alias) else alias
            return f"![{alt}]({url})"

        def link(m):
            target, heading, alias = m.group(1).strip(), m.group(2), m.group(3)
            if not target:  # [[#Heading]]: link within the same note
                if not heading:
                    return m.group(0)
                return f"[{(alias or heading).strip()}](#{slugify(heading)})"
            label = (alias or target if not heading or alias else f"{target} > {heading}").strip()
            entry = self.published.get(target)
            if not entry:
                if Path(target).suffix.lower() == "":
                    warn(f"{note}: link to unpublished note '{target}' rendered as plain text")
                return label
            anchor = f"#{slugify(heading)}" if heading else ""
            return f"[{label}]({KINDS[entry[4]]['ref']}/{entry[3]}.md{anchor})"

        def convert(seg):
            seg = _EMBED_RE.sub(embed, seg)
            seg = _LINK_RE.sub(link, seg)
            return _HIGHLIGHT_RE.sub(r"<mark>\1</mark>", seg)

        return outside_code(body, convert).strip() + "\n"

    def render(self, stem):
        path, meta, body, slug, kind = self.published[stem]
        title = str(meta.get("title") or stem)
        date = meta.get("date")
        if date is None:
            date = git_first_commit_date(path, self.vault)
            if date is None:
                date = dt.datetime.fromtimestamp(path.stat().st_mtime, dt.timezone.utc).isoformat()
            warn(f"{path.name}: no `date` property, using {date}")
        body = convert_callouts(body)
        body, inline_tags = extract_inline_tags(body)
        content = self.convert_body(body, path.name)
        latex = meta.get("latex")
        if latex is None:
            latex = has_math(content)
        lines = ["+++", f"title = {json.dumps(title, ensure_ascii=False)}",
                 f"date = {json.dumps(format_date(date))}", "draft = false",
                 f"path = {json.dumps(KINDS[kind]['path'] + '/' + slug)}"]
        if meta.get("description"):
            lines.append(f"description = {json.dumps(str(meta['description']), ensure_ascii=False)}")
        tags = merge_tags(normalize_tags(meta.get("tags")), inline_tags)
        topics = as_list(meta.get("topics")) if kind == "note" else []
        tax = {}
        if kind == "note":
            # topics (free text) feed the notes taxonomy; fall back to tags
            if topics:
                tax["notes"], tax["tags"] = topics, tags
            else:
                tax["notes"] = tags
        else:
            tax["tags"] = tags
        tax = {k: v for k, v in tax.items() if v}
        if tax:
            lines.append("[taxonomies]")
            lines += [f"{k} = " + json.dumps(v, ensure_ascii=False) for k, v in tax.items()]
        if latex:
            lines += ["[extra]", "latex = true"]
        lines += ["+++", ""]
        return kind, slug, "\n".join(lines) + "\n" + content

    def run(self):
        self.discover()
        for d in (*self.outdirs.values(), self.static):
            if d.exists():
                shutil.rmtree(d)
        for kind, d in self.outdirs.items():
            d.mkdir(parents=True, exist_ok=True)
            # Transparent section so pages here use the right template and
            # appear in the parent section (posts list / notes).
            (d / "_index.md").write_text(
                f'+++\ntransparent = true\nrender = false\npage_template = "{KINDS[kind]["template"]}"\n+++\n')
        for stem in self.published:
            kind, slug, text = self.render(stem)
            (self.outdirs[kind] / f"{slug}.md").write_text(text, encoding="utf-8")
        return len(self.published)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--vault", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--notes-out", required=True, type=Path)
    ap.add_argument("--static", required=True, type=Path)
    args = ap.parse_args(argv)
    try:
        n = Converter(args.vault.resolve(), args.out, args.notes_out, args.static).run()
    except PublishError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    print(f"published {n} note(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
