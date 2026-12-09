import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))
import publish_vault as pv


def make(tmp_path, notes, assets=()):
    vault = tmp_path / "vault"
    (vault / "assets" / "images").mkdir(parents=True)
    for name, text in notes.items():
        (vault / name).write_text(text)
    for a in assets:
        (vault / "assets" / "images" / a).write_bytes(b"x")
    return vault


def run(tmp_path, vault):
    out, static = tmp_path / "out", tmp_path / "static"
    code = pv.main(["--vault", str(vault), "--out", str(out), "--notes-out", str(tmp_path / "notes"),
                    "--static", str(static)])
    return code, out, static


def test_frontmatter_and_tags(tmp_path):
    v = make(tmp_path, {"My Note.md": "---\npublish: true\ndate: 2026-01-02\ntags: [a, '#b']\n---\nhello\n",
                        "Private.md": "secret\n"})
    code, out, _ = run(tmp_path, v)
    assert code == 0
    assert sorted(p.name for p in out.iterdir()) == ["_index.md", "my-note.md"]
    text = (out / "my-note.md").read_text()
    assert 'title = "My Note"' in text
    assert 'date = "2026-01-02T00:00:00Z"' in text
    assert 'path = "posts/my-note"' in text
    assert 'tags = ["a", "b"]' in text
    assert "latex" not in text


def test_links(tmp_path, capsys):
    v = make(tmp_path, {
        "A.md": "---\npublish: true\ndate: 2026-01-01\n---\n[[B]] [[B|bee]] [[B#Some Head]] [[Priv]] [[Priv|p]] `[[B]]` [[x.pdf|paper]]\n",
        "B.md": "---\npublish: true\ndate: 2026-01-01\n---\nx\n",
    })
    code, out, _ = run(tmp_path, v)
    t = (out / "a.md").read_text()
    assert "[B](@/posts/vault/b.md)" in t
    assert "[bee](@/posts/vault/b.md)" in t
    assert "(@/posts/vault/b.md#some-head)" in t
    assert " Priv p " in t and "[[Priv" not in t
    assert "`[[B]]`" in t
    assert " paper" in t


def test_embeds_and_assets(tmp_path):
    v = make(tmp_path, {"A.md": "---\npublish: true\ndate: 2026-01-01\n---\n![[pic.png]]\n![[pic.png|300]]\n![[gone.png]]\n![[doc.pdf]]\n"},
             assets=["pic.png"])
    code, out, static = run(tmp_path, v)
    t = (out / "a.md").read_text()
    assert t.count("![](/vault-assets/pic.png)") == 2
    assert "gone" not in t and "doc.pdf" not in t
    assert (static / "pic.png").exists()


def test_latex_autodetect_and_override(tmp_path):
    v = make(tmp_path, {
        "M.md": "---\npublish: true\ndate: 2026-01-01\n---\nvalue $x^2$ ok\n",
        "N.md": "---\npublish: true\ndate: 2026-01-01\n---\ncosts $5 and $6 total\n",
        "O.md": "---\npublish: true\ndate: 2026-01-01\nlatex: true\n---\nplain\n",
        "P.md": "---\npublish: true\ndate: 2026-01-01\n---\n```\n$a$ $b$\n```\n",
    })
    _, out, _ = run(tmp_path, v)
    assert "latex = true" in (out / "m.md").read_text()
    assert "latex" not in (out / "n.md").read_text()
    assert "latex = true" in (out / "o.md").read_text()
    assert "latex" not in (out / "p.md").read_text()


def test_slug_collision_fails(tmp_path):
    v = make(tmp_path, {"A.md": "---\npublish: true\nslug: s\ndate: 2026-01-01\n---\n",
                        "B.md": "---\npublish: true\nslug: s\ndate: 2026-01-01\n---\n"})
    code, _, _ = run(tmp_path, v)
    assert code == 1


def test_git_date_fallback(tmp_path):
    v = make(tmp_path, {"A.md": "---\npublish: true\n---\nhi\n"})
    env = {"GIT_AUTHOR_DATE": "2026-03-04T05:06:07+00:00", "GIT_COMMITTER_DATE": "2026-03-04T05:06:07+00:00",
           "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@t", "PATH": "/usr/bin:/bin:/opt/homebrew/bin"}
    for cmd in (["init", "-q"], ["add", "A.md"], ["commit", "-q", "-m", "x"]):
        subprocess.run(["git", *cmd], cwd=v, check=True, env=env)
    _, out, _ = run(tmp_path, v)
    assert 'date = "2026-03-04T05:06:07Z"' in (out / "a.md").read_text()


def test_highlight(tmp_path):
    v = make(tmp_path, {"A.md": "---\npublish: true\ndate: 2026-01-01\n---\nsome ==marked text== here\n"})
    _, out, _ = run(tmp_path, v)
    assert "<mark>marked text</mark>" in (out / "a.md").read_text()


