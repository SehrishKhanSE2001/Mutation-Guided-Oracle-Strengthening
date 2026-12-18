"""
batch_run.py -- run MUTGEN on multiple HumanEval-Java classes (Windows-friendly).

Place this file in:
    C:\\MUTGEN_WORK\\scripts\\batch_run.py

Run it from:
    C:\\MUTGEN_WORK\\HumanEval-Java_fromscratch

The runner:
  1. Restores each Java source from backup.
  2. Generates a short source description with the configured Ollama model.
  3. Removes Java comments and empty lines from the working source.
  4. Temporarily inserts the description into MUTGEN's installed prompt template.
  5. Runs baseline EvoSuite tests and PIT.
  6. Runs MUTGEN iteratively, validating and measuring PIT after each iteration.
  7. Saves each iteration's test suite, logs, and PIT report separately.

No surviving-mutant descriptions are manually injected into the prompt.
"""

import argparse
import csv
import json
import os
import random
import re
import shutil
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path

import mutahunter


# ---------------------------------------------------------------------------
# Paths and configuration
# ---------------------------------------------------------------------------

ROOT = Path(os.path.abspath(Path(__file__).parent.parent))
PROJ = ROOT / "HumanEval-Java_fromscratch"

BACKUP_SRC = PROJ / "backup" / "src" / "main" / "java" / "original"
EVO_TESTS = PROJ / ".evosuite" / "best-tests" / "original"

SRC_DIR = PROJ / "src" / "main" / "java" / "original"
TEST_DIR = PROJ / "src" / "test" / "java" / "original"

# MUTGEN loads this template from the installed Python package, not from
# the project-root source folder.
TEMPLATE = (
    Path(list(mutahunter.__path__)[0])
    / "core"
    / "templates"
    / "test_generation"
    / "test_generator_user.txt"
)

INDEX = ROOT / "index_humaneval_java.csv"
RESULTS = ROOT / "results"

EXTRA_IMPORTS = [
    "import java.util.*;",
    "import java.util.stream.*;",
    "import java.util.function.*;",
]


# ---------------------------------------------------------------------------
# General helpers
# ---------------------------------------------------------------------------

def read_text(path):
    raw = Path(path).read_bytes()

    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return raw.decode("utf-16", errors="replace")

    return raw.decode("utf-8", errors="replace")


