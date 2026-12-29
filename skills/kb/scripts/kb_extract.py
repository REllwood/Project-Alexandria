#!/usr/bin/env python3
"""kb_extract.py - extract plain text from Office/text files using only the
standard library (+ macOS `textutil` for .docx). For PDFs, use the Read tool.

Usage: kb_extract.py <file> [--max-chars N] [--start N]
Prints extracted text to stdout. When the text is longer than --max-chars, the
output starts and ends with a PARTIAL line that gives the command for the rest.
"""
import argparse, datetime, os, posixpath, re, shutil, subprocess, sys, zipfile
import xml.etree.ElementTree as ET
from xml.sax.saxutils import unescape


def _unescape(s):
    return unescape(s, {"&#10;": "\n", "&#13;": "\n"})


def docx(path):
    # Prefer a real converter when available (textutil on macOS, pandoc anywhere);
    # fall back to a cross-platform stdlib paragraph extractor so it works everywhere.
    for cmd in (["textutil", "-convert", "txt", "-stdout", path],
                ["pandoc", path, "-t", "plain", "--wrap=none"]):
        if shutil.which(cmd[0]):
            try:
                out = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
                if out.returncode == 0 and out.stdout.strip():
                    return out.stdout
            except (OSError, subprocess.SubprocessError):
                pass
    try:
        with zipfile.ZipFile(path) as z:
            xml = z.read("word/document.xml").decode("utf-8", "ignore")
    except Exception:
        return ""
    paras = []
    for p in re.split(r"</w:p>", xml):           # one paragraph per <w:p>
        runs = re.findall(r"<w:t(?:\s[^>]*)?>(.*?)</w:t>", p, re.S)  # only the w:t text element
        line = _unescape("".join(runs)).strip()
        if line:
            paras.append(line)
    return "\n\n".join(paras)


def _tag(el):
    return el.tag.rsplit("}", 1)[-1]


def _attr(el, name):
    """An attribute by its local name (r:id and id are different attributes)."""
    prefix, _, local = name.rpartition(":")
    for key, value in el.attrib.items():
        if key.rsplit("}", 1)[-1] == local and ("}" in key) == bool(prefix):
            return value
    return None


def _related(z, part):
    folder, name = posixpath.split(part)
    rels = f"{folder}/_rels/{name}.rels"
    if rels not in z.namelist():
        return {}
    return {r.get("Id"): (r.get("Type", "").rsplit("/", 1)[-1],
                          posixpath.normpath(posixpath.join("/" + folder, r.get("Target", ""))).lstrip("/"))
            for r in ET.fromstring(z.read(rels))}


def _slide_text(xml):
    """One line per paragraph, without automatic fields such as the slide number."""
    lines = []
    for para in ET.fromstring(xml).iter():
        if _tag(para) != "p" or "drawingml" not in para.tag:
            continue
        line = "".join(t.text or "" for run in para if _tag(run) == "r"
                       for t in run if _tag(t) == "t").strip()
        if line:
            lines.append(line)
    return "\n".join(lines)


def pptx(path):
    out = []
    with zipfile.ZipFile(path) as z:
        deck = "ppt/presentation.xml"
        targets = _related(z, deck)
        order = [_attr(el, "r:id") for el in ET.fromstring(z.read(deck)).iter() if _tag(el) == "sldId"]
        for i, rid in enumerate(order, 1):
            slide = targets[rid][1]
            out.append(f"## Slide {i}\n{_slide_text(z.read(slide))}")
            for kind, part in _related(z, slide).values():
                if kind == "notesSlide":
                    notes = _slide_text(z.read(part))
                    if notes:
                        out.append(f"_Speaker notes:_ {notes}")
    return "\n\n".join(out)


# Built-in Excel number formats that show a date, a time or a duration.
TIME_FORMATS = {**dict.fromkeys([*range(14, 23), *range(27, 37), 45, 47, *range(50, 59)], "date"),
                46: "duration"}


def _format_kind(code):
    if re.search(r"\[[hms]+\]", code, re.I):
        return "duration"
    # Drop quoted text, [colours] and escaped characters before looking for d, m, y, h, s.
    code = re.sub(r'"[^"]*"|\\.|\[[^\]]*\]', "", code)
    return "date" if re.search(r"[dmyhs]", code, re.I) else None


def _time_styles(z):
    if "xl/styles.xml" not in z.namelist():
        return {}
    root = ET.fromstring(z.read("xl/styles.xml"))
    kinds = dict(TIME_FORMATS)
    for el in root.iter():
        if _tag(el) == "numFmt":
            kinds[int(el.get("numFmtId"))] = _format_kind(el.get("formatCode", ""))
    for el in root:
        if _tag(el) == "cellXfs":
            styles = [kinds.get(int(xf.get("numFmtId", 0))) for xf in el]
            return {i: kind for i, kind in enumerate(styles) if kind}
    return {}


