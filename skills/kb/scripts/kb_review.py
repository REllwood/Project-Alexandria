#!/usr/bin/env python3
"""kb_review.py - generate a "Needs your attention" note for a KB.

Lint-as-a-note so the human always knows what to check: un-ingested sources,
broken links, genuinely-disconnected (orphan) notes, thin notes, and open
Decisions/questions. Writes `<KB>/_review.md`, then runs kb_actions.py so that
`Action Items.md` is rebuilt by the same command. Standard library only.

Links are resolved the way Obsidian does it. A bare `[[Overview]]` prefers a note in
or under the folder of the note that links, then takes the shortest path in the whole
vault, so it can open another client's page. An alias on its own does not resolve.
An "orphan" has NO links in AND NO links out (an isolated dot in the graph). The
generated notes list other notes, so their links are not counted.

Usage: kb_review.py --kb "<KB dir>" [--vault DIR]
"""
import argparse, datetime, glob, json, os, posixpath, re, subprocess, sys

SKIP = {"_index", "Overview", "hot", "log", "glossary", "questions", "_client",
        "Stakeholder Map", "People Relationships", "Decisions Log", "Action Items",
        "_review", "index"}
NOT_LINK_SOURCES = {"_review", "Action Items"}

# Text that Obsidian does not read as links: fenced code (Mermaid included), inline
# code and HTML comments.
NOT_LINKS = re.compile(r"""^[ \t>]*(`{3,}(?=[^`\n]*$)|~{3,}).*?(?:^[ \t>]*\1|\Z)
                         | (?<!`)(`+)(?!`)(?:(?!\n[ \t]*\n).)+?(?<!`)\2(?!`)
                         | <!--.*?-->""", re.M | re.S | re.X)
FRONTMATTER = re.compile(r'\A---\n(.*?)\n---', re.S)


def base(f):
    return os.path.splitext(os.path.basename(f))[0]


def read(f):
    with open(f, encoding="utf-8") as fh:
        return fh.read()


def links(text):
    targets = (re.split(r'\\?\||#', m)[0].strip()        # inside a table the | is written \|
               for m in re.findall(r'\[\[([^\[\]]+)\]\]', NOT_LINKS.sub("", text)))
    return [t for t in targets if t]


def aliases(text):
    front = FRONTMATTER.match(text)
    m = front and re.search(r'^aliases:[ \t]*(\[.*?\]|(?:\n[ \t]*-[^\n]*)+)', front.group(1), re.M | re.S)
    if not m:
        return []
    items = m.group(1)[1:-1].split(",") if m.group(1)[0] == "[" else re.findall(r'-[ \t]*(.*)', m.group(1))
    return [i.strip().strip("\"'") for i in items if i.strip()]


class Vault:
    def __init__(self, root):
        self.by_name = {}
        for folder, dirs, files in os.walk(root):
            dirs[:] = [d for d in dirs if not d.startswith(".")]
            for name in files:
                if not name.startswith("."):
                    path = os.path.relpath(os.path.join(folder, name), root).replace(os.sep, "/")
                    self.by_name.setdefault(name.lower(), []).append(path)

    def resolve(self, target, source):
        want = target.lower()
        found = self.by_name.get(want.rsplit("/", 1)[-1]) if "." in want.rsplit("/", 1)[-1] else None
        if not found:
            want += ".md"
            found = self.by_name.get(want.rsplit("/", 1)[-1], [])
        here = os.path.dirname(source).lower()
        if want.startswith(("./", "../")):
            vault_root = "/"
            want = posixpath.normpath(posixpath.join(vault_root, here, want))
        want = want.lstrip("/")
        matches = [p for p in found if p.lower().endswith(want)]

        def exact_then_near_the_source_then_shortest(p):
            return p.lower() != want, not p.lower().startswith(here), len(p)
        return min(matches, default=None, key=exact_then_near_the_source_then_shortest)