def write_lf(path, text):
    """Write UTF-8 with LF endings; avoid CR CR LF on Windows."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)

    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text.replace("\r\n", "\n").replace("\r", "\n"))


def class_name_of(java_path):
    text = read_text(java_path)
    match = re.search(
        r"^\s*(?:(?:public|final|abstract)\s+)*class\s+(\w+)",
        text,
        re.MULTILINE,
    )
    return match.group(1) if match else None


def read_index():
    ids = []

    for token in re.split(r"[\s,]+", read_text(INDEX)):
        if token and token not in ids:
            ids.append(token)

    return ids


def count_tests(java_path):
    java_path = Path(java_path)

    if not java_path.exists():
        return 0

    return len(re.findall(r"@Test\b", read_text(java_path)))


def parse_pit(xml_path):
    """Return PIT totals; NON_VIABLE mutants are excluded from the score."""
    mutations = []

    for mutation in ET.parse(xml_path).getroot().iter("mutation"):
        mutations.append(
            {
                "status": mutation.get("status", "?"),
                "detected": mutation.get("detected") == "true",
                "line": int(mutation.findtext("lineNumber", "0")),
                "desc": (mutation.findtext("description") or "").strip(),
                "mutator": (mutation.findtext("mutator") or "").split(".")[-1],
            }
        )

    valid = [item for item in mutations if item["status"] != "NON_VIABLE"]
    killed = sum(1 for item in valid if item["detected"])
    live = [
        item
        for item in valid
        if item["status"] in ("SURVIVED", "NO_COVERAGE")
    ]

    return {
        "total": len(valid),
        "killed": killed,
        "survived": len(live),
        "score": killed / len(valid) if valid else None,
        "live": live,
    }


def parse_gen_log(path):
    text = read_text(path) if Path(path).exists() else ""
    match = re.search(r"total fails: (\d+), fixed: (\d+)", text)

    return {
        "gen_total_fails": int(match.group(1)) if match else None,
        "gen_fixed": int(match.group(2)) if match else None,
        "gen_logged_tests": len(
            re.findall(r"new test for generation:", text)
        ),
        "gen_passed_events": len(
            re.findall(r"INFO: Test passed for", text)
        ),
        "gen_crash": (
            "Traceback (most recent call last)" in
            text.split("total fails:")[0][-4000:]
            if not match
            else False
        ),
    }


def run_cmd(cmd, log_path, timeout, cwd=PROJ, env=None, dry=False):
    """
    Run a command and write combined stdout/stderr to log_path.
    Return (return_code, elapsed_seconds, timed_out).
    """
    print("   $", " ".join(str(item) for item in cmd))

    if dry:
        return 0, 0.0, False

    log_path = Path(log_path)
    log_path.parent.mkdir(parents=True, exist_ok=True)

    start = time.time()

    with open(log_path, "wb") as log_file:
        process = subprocess.Popen(
            [str(item) for item in cmd],
            cwd=str(cwd),
            stdout=log_file,
            stderr=subprocess.STDOUT,
            env=env,
        )

        try:
            return_code = process.wait(timeout=timeout)
            return return_code, time.time() - start, False

        except subprocess.TimeoutExpired:
            subprocess.run(
                ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                capture_output=True,
            )
            return -1, time.time() - start, True


def tail(path, n=12):
    try:
        return "\n".join(read_text(path).splitlines()[-n:])
    except Exception:
        return ""


def keep_awake():
    """Prevent Windows from entering sleep while the batch is running."""
    try:
        import ctypes

        ctypes.windll.kernel32.SetThreadExecutionState(
            0x80000000 | 0x00000001
        )
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Source preprocessing
# ---------------------------------------------------------------------------

def generate_source_summary(source_text, model, api_base):
    """
    Ask the local OpenAI-compatible Ollama endpoint for a 1-3 sentence
    description of the original Java source.
    """
    try:
        from openai import OpenAI
    except ImportError as exc:
        raise RuntimeError(
            "The 'openai' Python package is required for Ollama summary "
            "generation. Install it in the Python environment used to run "
            "batch_run.py."
        ) from exc

    client = OpenAI(
        base_url=api_base.rstrip("/") + "/v1",
        api_key="sk-no-key-required",
        timeout=180,
    )

    summary_model = model.removeprefix("ollama/")

    prompt = (
        "Summarize the following Java source code in 1-3 sentences, "
        "including its purpose and input format (if applicable).\n\n"
        "```java\n"
        f"{source_text}\n"
        "```"
    )

    response = client.chat.completions.create(
        model=summary_model,
        messages=[
            {
                "role": "user",
                "content": prompt,
            }
        ],
    )

    summary = (response.choices[0].message.content or "").strip()

    if not summary:
        raise RuntimeError(
            "Ollama returned an empty source-code description."
        )

    return summary


def remove_java_comments_and_empty_lines(source):
    """
    Remove // comments, /* ... */ comments, and blank lines while preserving
    comment-like text inside Java string and character literals.

    This is a lightweight lexer suitable for the HumanEval-Java sources.
    """
    output = []
    current_line = []
    state = "normal"
    index = 0

    while index < len(source):
        char = source[index]
        next_char = source[index + 1] if index + 1 < len(source) else ""

        if state == "normal":
            if char == '"' :
                current_line.append(char)
                state = "string"
                index += 1
                continue

            if char == "'":
                current_line.append(char)
                state = "char"
                index += 1
                continue

            if char == "/" and next_char == "/":
                state = "line_comment"
                index += 2
                continue

            if char == "/" and next_char == "*":
                state = "block_comment"
                index += 2
                continue

            if char == "\n":
                line = "".join(current_line).strip()
                if line:
                    output.append(line)
                current_line = []
                index += 1
                continue

            current_line.append(char)
            index += 1
            continue

        if state == "string":
            current_line.append(char)

            if char == "\\" and next_char:
                current_line.append(next_char)
                index += 2
                continue

            if char == '"':
                state = "normal"

            index += 1
            continue

        if state == "char":
            current_line.append(char)

            if char == "\\" and next_char:
                current_line.append(next_char)
                index += 2
                continue

            if char == "'":
                state = "normal"

            index += 1
            continue

        if state == "line_comment":
            if char == "\n":
                line = "".join(current_line).strip()
                if line:
                    output.append(line)
                current_line = []
                state = "normal"

            index += 1
            continue

        if state == "block_comment":
            if char == "*" and next_char == "/":
                state = "normal"
                index += 2
                continue

            if char == "\n":
                # Preserve line boundaries while dropping comment content.
                line = "".join(current_line).strip()
                if line:
                    output.append(line)
                current_line = []

            index += 1
            continue

    final_line = "".join(current_line).strip()

    if final_line:
        output.append(final_line)

    return "\n".join(output) + "\n"


def insert_source_description(summary):
    """
    Insert the generated description before '## Source File' in the
    installed MUTGEN test-generation prompt template.
    """
    template_text = read_text(TEMPLATE)

    marker = re.compile(r"(?m)^## Source (?:File|Code)\s*$")

    replacement = (
        "## Source code description\n"
        f"{summary}\n\n"
        "## Source File"
    )

    updated_text, replacements = marker.subn(
        lambda _: replacement,
        template_text,
        count=1,
    )

    if replacements != 1:
        raise RuntimeError(
            "Could not find the '## Source File' heading in the installed "
            f"MUTGEN prompt template: {TEMPLATE}"
        )

    write_lf(TEMPLATE, updated_text)


def preprocess_source(cid, model, api_base):
    """
    Generate a description from the untouched source, remove comments and
    blank lines from the working source, then update the installed prompt.
    """
    source_path = SRC_DIR / f"{cid}.java"

    if not source_path.exists():
        raise FileNotFoundError(
            f"Working Java source was not found: {source_path}"
        )

    original_source = read_text(source_path)

    # The description must be generated before comments are removed.
    summary = generate_source_summary(
        original_source,
        model,
        api_base,
    )

    cleaned_source = remove_java_comments_and_empty_lines(
        original_source
    )
    write_lf(source_path, cleaned_source)

    insert_source_description(summary)

    print("   Source preprocessing completed.")
    print("   Prompt template:", TEMPLATE)


# ---------------------------------------------------------------------------
# Select classes
# ---------------------------------------------------------------------------

def cmd_select(args):
    ids = read_index()
    excluded = set(filter(None, (args.exclude or "").split(",")))

    pool = [
        class_id
        for class_id in ids
        if class_id not in excluded
        and (BACKUP_SRC / f"{class_id}.java").exists()
        and class_name_of(BACKUP_SRC / f"{class_id}.java")
    ]

    chosen = random.Random(args.seed).sample(
        pool,
        min(args.n, len(pool)),
    )

    RESULTS.mkdir(parents=True, exist_ok=True)

    with open(
        RESULTS / "classes.csv",
        "w",
        newline="",
        encoding="utf-8",
    ) as csv_file:
        writer = csv.writer(csv_file)
        writer.writerow(["id", "class_name"])

        for class_id in chosen:
            writer.writerow(
                [
                    class_id,
                    class_name_of(BACKUP_SRC / f"{class_id}.java"),
                ]
            )

    SRC_DIR.mkdir(parents=True, exist_ok=True)

    for old_file in SRC_DIR.glob("*.java"):
        old_file.unlink()

    for class_id in chosen:
        shutil.copy(
            BACKUP_SRC / f"{class_id}.java",
            SRC_DIR / f"{class_id}.java",
        )

    print(
        f"Selected {len(chosen)} classes (seed {args.seed}) "
        f"-> {RESULTS / 'classes.csv'}"
    )
    print("Copied them to", SRC_DIR)
    print("\nNEXT (JDK 8 terminal) - generate EvoSuite tests once:")
    print("  cd", PROJ)
    print(
        '  mvn "-Dmaven.compiler.source=1.8" '
        '"-Dmaven.compiler.target=1.8" '
        "compile evosuite:generate evosuite:export"
    )
    print("Tests should appear in", EVO_TESTS)


# ---------------------------------------------------------------------------
# Prepare workspace
# ---------------------------------------------------------------------------

def prepare_workspace(
    cid,
    cname,
    extra_imports,
    model,
    api_base,
    preprocess=True,
    keep_verify=False,
):
    """
    Prepare one class's source and EvoSuite test in the project workspace.

    preprocess=False is used by --dry-run so that dry-run does not call
    Ollama or modify the installed MUTGEN prompt template.
    """
    shutil.rmtree(PROJ / "target", ignore_errors=True)

    for directory in (SRC_DIR, TEST_DIR):
        directory.mkdir(parents=True, exist_ok=True)

        for old_file in (
            list(directory.glob("*.java"))
            + list(directory.glob("*.bak"))
        ):
            old_file.unlink()

    shutil.copy(
        BACKUP_SRC / f"{cid}.java",
        SRC_DIR / f"{cid}.java",
    )

    if preprocess:
        preprocess_source(cid, model, api_base)

    for test_file in EVO_TESTS.glob(f"{cname}_ESTest*.java"):
        shutil.copy(test_file, TEST_DIR / test_file.name)

    est = TEST_DIR / f"{cname}_ESTest.java"

    if not est.exists():
        raise FileNotFoundError(
            f"Expected EvoSuite test file was not copied: {est}"
        )

    test_text = read_text(est)

    if not keep_verify:
        test_text = test_text.replace(
            'verifyException("java.util.SubList", e);',
            "// Removed invalid EvoSuite exception-origin metadata.",
        )

    test_text = re.sub(
        r"separateClassLoader\s*=\s*true",
        "separateClassLoader = false",
        test_text,
    )

    if extra_imports:
        missing_imports = [
            item for item in EXTRA_IMPORTS if item not in test_text
        ]

        if missing_imports:
            test_text, replacements = re.subn(
                r"(^package [\w.]+;\s*\r?\n)",
                lambda match: (
                    match.group(1)
                    + "\n".join(missing_imports)
                    + "\n"
                ),
                test_text,
                count=1,
                flags=re.MULTILINE,
            )

            if replacements == 0:
                print(
                    "   WARNING: package declaration not found; "
                    "common imports were not inserted."
                )

    write_lf(est, test_text)

    return est


# ---------------------------------------------------------------------------
# Run one class
# ---------------------------------------------------------------------------

def process_class(cid, cname, args, mvn, env):
    out = RESULTS / cid
    out.mkdir(parents=True, exist_ok=True)

    row = {
        "id": cid,
        "class_name": cname,
        "model": args.model,
        "iterations_requested": args.iterations,
        "inject": False,
        "extra_imports": not args.no_extra_imports,
        "status": "started",
        "iterations": [],
    }

    start_time = time.time()

    if not list(EVO_TESTS.glob(f"{cname}_ESTest.java")):
        row["status"] = "no_evosuite_tests"
        return row

    est = prepare_workspace(
        cid,
        cname,
        not args.no_extra_imports,
        args.model,
        args.api_base,
        preprocess=not args.dry_run,
        keep_verify=args.keep_verify,
    )

    pit_command = [
        mvn,
        "test-compile",
        "org.pitest:pitest-maven:mutationCoverage",
        f"-DtargetClasses=original.{cname}",
        f"-DtargetTests=original.{cname}_ESTest",
        "-DtimestampedReports=false",
        "-DoutputFormats=HTML,XML",
    ]

    # ------------------------------------------------------------------
    # Baseline: EvoSuite tests before MUTGEN
    # ------------------------------------------------------------------

    baseline_dir = out / "baseline"
    baseline_dir.mkdir(exist_ok=True)

    rc, _, timed_out = run_cmd(
        [mvn, "test"],
        baseline_dir / "test.log",
        900,
        env=env,
        dry=args.dry_run,
    )

    if rc != 0:
        row.update(
            status="baseline_tests_fail",
            note=tail(baseline_dir / "test.log", 6),
        )
        return row

    shutil.copy(est, baseline_dir / "ESTest.java")
    row["tests_baseline"] = count_tests(est)
    row["tests_before"] = row["tests_baseline"]

    rc, _, timed_out = run_cmd(
        pit_command,
        baseline_dir / "pit.log",
        1200,
        env=env,
        dry=args.dry_run,
    )

    if rc != 0:
        row.update(
            status="pit_before_fail",
            note=tail(baseline_dir / "pit.log", 6),
        )
        return row

    if not args.dry_run:
        baseline_report = PROJ / "target" / "pit-reports"

        if not (baseline_report / "mutations.xml").exists():
            raise FileNotFoundError(
                "PIT completed but target/pit-reports/mutations.xml "
                "was not found."
            )

        shutil.rmtree(
            baseline_dir / "pit_report",
            ignore_errors=True,
        )
        shutil.copytree(
            baseline_report,
            baseline_dir / "pit_report",
        )

        before = parse_pit(
            baseline_dir / "pit_report" / "mutations.xml"
        )

        row.update(
            mutants_before=before["total"],
            killed_before=before["killed"],
            survived_before=before["survived"],
            score_before=before["score"],
        )

        if before["survived"] == 0:
            row["status"] = "no_survivors"
            row["total_seconds"] = round(time.time() - start_time)
            return row

    # ------------------------------------------------------------------
    # MUTGEN iterations
    # ------------------------------------------------------------------

    generation_command = [
        sys.executable,
        "-m",
        "mutahunter.main",
        "gen",
        "--test-command",
        "mvn.cmd test",
        "--source-file-path",
        f"src/main/java/original/{cid}.java",
        "--test-file-path",
        f"src/test/java/original/{cname}_ESTest.java",
        "--coverage-type",
        "jacoco",
        "--model",
        args.model,
        "--max-attempts",
        "1",
    ]

    if args.api_base:
        generation_command += [
            "--api-base",
            args.api_base,
        ]

    generation_env = dict(
        env,
        PYTHONPATH=str(ROOT),
        PYTHONIOENCODING="utf-8",
    )

    # No survivor-mutant injection is performed here.
    # Each iteration starts from the accumulated test suite left by the
    # preceding iteration, and each iteration's artifacts are saved apart.
    for iteration in range(1, args.iterations + 1):
        iter_dir = out / f"iter{iteration}"
        iter_dir.mkdir(parents=True, exist_ok=True)

        print(
            f"\n   --- MUTGEN iteration "
            f"{iteration}/{args.iterations} ---"
        )

        shutil.copy(
            est,
            iter_dir / "ESTest.before.java",
        )
        tests_before = count_tests(est)

        rc, generation_seconds, timed_out = run_cmd(
            generation_command,
            iter_dir / "gen.log",
            args.gen_timeout,
            env=generation_env,
            dry=args.dry_run,
        )

        gen_info = parse_gen_log(iter_dir / "gen.log")

        iteration_row = {
            "iteration": iteration,
            "tests_before": tests_before,
            "gen_seconds": round(generation_seconds),
            "gen_status": (
                "timeout"
                if timed_out
                else ("ok" if rc == 0 else "crash")
            ),
            **gen_info,
        }

        if rc != 0:
            iteration_row["status"] = (
                "generation_timeout"
                if timed_out
                else "generation_crash"
            )
            row["iterations"].append(iteration_row)
            row["status"] = iteration_row["status"]
            row["failed_iteration"] = iteration
            row["total_seconds"] = round(time.time() - start_time)
            return row

        if not args.dry_run:
            shutil.copy(
                est,
                iter_dir / "ESTest.after.java",
            )

        tests_after = count_tests(est)
        iteration_row["tests_after"] = tests_after
        iteration_row["tests_added"] = tests_after - tests_before

        # Validate the accumulated test suite.
        rc, _, timed_out = run_cmd(
            [mvn, "test"],
            iter_dir / "test.log",
            900,
            env=env,
            dry=args.dry_run,
        )

        if rc != 0:
            iteration_row["status"] = "tests_fail"
            iteration_row["note"] = tail(
                iter_dir / "test.log",
                6,
            )
            row["iterations"].append(iteration_row)
            row["status"] = "iteration_tests_fail"
            row["failed_iteration"] = iteration
            row["total_seconds"] = round(time.time() - start_time)
            return row

        # Measure mutation score after this iteration.
        rc, _, timed_out = run_cmd(
            pit_command,
            iter_dir / "pit.log",
            1800,
            env=env,
            dry=args.dry_run,
        )

        if rc != 0:
            iteration_row["status"] = "pit_fail"
            iteration_row["note"] = tail(
                iter_dir / "pit.log",
                6,
            )
            row["iterations"].append(iteration_row)
            row["status"] = "iteration_pit_fail"
            row["failed_iteration"] = iteration
            row["total_seconds"] = round(time.time() - start_time)
            return row

        if not args.dry_run:
            pit_report = PROJ / "target" / "pit-reports"

            if not (pit_report / "mutations.xml").exists():
                raise FileNotFoundError(
                    f"PIT report missing after iteration {iteration}: "
                    f"{pit_report / 'mutations.xml'}"
                )

            shutil.rmtree(
                iter_dir / "pit_report",
                ignore_errors=True,
            )
            shutil.copytree(
                pit_report,
                iter_dir / "pit_report",
            )

            after = parse_pit(
                iter_dir / "pit_report" / "mutations.xml"
            )

            iteration_row.update(
                mutants_after=after["total"],
                killed_after=after["killed"],
                survived_after=after["survived"],
                score_after=after["score"],
            )

        iteration_row["status"] = "ok"
        row["iterations"].append(iteration_row)

        print(
            f"   Iteration {iteration}: "
            f"tests {tests_before} -> {tests_after}, "
            f"mutation score = "
            f"{iteration_row.get('score_after', 'n/a')}"
        )

    # Expose the final iteration's metrics at the top level for CSV summary.
    if row["iterations"]:
        last = row["iterations"][-1]

        row["tests_after"] = last.get("tests_after")
        row["score_after"] = last.get("score_after")
        row["killed_after"] = last.get("killed_after")
        row["survived_after"] = last.get("survived_after")
        row["mutants_after"] = last.get("mutants_after")
        row["gen_total_fails"] = last.get("gen_total_fails")
        row["gen_fixed"] = last.get("gen_fixed")

    row["status"] = "ok"
    row["total_seconds"] = round(time.time() - start_time)

    return row


# ---------------------------------------------------------------------------
# Run selected classes
# ---------------------------------------------------------------------------

def cmd_run(args):
    classes_csv = RESULTS / "classes.csv"

    if not classes_csv.exists():
        sys.exit("Run 'select' first, or create results/classes.csv.")

    mvn = shutil.which("mvn.cmd") or shutil.which("mvn")

    if not args.dry_run and not mvn:
        sys.exit(
            "Maven (mvn.cmd) not found on PATH in this terminal."
        )

    if not args.dry_run and " " in mvn:
        sys.exit(
            f"The Maven in use has a space in its path:\n  {mvn}\n"
            "PIT's helper process can fail with MINION_DIED when Maven "
            "is under a path containing spaces. Put a Maven folder "
            "without spaces first on PATH, for example:\n"
            '  $env:PATH = '
            '"C:\\Maven\\apache-maven-3.9.16\\bin;$env:PATH"'
        )

    if not args.dry_run:
        version_output = subprocess.run(
            ["java", "-version"],
            capture_output=True,
            text=True,
        ).stderr

        version_match = re.search(
            r'version "(\d+)',
            version_output,
        )

        if not version_match or int(version_match.group(1)) < 11:
            first_line = (
                version_output.splitlines()[0]
                if version_output
                else "none"
            )
            sys.exit(
                "Java 11+ is needed for this step "
                f"(found: {first_line}). Use the JDK 11 terminal."
            )

        if args.model.startswith("ollama/"):
            try:
                import urllib.request

                urllib.request.urlopen(
                    args.api_base.rstrip("/") + "/api/tags",
                    timeout=4,
                )
            except Exception:
                print(
                    "WARNING: could not reach Ollama at",
                    args.api_base,
                )

        keep_awake()

    with open(classes_csv, newline="", encoding="utf-8") as csv_file:
        classes = list(csv.DictReader(csv_file))

    if args.ids:
        wanted_ids = set(
            item.strip()
            for item in args.ids.split(",")
            if item.strip()
        )
        classes = [
            item for item in classes
            if item["id"] in wanted_ids
        ]

    todo = [
        item
        for item in classes
        if args.redo
        or not (RESULTS / item["id"] / "done.json").exists()
    ]

    already_finished = len(classes) - len(todo)

    if args.limit:
        todo = todo[:args.limit]

    print(
        f"{len(todo)} class(es) to run now; "
        f"{already_finished} already finished"
    )

    env = dict(os.environ)

    for number, class_row in enumerate(todo, 1):
        cid = class_row["id"]
        cname = class_row["class_name"]

        print(
            f"\n=== [{number}/{len(todo)}] "
            f"{cid} ({cname}) ==="
        )

        # Save the original installed template before preprocessing.
        # Restore it after this class, including early returns/errors.
        original_template = read_text(TEMPLATE)

        try:
            row = process_class(
                cid,
                cname,
                args,
                mvn,
                env,
            )

        except Exception as exc:
            row = {
                "id": cid,
                "class_name": cname,
                "status": "runner_error",
                "note": repr(exc),
            }

        finally:
            write_lf(TEMPLATE, original_template)

        print(
            "   ->",
            row.get("status"),
            {
                key: row.get(key)
                for key in (
                    "score_before",
                    "score_after",
                    "gen_total_fails",
                    "gen_fixed",
                )
            },
        )

        if not args.dry_run:
            class_results = RESULTS / cid
            class_results.mkdir(parents=True, exist_ok=True)

            write_lf(
                class_results / "done.json",
                json.dumps(row, indent=2),
            )

            aggregate()


# ---------------------------------------------------------------------------
# Aggregate results and print summary
# ---------------------------------------------------------------------------

def aggregate():
    rows = []

    for result_file in sorted(RESULTS.glob("*/done.json")):
        rows.append(
            json.loads(read_text(result_file))
        )

    if not rows:
        return rows

    keys = []

    for row in rows:
        for key in row:
            if key not in keys:
                keys.append(key)

    with open(
        RESULTS / "results.csv",
        "w",
        newline="",
        encoding="utf-8",
    ) as csv_file:
        writer = csv.DictWriter(
            csv_file,
            fieldnames=keys,
        )
        writer.writeheader()
        writer.writerows(rows)

    return rows


def pct(value):
    return "  n/a" if value is None else f"{value:5.0%}"


def cmd_summary(args):
    rows = aggregate()

    if not rows:
        sys.exit("No finished classes yet.")

    by_status = {}

    for row in rows:
        status = row["status"]
        by_status[status] = by_status.get(status, 0) + 1

    lines = [
        f"Classes finished: {len(rows)}",
        "By status: "
        + ", ".join(
            f"{key}={value}"
            for key, value in sorted(by_status.items())
        ),
        "",
    ]

    successful = [
        row for row in rows
        if row["status"] == "ok"
    ]

    lines.append(
        f"{'id':8} {'class':26} {'before':>6} "
        f"{'after':>6} {'tests':>9} {'gen fails/fixed':>16}"
    )

    for row in successful:
        tests_text = (
            str(row.get("tests_before"))
            + "->"
            + str(row.get("tests_after"))
        )

        generation_text = (
            str(row.get("gen_total_fails"))
            + "/"
            + str(row.get("gen_fixed"))
        )

        lines.append(
            f"{row['id']:8} "
            f"{row['class_name'][:26]:26} "
            f"{pct(row.get('score_before'))} "
            f"{pct(row.get('score_after'))} "
            f"{tests_text:>9} "
            f"{generation_text:>16}"
        )

    if successful:
        before_scores = [
            row["score_before"]
            for row in successful
            if row.get("score_before") is not None
        ]
        after_scores = [
            row["score_after"]
            for row in successful
            if row.get("score_after") is not None
        ]

        improved = sum(
            1
            for row in successful
            if (row.get("score_after") or 0)
            > (row.get("score_before") or 0)
        )

        unchanged = sum(
            1
            for row in successful
            if (row.get("score_after") or 0)
            == (row.get("score_before") or 0)
        )

        worse = len(successful) - improved - unchanged

        total_fails = sum(
            row.get("gen_total_fails") or 0
            for row in successful
        )
        total_fixed = sum(
            row.get("gen_fixed") or 0
            for row in successful
        )

        if before_scores and after_scores:
            lines.append(
                ""
                f"Mean mutation score: before "
                f"{sum(before_scores) / len(before_scores):.1%}  "
                f"after {sum(after_scores) / len(after_scores):.1%} "
                f"(over {min(len(before_scores), len(after_scores))} "
                "classes with score data)"
            )

        lines.extend(
            [
                f"Improved: {improved}   "
                f"unchanged: {unchanged}   worse: {worse}",
                "Tests added by MUTGEN: "
                + str(
                    sum(
                        (row.get("tests_after") or 0)
                        - (row.get("tests_before") or 0)
                        for row in successful
                    )
                ),
                f"LLM tests that failed: {total_fails}   "
                f"repaired by MUTGEN: {total_fixed}"
                + (
                    f" ({total_fixed / total_fails:.0%})"
                    if total_fails
                    else ""
                ),
            ]
        )

    summary_text = "\n".join(lines)

    print(summary_text)

    RESULTS.mkdir(parents=True, exist_ok=True)
    write_lf(
        RESULTS / "summary.txt",
        summary_text,
    )

    print(
        f"\nWrote {RESULTS / 'results.csv'} "
        "and summary.txt"
    )


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )

    subparsers = parser.add_subparsers(
        dest="cmd",
        required=True,
    )

    select_parser = subparsers.add_parser("select")
    select_parser.add_argument("--n", type=int, default=50)
    select_parser.add_argument("--seed", type=int, default=42)
    select_parser.add_argument("--exclude", default="")

    run_parser = subparsers.add_parser("run")
    run_parser.add_argument("--limit", type=int, default=0)
    run_parser.add_argument("--ids", default="")
    run_parser.add_argument(
        "--model",
        default="ollama/llama3.2:3b",
    )
    run_parser.add_argument(
        "--api-base",
        default="http://localhost:11434",
    )

    # Kept for command-line compatibility. This runner does not inject
    # surviving-mutant descriptions, regardless of this flag.
    run_parser.add_argument(
        "--no-inject",
        action="store_true",
        help="Compatibility flag; survivor injection is not performed.",
    )

    run_parser.add_argument(
        "--no-extra-imports",
        action="store_true",
    )
    run_parser.add_argument(
        "--gen-timeout",
        type=int,
        default=1500,
    )
    run_parser.add_argument(
        "--iterations",
        type=int,
        default=4,
    )
    run_parser.add_argument(
        "--redo",
        action="store_true",
    )
    run_parser.add_argument(
        "--keep-verify",
        action="store_true",
        help="Do not comment out failing verifyException metadata lines.",
    )
    run_parser.add_argument(
        "--dry-run",
        action="store_true",
        help=(
            "Print commands without executing them. Workspace files may "
            "still be prepared, but Ollama preprocessing is skipped."
        ),
    )

    subparsers.add_parser("summary")

    args = parser.parse_args()

    if args.cmd == "run" and args.iterations < 1:
        parser.error("--iterations must be at least 1")

    if args.cmd == "run" and args.gen_timeout < 1:
        parser.error("--gen-timeout must be at least 1")

    {
        "select": cmd_select,
        "run": cmd_run,
        "summary": cmd_summary,
    }[args.cmd](args)


if __name__ == "__main__":
    main()


