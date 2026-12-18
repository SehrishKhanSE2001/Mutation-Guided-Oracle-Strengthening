"""
make_report.py -- builds ONE readable HTML page from your MUTGEN run.

It shows:
  1. The mutants PIT generated, before and after the LLM step (killed / survived, line, code).
  2. The exact prompt MUTGEN sent to the LLM (pulled out of gen_run4.log).
  3. The tests the LLM added to the test file (baseline vs after), with duplicates grouped.

Run from C:\\MUTGEN\\HumanEval-Java_fromscratch :
    python ..\\scripts\\make_report.py
Then open readable_report.html in your browser (double-click it; no Live Server needed).

Optional arguments (all have defaults):
    --before pit_before\\mutations.xml   --after pit_after\\mutations.xml
    --base ..\\ESTest.baseline.java      --final ..\\ESTest.after_gen.java
    --log gen_run4.log                   --source src\\main\\java\\original\\id_0.java
    --out readable_report.html
"""
import argparse
import ast
import collections
import html
import re
import xml.etree.ElementTree as ET
from pathlib import Path


def read_text(path):
    """Read a file that may be UTF-8 or UTF-16 (PowerShell's Tee-Object writes UTF-16)."""
    raw = Path(path).read_bytes()
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return raw.decode("utf-16", errors="replace")
    return raw.decode("utf-8", errors="replace")


def killer_name(raw):
    """PIT writes e.g. original.X_ESTest.[engine:junit]/[class:...]/[method:test1()] or X_ESTest.test1."""
    mm = re.search(r"\[method:([^\]]+?)(?:\(\))?\]", raw)
    if mm:
        return mm.group(1)
    return raw.split(".")[-1] if raw else ""


def load_mutants(xml_path):
    rows = []
    for m in ET.parse(xml_path).getroot().iter("mutation"):
        rows.append({
            "status": m.get("status", "?"),
            "line": int(m.findtext("lineNumber", "0")),
            "desc": (m.findtext("description") or "").strip(),
            "mutator": (m.findtext("mutator") or "").split(".")[-1],
            "killer": killer_name(m.findtext("killingTest") or ""),
        })
    return rows


def mutant_table(rows, src_lines):
    out = ["<table><tr><th>Status</th><th>Line</th><th>Code on that line</th><th>What PIT changed</th><th>Killed by test</th></tr>"]
    for r in rows:
        code = src_lines[r["line"] - 1].strip() if 0 < r["line"] <= len(src_lines) else ""
        cls = "bad" if r["status"] in ("SURVIVED", "NO_COVERAGE") else "ok"
        killer = html.escape(r["killer"][:60]) if r["killer"] else ""
        out.append(f"<tr class='{cls}'><td>{r['status']}</td><td>{r['line']}</td><td><code>{html.escape(code)}</code></td>"
                   f"<td>{html.escape(r['desc'])}</td><td>{killer}</td></tr>")
    out.append("</table>")
    killed = sum(1 for r in rows if r["status"] == "KILLED")
    out.append(f"<p><b>{killed} of {len(rows)} killed = {killed / max(len(rows), 1):.0%}</b></p>")
    return "\n".join(out)


def extract_tests(java_text):
    """Return {method_name: full_code} for every @Test method (brace matching)."""
    tests = {}
    for m in re.finditer(r"@Test[^\n]*\n", java_text):
        start = m.start()
        brace = java_text.find("{", m.end())
        if brace == -1:
            continue
        depth, i = 0, brace
        while i < len(java_text):
            if java_text[i] == "{":
                depth += 1
            elif java_text[i] == "}":
                depth -= 1
                if depth == 0:
                    break
            i += 1
        code = java_text[start:i + 1]
        name = re.search(r"void\s+(\w+)\s*\(", code)
        if name:
            tests[name.group(1)] = code
    return tests


def find_prompt(log_text):
    for line in log_text.splitlines():
        if "prompt for generation:" in line:
            mm = re.search(r"\$(\{.*\})\s*---------", line)
            if mm:
                try:
                    return ast.literal_eval(mm.group(1))
                except Exception:
                    pass
    return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--before", default="pit_before/mutations.xml")
    ap.add_argument("--after", default="pit_after/mutations.xml")
    ap.add_argument("--base", default="../ESTest.baseline.java")
    ap.add_argument("--final", default="../ESTest.after_gen.java")
    ap.add_argument("--log", default="gen_run4.log")
    ap.add_argument("--source", default="src/main/java/original/id_0.java")
    ap.add_argument("--out", default="readable_report.html")
    a = ap.parse_args()

    src_lines = read_text(a.source).splitlines()
    parts = ["<h1>MUTGEN run report</h1>"]

    parts.append("<h2>1. Mutants BEFORE the LLM step (EvoSuite tests only)</h2>")
    parts.append(mutant_table(load_mutants(a.before), src_lines))
    parts.append("<h2>2. Mutants AFTER the LLM step (EvoSuite + LLM tests)</h2>")
    parts.append(mutant_table(load_mutants(a.after), src_lines))

    parts.append("<h2>3. The prompt MUTGEN sent to the LLM</h2>")
    prompt = find_prompt(read_text(a.log)) if Path(a.log).exists() else None
    if prompt:
        parts.append("<h3>System prompt</h3><pre>" + html.escape(prompt.get("system", "")) + "</pre>")
        parts.append("<h3>User prompt</h3><pre>" + html.escape(prompt.get("user", "")) + "</pre>")
    else:
        parts.append("<p>Could not find 'prompt for generation' in the log.</p>")

    base = extract_tests(read_text(a.base))
    final = extract_tests(read_text(a.final))
    added = {n: c for n, c in final.items() if n not in base}
    parts.append(f"<h2>4. Tests the LLM added ({len(added)} kept; baseline had {len(base)}, final file has {len(final)})</h2>")
    groups = collections.OrderedDict()
    for n, c in added.items():
        key = re.sub(r"void\s+\w+\s*\(", "void NAME(", c)
        groups.setdefault(key, []).append(n)
    parts.append(f"<p>{len(added)} tests, but only <b>{len(groups)} distinct</b> test bodies "
                 f"(names ignored). Groups with more than one name are copies.</p>")
    for key, names in groups.items():
        short = ", ".join(n if len(n) < 60 else n[:57] + "..." for n in names[:3])
        more = f" (+{len(names) - 3} more copies)" if len(names) > 3 else ""
        parts.append(f"<h4>{len(names)} test(s): {html.escape(short)}{more}</h4><pre>{html.escape(key)}</pre>")

    page = ("<html><head><meta charset='utf-8'><title>MUTGEN report</title><style>"
            "body{font-family:Segoe UI,Arial;margin:30px;max-width:1100px}"
            "table{border-collapse:collapse}td,th{border:1px solid #bbb;padding:5px 9px;text-align:left}"
            "tr.bad td{background:#ffd6d6}tr.ok td{background:#e3f6e3}"
            "pre{background:#f4f4f4;padding:10px;overflow-x:auto;white-space:pre-wrap}</style></head><body>"
            + "\n".join(parts) + "</body></html>")
    Path(a.out).write_text(page, encoding="utf-8")
    print(f"Wrote {a.out}  ({len(added)} added tests, {len(groups)} distinct)")


if __name__ == "__main__":
    main()