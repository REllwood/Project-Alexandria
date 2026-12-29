#!/usr/bin/env python3
"""Behaviour tests for the runtime scripts. Standard library only, no network.

Usage: python3 bin/selftest_cases.py [-v]
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent / "skills" / "kb" / "scripts"
BODY_OVER_200_CHARS = "Real content. " * 20


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.env = {**os.environ, "HOME": tmp.name, "USERPROFILE": tmp.name,
                    "PYTHONDONTWRITEBYTECODE": "1", "PYTHONIOENCODING": "utf-8"}

    def run_script(self, name, *args):
        out = subprocess.run([sys.executable, str(SCRIPTS / name), *map(str, args)],
                             capture_output=True, text=True, encoding="utf-8", env=self.env)
        self.assertEqual(out.returncode, 0, f"{name} failed:\n{out.stderr}")
        return out.stdout

    def write(self, path, text):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def make_kb(self, client="Acme", kb="Alpha"):
        self.vault = self.tmp / "Vault"
        self.run_script("kb_init.py", "vault", "--path", self.vault, "--name", "T",
                        "--client", client, "--kb", kb)
        return self.vault / "Clients" / client / kb

    def review(self, kb):
        self.run_script("kb_review.py", "--kb", kb)
        sections, name = {}, None
        for line in (kb / "_review.md").read_text(encoding="utf-8").splitlines():
            if line.startswith("## "):
                name = line
                sections[name] = []
            elif line.startswith("- ") and name:
                sections[name].append(line)
        return sections

    def section(self, sections, words):
        hits = [v for k, v in sections.items() if words in k]
        self.assertEqual(len(hits), 1, f"no single section matching {words!r}")
        return hits[0]


class SetupTests(Case):
    def new_kb(self, client, kb):
        vault = self.tmp / "Vault"
        self.run_script("kb_init.py", "vault", "--path", vault, "--name", "T",
                        "--client", client, "--kb", kb)
        return next((vault / "Clients").glob("*/*/_index.md")).parent

    def test_a_new_kb_has_no_broken_links_whatever_its_names_contain(self):
        for client, kb in (("Acme", "Alpha"), ("Acme/Widgets & Co.", "SOW #7")):
            with self.subTest(client):
                sections = self.review(self.new_kb(client, kb))
                self.assertEqual(self.section(sections, "Broken links"), [])

    def test_setup_reports_the_kb_folder_it_made(self):
        vault = self.tmp / "Vault"
        out = self.run_script("kb_init.py", "vault", "--path", vault, "--name", "T",
                              "--client", "Acme/Widgets & Co.", "--kb", "SOW #7")
        self.assertTrue((vault / json.loads(out)["first_kb"] / "_index.md").is_file())

    def test_names_with_quotes_read_back_from_the_note_properties(self):
        kb = self.new_kb('Acme "Rockets"', 'Phase "A"')
        for note in (kb / "_index.md", kb.parent / "_client.md"):
            lines = note.read_text(encoding="utf-8").splitlines()
            client = next(line for line in lines if line.startswith("client: "))
            self.assertEqual(json.loads(client.split(": ", 1)[1]), 'Acme "Rockets"')


class ExtractTests(Case):
    def office(self, name, parts):
        path = self.tmp / name
        with zipfile.ZipFile(path, "w") as z:
            for part, xml in parts.items():
                z.writestr(part, xml)
        return path

    def workbook(self, rows, date1904=""):
        main = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
        rel = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
        pkg = "http://schemas.openxmlformats.org/package/2006/relationships"
        return self.office("plan.xlsx", {
            "xl/workbook.xml":
                f'<workbook xmlns="{main}" xmlns:r="{rel}"><workbookPr {date1904}/><sheets>'
                f'<sheet name="Delivery Plan" sheetId="1" r:id="rId1"/></sheets></workbook>',
            "xl/_rels/workbook.xml.rels":
                f'<Relationships xmlns="{pkg}"><Relationship Id="rId1" Type="{rel}/worksheet" '
                f'Target="worksheets/sheet1.xml"/></Relationships>',
            "xl/styles.xml":
                f'<styleSheet xmlns="{main}"><numFmts count="3">'
                f'<numFmt numFmtId="164" formatCode="dd\\-mmm\\-yy"/>'
                f'<numFmt numFmtId="165" formatCode="[Red]&quot;days&quot; 0.00"/>'
                f'<numFmt numFmtId="166" formatCode="[h]:mm"/></numFmts>'
                f'<cellXfs><xf numFmtId="0"/><xf numFmtId="14"/><xf numFmtId="164"/>'
                f'<xf numFmtId="22"/><xf numFmtId="165"/><xf numFmtId="166"/></cellXfs></styleSheet>',
            "xl/sharedStrings.xml":
                f'<sst xmlns="{main}"><si><t>Owner</t></si><si><t>Due</t></si><si><t>Status</t></si>'
                f'<si><t>Jane Doe</t></si><si><r><t>App</t></r><r><t>roved</t></r></si></sst>',
            "xl/worksheets/sheet1.xml":
                f'<worksheet xmlns="{main}"><sheetData>{rows}</sheetData></worksheet>',
        })

    HEADER = ('<row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c>'
              '<c r="C1" t="s"><v>2</v></c></row>')

    def test_empty_formatted_cell_does_not_corrupt_its_neighbour(self):
        out = self.run_script("kb_extract.py", self.workbook(
            self.HEADER + '<row r="2"><c r="A2" t="s"><v>3</v></c><c r="B2" s="1"/>'
                          '<c r="C2" t="s"><v>4</v></c></row>'))
        self.assertIn("Owner | Due | Status", out)
        self.assertIn("Jane Doe |  | Approved", out)

    def test_cell_missing_from_the_file_keeps_later_columns_aligned(self):
        out = self.run_script("kb_extract.py", self.workbook(
            self.HEADER + '<row r="2"><c r="C2" t="s"><v>4</v></c></row>'))
        self.assertIn(" |  | Approved", out)

    def test_dates_read_as_dates_and_numbers_stay_numbers(self):
        out = self.run_script("kb_extract.py", self.workbook(
            '<row r="1"><c r="A1" s="1"><v>46174</v></c><c r="B1" s="2"><v>46174</v></c>'
            '<c r="C1" s="3"><v>46174.5</v></c><c r="D1" s="0"><v>46174</v></c>'
            '<c r="E1" s="4"><v>12.5</v></c></row>'))
        self.assertIn("2026-06-01 | 2026-06-01 | 2026-06-01 12:00 | 46174 | 12.5", out)

    def test_durations_are_not_dates(self):
        out = self.run_script("kb_extract.py", self.workbook(
            '<row r="1"><c r="A1" s="5"><v>1.5</v></c><c r="B1" s="5"><v>0.25</v></c></row>'))
        self.assertIn("1 day, 12:00:00 | 6:00:00", out)

    def test_workbooks_using_the_1904_calendar(self):
        out = self.run_script("kb_extract.py", self.workbook(
            '<row r="1"><c r="A1" s="1"><v>44712</v></c></row>', 'date1904="1"'))
        self.assertIn("2026-06-01", out)

    def test_sheets_are_named_as_in_excel(self):
        self.assertIn("### Delivery Plan", self.run_script(
            "kb_extract.py", self.workbook(self.HEADER)))

    def deck_with_slides_out_of_file_order(self):
        p = "http://schemas.openxmlformats.org/presentationml/2006/main"
        a = "http://schemas.openxmlformats.org/drawingml/2006/main"
        rel = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
        pkg = "http://schemas.openxmlformats.org/package/2006/relationships"

        def slide(root, *paragraphs):
            return (f'<p:{root} xmlns:p="{p}" xmlns:a="{a}">'
                    + "".join(f"<a:p>{x}</a:p>" for x in paragraphs) + f"</p:{root}>")
        return self.office("deck.pptx", {
            "ppt/presentation.xml":
                f'<p:presentation xmlns:p="{p}" xmlns:r="{rel}"><p:sldIdLst>'
                f'<p:sldId id="257" r:id="rId3"/><p:sldId id="256" r:id="rId2"/>'
                f'</p:sldIdLst></p:presentation>',
            "ppt/_rels/presentation.xml.rels":
                f'<Relationships xmlns="{pkg}">'
                f'<Relationship Id="rId2" Type="{rel}/slide" Target="slides/slide1.xml"/>'
                f'<Relationship Id="rId3" Type="{rel}/slide" Target="slides/slide2.xml"/></Relationships>',
            "ppt/slides/slide1.xml": slide("sld", "<a:r><a:t>Agenda</a:t></a:r>"),
            "ppt/slides/slide2.xml": slide("sld", "<a:r><a:t>Risks and </a:t></a:r><a:r><a:t>issues</a:t></a:r>"),
            "ppt/slides/_rels/slide1.xml.rels":
                f'<Relationships xmlns="{pkg}"><Relationship Id="rId1" Type="{rel}/notesSlide" '
                f'Target="../notesSlides/notesSlide1.xml"/></Relationships>',
            "ppt/notesSlides/notesSlide1.xml": slide(
                "notes", "<a:r><a:t>Welcome everyone</a:t></a:r>",
                '<a:fld type="slidenum"><a:t>2</a:t></a:fld>'),
        })

    def test_speaker_notes_stay_with_their_slide_and_slides_keep_their_order(self):
        out = self.run_script("kb_extract.py", self.deck_with_slides_out_of_file_order())
        self.assertEqual(out.split("\n\n"), [
            "## Slide 1\nRisks and issues",
            "## Slide 2\nAgenda",
            "_Speaker notes:_ Welcome everyone"])

    def test_long_text_says_it_is_partial_and_the_rest_can_be_read(self):
        src = self.write(self.tmp / "call.txt", "a" * 130000 + "THE LAST DECISION")
        first = self.run_script("kb_extract.py", src)
        self.assertIn("PARTIAL", first.splitlines()[0])
        self.assertIn("--start 120000", first.splitlines()[0])
        rest = self.run_script("kb_extract.py", src, "--start", 120000)
        self.assertIn("THE LAST DECISION", rest)

    def test_short_text_has_no_partial_notice(self):
        src = self.write(self.tmp / "note.txt", "Short note")
        self.assertEqual(self.run_script("kb_extract.py", src), "Short note")


class ActionTests(Case):
    def due(self, line):
        kb = self.make_kb()
        self.write(kb / "Meetings" / "2026-06-02 Review.md", f"- [ ] {line}\n")
        data = json.loads(self.run_script("kb_actions.py", "--kb", kb, "--json"))
        self.assertEqual(len(data["items"]), 1)
        return data["items"][0]["due"]

    def test_date_in_a_linked_note_name_is_not_a_due_date(self):
        self.assertIsNone(self.due("[[Jane Doe]] to circulate notes from [[2026-05-25 Kickoff]]"))

    def test_written_due_dates_are_still_found(self):
        for line in ("[[Jane Doe]] to send the SOW by 2026-07-10",
                     "[[Jane Doe]] to send the SOW 📅 2026-07-10",
                     "[[Jane Doe]] to send the SOW due: 2026-07-10",
                     "[[Jane Doe]] to send the SOW 2026-07-10",
                     "[[Jane Doe]] to send the SOW by [[2026-07-10]]",
                     "[[Jane Doe]] to act on [[2026-05-25 Kickoff]] by 2026-07-10"):
            with self.subTest(line):
                self.assertEqual(self.due(line), "2026-07-10")


class ReviewTests(Case):
    def test_repeat_runs_give_the_same_answer(self):
        kb = self.make_kb()
        self.write(kb / "Concepts" / "A.md", f"See [[Missing Note]]. {BODY_OVER_200_CHARS}")
        self.write(kb / "Concepts" / "Lonely.md", BODY_OVER_200_CHARS)
        first = self.review(kb)
        self.assertEqual(len(self.section(first, "Broken links")), 1)
        self.assertEqual(len(self.section(first, "Disconnected")), 1)
        self.assertEqual(self.review(kb), first)
        self.assertEqual(self.review(kb), first)

    def test_the_review_also_rebuilds_the_action_items_note(self):
        kb = self.make_kb()
        self.write(kb / "Meetings" / "2026-06-02 Review.md",
                   f"- [ ] [[Jane Doe]] to send the SOW by 2026-07-10\n{BODY_OVER_200_CHARS}")
        self.review(kb)
        self.assertIn("to send the SOW", (kb / "Action Items.md").read_text(encoding="utf-8"))

    def test_a_repaired_link_leaves_the_report(self):
        kb = self.make_kb()
        note = self.write(kb / "Concepts" / "A.md", f"See [[Missing Note]] and [[A]]. {BODY_OVER_200_CHARS}")
        self.review(kb)
        note.write_text(f"See [[A]]. {BODY_OVER_200_CHARS}", encoding="utf-8")
        self.assertEqual(self.section(self.review(kb), "Broken links"), [])

    def test_links_that_work_in_obsidian_are_not_reported(self):
        kb = self.make_kb()
        self.write(kb / "Canvas" / "Overview Board.canvas", "{}")
        self.write(self.vault / "_attachments" / "diagram.png", "")
        self.write(kb / "Concepts" / "Target.md", f"[[Links]] {BODY_OVER_200_CHARS}")
        self.write(kb / "Concepts" / "Links.md", "\n".join([
            "| area | link |", "|---|---|", "| table | [[Target\\|the target]] |",
            "[[Overview Board.canvas]] ![[diagram.png]] [[target#Heading]] [[#Local heading]]",
            "`[[inline code]]`", "```mermaid", "graph TD", "  A[[Not a link]]", "```",
            "<!-- e.g. [[Example]] -->", BODY_OVER_200_CHARS]))
        self.assertEqual(self.section(self.review(kb), "Broken links"), [])

    def test_links_next_to_code_are_still_checked(self):
        kb = self.make_kb()
        self.write(kb / "Concepts" / "A.md", "\n".join([
            "```one line``` then [[Gone 1]]", "", "A stray ` mark, then [[Gone 2]]", "",
            "Another ` mark", "", "~~~", "[[In code]]", "~~~", "[[Gone 3]]", BODY_OVER_200_CHARS]))
        broken = self.section(self.review(kb), "Broken links")
        self.assertEqual([b.split("]]")[0] for b in broken],
                         ["- [[Gone 1", "- [[Gone 2", "- [[Gone 3"])

    def test_pending_sources_are_listed_and_a_damaged_manifest_is_not_called_clean(self):
        kb = self.make_kb()
        self.write(kb / ".raw" / "Brief.txt", "A real source")
        self.assertEqual(self.section(self.review(kb), "Un-ingested"), ["- `Brief.txt`"])
        self.write(kb / ".manifest.json", "<<<<<<< HEAD")
        self.assertIn("could not be read", " ".join(self.section(self.review(kb), "Un-ingested")))

    def test_a_link_to_an_alias_is_broken_and_the_working_form_is_suggested(self):
        for style in ("aliases:\n  - Sammy", 'aliases: ["Sammy"]', "aliases: [Sammy, Sam]"):
            with self.subTest(style):
                kb = self.make_kb()
                self.write(kb.parent / "People" / "Samuel Lee.md", f"---\n{style}\n---\n{BODY_OVER_200_CHARS}")
                self.write(kb / "Concepts" / "A.md", f"Ask [[Sammy]]. {BODY_OVER_200_CHARS}")
                broken = self.section(self.review(kb), "Broken links")
                self.assertEqual(len(broken), 1)
                self.assertIn("[[Samuel Lee|Sammy]]", broken[0])

    def two_clients(self):
        acme = self.make_kb("Acme", "Alpha")
        self.run_script("kb_init.py", "kb", "--vault", self.vault, "--client", "Globex", "--kb", "Beta")
        return acme, self.vault / "Clients" / "Globex" / "Beta"

    def test_a_link_that_opens_another_clients_note_is_reported(self):
        acme, globex = self.two_clients()
        self.write(acme / "Decisions Log.md", BODY_OVER_200_CHARS)
        self.write(globex / "Concepts" / "Status.md", f"See [[Decisions Log]]. {BODY_OVER_200_CHARS}")
        stray = self.section(self.review(globex), "another client or project")
        self.assertEqual(len(stray), 1)
        self.assertIn("Acme", stray[0])

    def test_the_same_goes_when_both_clients_have_the_page(self):
        acme, globex = self.two_clients()
        for kb in (acme, globex):
            self.write(kb / "Overview.md", BODY_OVER_200_CHARS)
        self.write(globex / "Concepts" / "Bare.md", f"See [[Overview]]. {BODY_OVER_200_CHARS}")
        self.write(globex / "Concepts" / "Full.md", f"See [[Beta/Overview|Overview]]. {BODY_OVER_200_CHARS}")
        stray = self.section(self.review(globex), "another client or project")
        self.assertEqual(len(stray), 1)
        self.assertIn("Bare", stray[0])

    def test_a_deliberate_link_to_another_client_is_allowed(self):
        acme, globex = self.two_clients()
        self.write(acme / "Decisions Log.md", BODY_OVER_200_CHARS)
        self.write(globex / "Concepts" / "Status.md", f"See [[Acme/Alpha/Decisions Log]]. {BODY_OVER_200_CHARS}")
        self.assertEqual(self.section(self.review(globex), "another client or project"), [])

    def test_two_notes_with_one_name_are_checked_separately(self):
        kb = self.make_kb()
        self.write(kb / "Overview.md", BODY_OVER_200_CHARS)
        self.write(kb / "Entities" / "Payments.md", f"[[Alpha/Overview]] {BODY_OVER_200_CHARS}")
        self.write(kb / "Concepts" / "Payments.md", BODY_OVER_200_CHARS)
        lonely = self.section(self.review(kb), "Disconnected")
        self.assertEqual(len(lonely), 1)
        self.assertIn("Concepts/Payments", lonely[0])


class ManifestTests(Case):
    def status(self, kb):
        return json.loads(self.run_script("kb_manifest.py", "status", "--kb", kb))

    def test_parallel_records_are_all_kept(self):
        kb = self.make_kb()
        names = [f"doc{i}.txt" for i in range(24)]
        for n in names:
            self.write(kb / ".raw" / n, n)
        jobs = [subprocess.Popen([sys.executable, str(SCRIPTS / "kb_manifest.py"), "record", "--kb", str(kb),
                                  "--source", n, "--notes", f"Sources/{n}.md"],
                                 env=self.env, stdout=subprocess.DEVNULL) for n in names]
        self.assertEqual([j.wait() for j in jobs], [0] * len(jobs))
        self.assertEqual(self.status(kb)["summary"],
                         {"new": 0, "changed": 0, "unchanged": 24, "deleted": 0})

    def test_a_repo_scan_is_not_a_pending_source(self):
        kb = self.make_kb()
        self.write(self.tmp / "shop" / "main.py", "print(1)\n")
        self.run_script("kb_repo_scan.py", "--path", self.tmp / "shop",
                        "--out", kb / ".raw" / "_scan-shop.json")
        self.write(kb / ".raw" / "Brief.txt", "A real source")
        self.assertEqual([s["path"] for s in self.status(kb)["sources"]], ["Brief.txt"])

    def test_a_scan_recorded_by_an_older_version_is_not_reported_deleted(self):
        kb = self.make_kb()
        self.write(kb / ".manifest.json", json.dumps(
            {"sources": {"_scan-shop.json": {"hash": "x", "notes": []}}, "repos": {}}))
        self.assertEqual(self.status(kb)["deleted"], [])

    def test_a_damaged_manifest_is_never_overwritten(self):
        kb = self.make_kb()
        self.write(kb / ".raw" / "Brief.txt", "A real source")
        damaged = '<<<<<<< HEAD\n{"sources": {"Old.txt": {}}}'
        self.write(kb / ".manifest.json", damaged)
        out = subprocess.run([sys.executable, str(SCRIPTS / "kb_manifest.py"), "record", "--kb", str(kb),
                              "--source", "Brief.txt"], capture_output=True, text=True, env=self.env)
        self.assertNotEqual(out.returncode, 0)
        self.assertEqual((kb / ".manifest.json").read_text(encoding="utf-8"), damaged)


class RepoScanTests(Case):
    def scan(self, files):
        repo = Path(tempfile.mkdtemp(dir=self.tmp))
        for path, text in files.items():
            self.write(repo / path, text)
        return json.loads(self.run_script("kb_repo_scan.py", "--path", repo))

    def edges(self, files):
        return {(e["from"], e["to"]) for e in self.scan(files)["internal_edges"]}

    def test_typescript_app_under_src(self):
        self.assertEqual(self.edges({
            "src/core/x.ts": "export const x = 1",
            "src/api/a.ts": 'import { x } from "../core/x"',
            "src/ui/u.tsx": 'import { a } from "@/api/a"\nimport React from "react"',
            "next.config.js": "module.exports = {}",
            "tests/a.test.ts": 'import { a } from "../src/api/a"',
        }), {("src/api", "src/core"), ("src/ui", "src/api"), ("tests", "src/api")})

    def test_python_package_flat_and_under_src(self):
        for root in ("", "src/"):
            with self.subTest(root or "flat"):
                self.assertEqual(self.edges({
                    f"{root}shop/__init__.py": "",
                    f"{root}shop/core/__init__.py": "",
                    f"{root}shop/core/db.py": "import logging\n",
                    f"{root}shop/logging/__init__.py": "",
                    f"{root}shop/api/__init__.py": "",
                    f"{root}shop/api/a.py": "from shop.core import db\n",
                    f"{root}shop/jobs/__init__.py": "",
                    f"{root}shop/jobs/j.py": "from ..core import db\nfrom .. import api\n",
                    "tests/test_a.py": "from shop import api\n",
                }), {(f"{root}shop/api", f"{root}shop/core"), (f"{root}shop/jobs", f"{root}shop/core"),
                     (f"{root}shop/jobs", f"{root}shop/api"), ("tests", f"{root}shop/api")})

    def test_repo_with_several_top_folders_is_unchanged(self):
        self.assertEqual(self.edges({
            "web/a.js": 'const c = require("../core/c")\nconst x = require("../../outside/x")',
            "core/c.js": "", "core/util/u.js": "",
        }), {("web", "core")})

    def test_ownership_uses_the_same_module_names(self):
        repo = self.tmp / "repo"
        self.write(repo / "src/core/x.ts", "export const x = 1\n")
        self.write(repo / "src/api/a.ts", 'import { x } from "../core/x"\n')
        git = ["git", "-C", str(repo), "-c", "user.name=Jane Doe", "-c", "user.email=jane@example.com",
               "-c", "commit.gpgsign=false"]
        for args in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "x"]):
            subprocess.run(git + args, check=True, env=self.env)
        report = json.loads(self.run_script("kb_repo_scan.py", "--path", repo))
        self.assertEqual(set(report["ownership"]), {"src/core", "src/api"})

    def test_package_json_bin_as_text_or_as_a_map(self):
        for value, found in (("./cli.js", "./cli.js"), ({"tool": "./tool.js"}, "./tool.js")):
            with self.subTest(value):
                report = self.scan({"package.json": json.dumps({"name": "x", "bin": value})})
                self.assertIn(found, [e["file"] for e in report["entry_points"]])


if __name__ == "__main__":
    unittest.main()