def _time(serial, kind, date1904):
    days = float(serial)
    if kind == "duration" or days < 1:             # under 1 is a time of day with no date
        return str(datetime.timedelta(seconds=round(days * 86400)))
    if date1904:
        epoch = datetime.datetime(1904, 1, 1)
    else:                                          # Excel counts a 29 February 1900 that never happened
        epoch = datetime.datetime(1899, 12, 31 if days < 60 else 30)
    when = epoch + datetime.timedelta(seconds=round(days * 86400))
    return when.strftime("%Y-%m-%d" if when.time() == datetime.time() else "%Y-%m-%d %H:%M")


def _column(ref):
    n = 0
    for c in re.match(r"[A-Z]+", ref).group():
        n = n * 26 + ord(c) - 64
    return n - 1


def _string(el):
    """Text of a string item, without the phonetic guides Excel stores next to it."""
    return "".join(t.text or "" for part in el for t in part.iter()
                   if _tag(part) != "rPh" and _tag(t) == "t")


def _cell(cell, shared, styles, date1904):
    parts = {_tag(el): el for el in cell}
    kind = cell.get("t", "n")
    if "is" in parts:
        return _string(parts["is"])
    value = parts["v"].text if "v" in parts else None
    if value is None:
        return ""
    if kind == "s":
        return shared[int(value)]
    if kind == "b":
        return "TRUE" if value == "1" else "FALSE"
    style = styles.get(int(cell.get("s", 0)))
    if kind == "n" and style:
        return _time(value, style, date1904)
    return value


def xlsx(path):
    out = []
    with zipfile.ZipFile(path) as z:
        book_part = "xl/workbook.xml"
        book = ET.fromstring(z.read(book_part))
        targets = _related(z, book_part)
        shared = []
        if "xl/sharedStrings.xml" in z.namelist():
            shared = [_string(si) for si in ET.fromstring(z.read("xl/sharedStrings.xml"))]
        styles = _time_styles(z)
        date1904 = any(_tag(el) == "workbookPr" and el.get("date1904") in ("1", "true") for el in book)
        for sheet in book.iter():
            if _tag(sheet) != "sheet":
                continue
            kind, part = targets[_attr(sheet, "r:id")]
            if kind != "worksheet":
                continue
            rows = []
            for row in ET.fromstring(z.read(part)).iter():
                if _tag(row) != "row":
                    continue
                cells = []
                for cell in row:
                    text = _cell(cell, shared, styles, date1904)
                    if text.strip():
                        at = _column(cell.get("r")) if cell.get("r") else len(cells)
                        cells += [""] * (at - len(cells)) + [text]
                if cells:
                    rows.append(" | ".join(cells))
            if rows:
                out.append(f"### {sheet.get('name')}\n" + "\n".join(rows))
    return "\n\n".join(out)


def eml(path):
    import email
    from email import policy
    with open(path, "rb") as fh:
        msg = email.message_from_binary_file(fh, policy=policy.default)
    hdr = (f"From: {msg.get('from','')}\nTo: {msg.get('to','')}\n"
           f"Cc: {msg.get('cc','')}\nDate: {msg.get('date','')}\n"
           f"Subject: {msg.get('subject','')}\n\n")
    content = ""
    try:
        body = msg.get_body(preferencelist=("plain", "html"))
        if body is not None:
            content = body.get_content()
            if body.get_content_type() == "text/html":
                content = _unescape(re.sub(r"<[^>]+>", " ", content))
    except Exception:
        content = ""
    return hdr + content


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("file")
    ap.add_argument("--max-chars", type=int, default=120000)
    ap.add_argument("--start", type=int, default=0, help="first character to print")
    a = ap.parse_args()
    ext = os.path.splitext(a.file)[1].lower()
    if ext == ".docx":
        text = docx(a.file)
    elif ext == ".pptx":
        text = pptx(a.file)
    elif ext == ".xlsx":
        text = xlsx(a.file)
    elif ext == ".eml":
        text = eml(a.file)
    elif ext in (".txt", ".md", ".csv", ".tsv", ".rtf"):
        text = open(a.file, encoding="utf-8", errors="ignore").read()
    elif ext == ".pdf":
        text = f"[PDF: {a.file} — read it with the Read tool, which extracts PDF text directly.]"
    else:
        text = f"[Unsupported type {ext}: {a.file}]"
    text = text or "[no text extracted]"
    end = a.start + a.max_chars
    shown = text[a.start:end]
    if end < len(text):
        notice = (f"[PARTIAL: characters {a.start}-{end} of {len(text)}. "
                  f"Read the rest with --start {end}]")
        shown = f"{notice}\n{shown}\n{notice}"
    sys.stdout.write(shown)


if __name__ == "__main__":
    main()