def test_lfs_pointer_image_dropped(tmp_path):
    v = make(tmp_path, {"A.md": "---\npublish: true\ndate: 2026-01-01\n---\nbefore ![[pic.png]] after\n"})
    (v / "assets" / "images" / "pic.png").write_bytes(
        b"version https://git-lfs.github.com/spec/v1\noid sha256:abc\nsize 3\n")
    _, out, static = run(tmp_path, v)
    assert "pic.png" not in (out / "a.md").read_text()
    assert not (static / "pic.png").exists()


def test_notes_kind_and_cross_links(tmp_path):
    v = make(tmp_path, {
        "P.md": "---\npublish: post\ndate: 2026-01-01\n---\nsee [[N]]\n",
        "N.md": "---\npublish: note\ndate: 2026-01-01\ntags: [Topic One]\n---\nback to [[P]] and [[#Part 1]]\n\\n## Part 1\n",
        "Q.md": "---\npublish: false\n---\nno\n",
    })
    code, out, _ = run(tmp_path, v)
    assert code == 0
    note = (tmp_path / "notes" / "n.md").read_text()
    assert 'path = "notes/n"' in note
    assert 'notes = ["Topic One"]' in note and "tags =" not in note
    assert "(@/posts/vault/p.md)" in note and "[Part 1](#part-1)" in note
    assert "(@/notes/vault/n.md)" in (out / "p.md").read_text()
    assert 'page_template = "note.html"' in (tmp_path / "notes" / "_index.md").read_text()
    assert not (out / "q.md").exists()


def test_inline_tags(tmp_path):
    v = make(tmp_path, {"A.md": "---\npublish: post\ndate: 2026-01-01\ntags: [Advent of Code]\n---\n"
                                "## Heading\nusing #rust today, see page#anchor\n```c\n#define X 1\n```\n\n#adventofcode #extra/sub\n"})
    code, out, _ = run(tmp_path, v)
    t = (out / "a.md").read_text()
    assert 'tags = ["Advent of Code", "rust", "extra-sub"]' in t
    assert "using rust today, see page#anchor" in t
    assert "#define X 1" in t and "## Heading" in t
    assert "#adventofcode" not in t and "#extra" not in t


def test_note_topics_property(tmp_path):
    v = make(tmp_path, {
        "T.md": "---\npublish: note\ndate: 2026-01-01\ntopics: Advent of Code\ntags: [advent-of-code]\n---\n#adventofcode\n",
        "U.md": "---\npublish: note\ndate: 2026-01-01\ntags: [solo]\n---\nx\n",
    })
    run(tmp_path, v)
    t = (tmp_path / "notes" / "t.md").read_text()
    assert 'notes = ["Advent of Code"]' in t and 'tags = ["advent-of-code"]' in t
    assert 'notes = ["solo"]' in (tmp_path / "notes" / "u.md").read_text()


def test_callouts(tmp_path):
    v = make(tmp_path, {
        "B.md": "---\npublish: note\ndate: 2026-01-01\n---\nbody\n",
        "A.md": (
            "---\npublish: note\ndate: 2026-01-01\n---\n"
            "> plain quote\n\n"
            "> [!tip]- Spoiler: Part 1 & Part 2\n"
            ">\n"
            "> See [[B]] and ==marked== with $x^2$:\n"
            ">\n"
            "> ```c\n"
            "> #define MAX 10\n"
            ">\n"
            "> \tint x = 0;\n"
            "> ```\n"
            "## Next\n\n"
            "> [!info]+ Expanded\n"
            "> Open by default\n\n"
            "> [!warning]-\n"
            "> Default title\n\n"
            "> [!note] Interpretation\n"
            "> Non-collapsible\n\n"
            "```markdown\n"
            "> [!tip]- Inside code fence\n"
            "> Must not convert\n"
            "```\n"
        ),
    })
    code, _, _ = run(tmp_path, v)
    assert code == 0
    t = (tmp_path / "notes" / "a.md").read_text()
    assert "latex = true" in t
    assert "> plain quote" in t
    assert '<details class="callout callout-tip">\n<summary>Spoiler: Part 1 &amp; Part 2</summary>' in t
    assert "See [B](@/notes/vault/b.md) and <mark>marked</mark> with $x^2$:" in t
    assert "```c\n#define MAX 10\n\n\tint x = 0;\n```\n\n</details>\n\n## Next" in t
    assert "tags =" not in t
    assert '<details class="callout callout-info" open>\n<summary>Expanded</summary>\n\nOpen by default\n\n</details>' in t
    assert '<details class="callout callout-warning">\n<summary>Warning</summary>\n\nDefault title\n\n</details>' in t
    assert '<div class="callout callout-note">\n<div class="callout-title">Interpretation</div>\n\nNon-collapsible\n\n</div>' in t
    assert "```markdown\n> [!tip]- Inside code fence\n> Must not convert\n```" in t