def opens_elsewhere(target, opened, source):
    to, frm = opened.split("/"), source.split("/")
    if to[0] != "Clients" or len(to) < 3:
        return False
    named = {part.lower() for part in target.split("/")[:-1]}
    another_client = to[1] != frm[1]
    if another_client:
        return to[1].lower() not in named and to[2].lower() not in named
    another_projects_hub_page = ("People" not in (to[2], frm[2]) and to[2] != frm[2]
                                 and base(opened) in SKIP - {"_client"})
    return another_projects_hub_page and to[2].lower() not in named


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--kb", required=True)
    ap.add_argument("--vault", default="")
    a = ap.parse_args()
    KB = os.path.abspath(a.kb)
    VAULT = os.path.abspath(a.vault) if a.vault else os.path.dirname(os.path.dirname(os.path.dirname(KB)))
    TODAY = datetime.date.today().isoformat()
    client = os.path.basename(os.path.dirname(KB))
    people = f"{VAULT}/Clients/{client}/People"

    vault = Vault(VAULT)
    notes = {p: read(f"{VAULT}/{p}") for paths in vault.by_name.values() for p in paths
             if p.lower().endswith(".md")}
    prefixes = tuple(os.path.relpath(d, VAULT).replace(os.sep, "/") + "/" for d in (KB, people))
    scoped = sorted(p for p in notes if p.startswith(prefixes))
    note_for_alias = {al.lower(): base(p) for p in notes for al in aliases(notes[p])}

    has_a_link_in_or_out = set()
    broken, elsewhere = [], []
    for p in sorted(notes):
        if base(p) in NOT_LINK_SOURCES:
            continue
        for target in links(notes[p]):
            opened = vault.resolve(target, p)
            has_a_link_in_or_out.add(p)
            if opened:
                has_a_link_in_or_out.add(opened)
            if not p.startswith(prefixes):
                continue
            if opened is None:
                broken.append((p, target))
            elif opens_elsewhere(target, opened, p):
                elsewhere.append((p, target, opened))

    orphans = [p for p in scoped if p not in has_a_link_in_or_out and base(p) not in SKIP]
    thin = [p for p in scoped
            if base(p) not in SKIP
            and len(re.sub(r'^---.*?---', '', notes[p], flags=re.S).strip()) < 200]

    def broken_line(item):
        p, target = item
        owner = note_for_alias.get(target.lower())
        fix = f" (an alias, so link it as `[[{owner}|{target}]]`)" if owner else ""
        return f"- [[{target}]] — in `{p}`{fix}"

    st = subprocess.run([sys.executable, f"{VAULT}/.kb/bin/kb_manifest.py", "status", "--kb", KB],
                        capture_output=True, text=True, timeout=30)
    if st.returncode == 0:
        pend = [s["path"] for s in json.loads(st.stdout)["sources"] if s["status"] in ("new", "changed")]
    else:
        pend = [".manifest.json could not be read, so pending sources are unknown"]

    qf = f"{KB}/questions.md"
    open_q = len(re.findall(r'(?m)^\s*- \[ \]', open(qf, encoding="utf-8").read())) if os.path.exists(qf) else 0
    open_dec = []
    for f in glob.glob(f"{KB}/Decisions/*.md"):
        h = open(f, encoding="utf-8").read(500)
        m = re.search(r'(?m)^status:\s*(\w+)', h)
        if m and m.group(1) not in ("accepted", "rejected", "superseded"):
            t = re.search(r'(?m)^title:\s*"(.*?)"', h)
            open_dec.append((t.group(1) if t else base(f), m.group(1)))

    def sec(title, items, fmt):
        if not items:
            return f"## {title}\n_None_ ✅\n"
        body = "\n".join(fmt(i) for i in items[:30])
        more = "" if len(items) <= 30 else f"\n…and {len(items)-30} more"
        return f"## {title} ({len(items)})\n{body}{more}\n"

    parts = [f"""---
type: review
title: "Needs your attention"
client: {client}
project: "{os.path.basename(KB)}"
tags: [review, lint]
updated: {TODAY}
---

# 🔎 Needs your attention — {os.path.basename(KB)}
_Auto-generated health check — regenerated on each build / update / lint ({TODAY})._

> [!summary] {len(pend)} pending sources · {len(broken)} broken links · {len(elsewhere)} links to the wrong place · {len(orphans)} orphans · {len(thin)} thin notes · {open_q} open questions · {len(open_dec)} open decisions
"""]
    parts.append(sec("📥 Un-ingested sources — run /kb-update", pend, lambda p: f"- `{p}`"))
    parts.append(sec("🔗 Broken links", broken, broken_line))
    parts.append(sec("🔀 Links that open another client or project (add the project, as in `[[Project/Overview|Overview]]`)",
                     elsewhere, lambda e: f"- `[[{e[1]}]]` in `{e[0]}` opens `{e[2]}`"))
    parts.append(sec("🌱 Disconnected notes (no links in or out)", orphans,
                     lambda p: f"- [[{p[:-3]}|{base(p)}]]"))
    parts.append(sec("📏 Thin notes (<200 chars — enrich or merge)", thin, lambda p: f"- `{p}`"))
    parts.append(sec("⏳ Open decisions (unresolved)", open_dec, lambda d: f"- [[{d[0]}]] — *{d[1]}*"))
    parts.append(f"## ❓ Open questions\n{open_q} open — see [[questions|Open questions]].\n")
    open(f"{KB}/_review.md", "w", encoding="utf-8").write("\n".join(parts))
    print(f"_review.md → pending:{len(pend)} broken:{len(broken)} elsewhere:{len(elsewhere)} orphans:{len(orphans)} "
          f"thin:{len(thin)} open_q:{open_q} open_dec:{len(open_dec)}", flush=True)
    actions = os.path.join(os.path.dirname(os.path.abspath(__file__)), "kb_actions.py")
    sys.exit(subprocess.run([sys.executable, actions, "--kb", KB]).returncode)


if __name__ == "__main__":
    main()
