"""
cluster_run.py -- weak-oracle repair by hierarchical mutant clustering, on top of the MUTGEN baseline.

Start state (STEP 00 + 01): the test file MUTGEN produced after its first LLM call, i.e.
<baseline-dir>/<id>/ESTest.after.java  (default baseline-dir = results_after_yaml_fix).
Every mode starts from that same file, so all modes are compared on the same set of survivors S0.

Sub-commands
------------
  analyze   Offline, no Java/LLM needed. STEP 02-05 on an existing PIT report: weak-oracle split,
            tau sweep, clusters, medoids, and (optionally) the prompt text the LLM would receive.
              python scripts/cluster_run.py analyze --dir results_after_yaml_fix --stage pit_after --show-prompt

  run       Full loop (JDK 11 terminal, Maven without spaces in its path, Ollama/LLM reachable):
              PIT(full matrix) -> split -> cluster -> medoids -> prompt -> gen -> mvn test (validate on
              original code) -> PIT -> repeat until no weak survivors / no progress / --max-iter.
            --modes cluster,baseline,random-rep
              cluster-lite medoid per cluster listed in MUTGEN's OWN prompt (isolates the clustering; recommended)
              random-lite  ablation: random member per cluster, MUTGEN's own prompt
              cluster      medoid per cluster + reaching tests in the new oracle prompt (v1/v2/v3)
              baseline     MUTGEN as run so far: all survivors pasted into the prompt
              random-rep   ablation: random member per cluster instead of the medoid
              python scripts/cluster_run.py run --modes cluster,baseline --max-iter 3

  compare   Aggregate results_cluster/<mode>/<id>/summary.json into comparison tables + Wilcoxon test.
"""
import argparse
import csv
import json
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import batch_run as br  # noqa: E402  (reuses PIT/gen/workspace helpers and conventions)

# sys.path.insert(0, str(br.ROOT))
# from mutahunter.core import oracle_clustering as oc  # noqa: E402

import mutahunter.core as mutahunter_core

local_core = br.ROOT / "mutahunter" / "core"
if str(local_core) not in mutahunter_core.__path__:
    mutahunter_core.__path__.insert(0, str(local_core))

from mutahunter.core import oracle_clustering as oc  # noqa: E402

# ORACLE_TEMPLATES = {"v1": br.TEMPLATE.with_name("test_generator_user.oracle.txt"),
#                     "v2": br.TEMPLATE.with_name("test_generator_user.oracle_v2.txt"),
#                     "v3": br.TEMPLATE.with_name("test_generator_user.oracle_v3.txt"),
#                     "v5": br.TEMPLATE.with_name("test_generator_user.oracle_v5.txt")}
# ORACLE_TEMPLATE = ORACLE_TEMPLATES["v1"]  # replaced by --prompt in cmd_run

# Use the local MUTGEN template because the generation subprocess
# loads MUTGEN from C:\MUTGEN_SAFE through PYTHONPATH.
br.TEMPLATE = (
    br.ROOT
    / "mutahunter"
    / "core"
    / "templates"
    / "test_generation"
    / "test_generator_user.txt"
)

ORACLE_TEMPLATES = {
    "v1": br.TEMPLATE.with_name("test_generator_user.oracle.txt"),
    "v2": br.TEMPLATE.with_name("test_generator_user.oracle_v2.txt"),
    "v3": br.TEMPLATE.with_name("test_generator_user.oracle_v3.txt"),
    "v5": br.TEMPLATE.with_name("test_generator_user.oracle_v5.txt"),
    "v6": br.TEMPLATE.with_name("test_generator_user_try.txt"),
}

ORACLE_TEMPLATE = ORACLE_TEMPLATES["v1"]

OUT_ROOT = br.ROOT / "results_cluster"
DEFAULT_BASELINE = br.ROOT / "results_after_yaml_fix"
MARK = "<<MUTATION_REPORT>>"

# Use the local template because the generation subprocess loads
# mutahunter from C:\MUTGEN_SAFE through PYTHONPATH.
# br.TEMPLATE = (
#     br.ROOT
#     / "mutahunter"
#     / "core"
#     / "templates"
#     / "test_generation"
#     / "test_generator_user.txt"
# )

# ORACLE_TEMPLATES = {
#     "v1": br.TEMPLATE.with_name("test_generator_user.oracle.txt"),
#     "v2": br.TEMPLATE.with_name("test_generator_user.oracle_v2.txt"),
#     "v3": br.TEMPLATE.with_name("test_generator_user.oracle_v3.txt"),
#     "v5": br.TEMPLATE.with_name("test_generator_user.oracle_v5.txt"),
# }
# # ORACLE_TEMPLATE = ORACLE_TEMPLATES["v1"]  # replaced by --prompt in cmd_run
# ORACLE_TEMPLATE = br.TEMPLATE

OUT_ROOT = br.ROOT / "results_cluster"
DEFAULT_BASELINE = br.ROOT / "results_after_yaml_fix"
MARK = "<<MUTATION_REPORT>>"


# ----------------------------------------------------------------------------- shared helpers
def parse_weights(s):
    w = tuple(float(x) for x in s.split(","))
    if len(w) != 3:
        sys.exit("--weights needs three numbers: exec,mutator,location  e.g. 0.5,0.25,0.25")
    return w


def score_of(ms):
    valid = [m for m in ms if m.status != "NON_VIABLE"]
    killed = sum(1 for m in valid if m.detected)
    return len(valid), killed, (killed / len(valid) if valid else None)


def class_list(a):
    base = Path(a.baseline_dir)
    with open(base / "classes.csv") as f:
        rows = list(csv.DictReader(f))
    if a.ids:
        want = set(a.ids.split(","))
        rows = [r for r in rows if r["id"] in want]
    return rows


def cluster_args(a):
    return dict(tau=a.tau, linkage=a.linkage, weights=parse_weights(a.weights))


# ----------------------------------------------------------------------------- analyze (offline)
def cmd_analyze(a):
    base = Path(a.dir)
    with open(base / "classes.csv") as f:
        rows = list(csv.DictReader(f))
    if a.ids:
        rows = [r for r in rows if r["id"] in set(a.ids.split(","))]
    tot_w = tot_c = 0
    for r in rows:
        cid = r["id"]
        xml = base / cid / a.stage / "mutations.xml"
        if not xml.exists():
            continue
        ms = oc.parse_pit_xml(xml)
        weak, unc, det, ign = oc.split_mutants(ms)
        print(f"\n=== {cid} ({r['class_name']}) stage={a.stage}: weak-oracle={len(weak)} uncovered={len(unc)} "
              f"detected={len(det)} ignored={len(ign)}")
        if not weak:
            continue
        clusters, D, info = oc.cluster_mutants(weak, strategy=a.strategy, **cluster_args(a))
        print("   features:", info["weights"], "| exec matrix available:", info["exec_available"],
              "| informative:", info["exec_informative"])
        print("   tau sweep (#clusters):", oc.sweep_tau(weak, linkage=a.linkage, weights=parse_weights(a.weights)))
        print(f"   tau={a.tau} linkage={a.linkage}: {len(weak)} survivors -> {len(clusters)} clusters "
              f"(prompt targets x{info['compression']})")
        for c in clusters:
            rep = weak[c.medoid]
            print(f"   C{c.id} size={len(c.members)} rep=L{rep.line} {rep.mutator} | members "
                  f"{[(weak[i].line, weak[i].mutator.replace('Mutator', '')) for i in c.members]}")
        tot_w += len(weak)
        tot_c += len(clusters)
        if a.show_prompt:
            src = br.read_text(br.BACKUP_SRC / f"{cid}.java").splitlines()
            tfile = base / cid / ("ESTest.after.java" if a.stage == "pit_after" else "ESTest.baseline.java")
            tm = oc.extract_test_methods(br.read_text(tfile)) if tfile.exists() else {}
            print("\n--- prompt section ---\n" + oc.render_oracle_report(clusters, weak, src, tm, hints=(a.prompt in ("v2", "v3", "v5")), lean=(a.prompt == "v3")))
            
    if tot_w:
        print(f"\nTOTAL: {tot_w} weak-oracle survivors -> {tot_c} clusters ({tot_c / tot_w:.0%} of the original list)")


# ----------------------------------------------------------------------------- run (full pipeline)
def pit_cmd(mvn, cname, matrix):
    cmd = [mvn, "test-compile", "org.pitest:pitest-maven:mutationCoverage",
           f"-DtargetClasses=original.{cname}", f"-DtargetTests=original.{cname}_ESTest",
           "-DtimestampedReports=false", "-DoutputFormats=HTML,XML"]
    if matrix:
        cmd.append("-DfullMutationMatrix=true")  # adds <succeedingTests>/<killingTests> -> execution vectors
    return cmd


def preflight(a):
    mvn = shutil.which("mvn.cmd") or shutil.which("mvn")
    if not mvn:
        sys.exit("Maven not found on PATH.")
    if " " in mvn:
        sys.exit(f"Maven path contains a space ({mvn}); PIT's minion breaks on that. See batch_run.py.")
    v = subprocess.run(["java", "-version"], capture_output=True, text=True).stderr
    import re
    m = re.search(r'version "(\d+)', v)
    if not m or int(m.group(1)) < 11:
        sys.exit("Java 11+ required for this step.")
    if not ORACLE_TEMPLATE.exists():
        sys.exit(f"Missing {ORACLE_TEMPLATE}")
    br.keep_awake()
    return mvn


def equivalent_claims(log_text):
    """Lines the LLM declared equivalent (prompt v2). Best effort: parsed from the response printed in gen.log."""
    out = []
    for m in re.finditer(r"equivalent_mutants['\"]?\s*[:=]\s*\[(.*?)\]", log_text, flags=re.S):
        out += [int(x) for x in re.findall(r"line['\"]?\s*:\s*(\d+)", m.group(1))]
    return sorted(set(out))


def write_oracle_template(report):
    br.TEMPLATE.write_text(ORACLE_TEMPLATE.read_text(encoding="utf-8").replace(MARK, report), encoding="utf-8")


def run_class(row, mode, a, mvn, env, orig_template):
    cid, cname = row["id"], row["class_name"]
    out = OUT_ROOT / mode / cid
    out.mkdir(parents=True, exist_ok=True)
    start_dir = Path(a.baseline_dir) / cid

    if a.start == "evosuite":
        start = start_dir / "ESTest.baseline.java"
    else:
        direct_start = start_dir / "ESTest.after.java"
        iteration_files = list(start_dir.glob("iter*/ESTest.after.java"))

        if direct_start.exists():
            start = direct_start
        elif iteration_files:
            start = max(
                iteration_files,
                key=lambda p: int(re.search(r"iter(\d+)", p.parent.name).group(1))
            )
        else:
            start = direct_start
    rec = {"id": cid, "class_name": cname, "mode": mode, "model": a.model, "tau": a.tau, "linkage": a.linkage,
           "weights": a.weights, "max_iter": a.max_iter, "prompt": a.prompt, "start": a.start, "status": "started", "iterations": []}
    if not start.exists():
        rec["status"] = "no_start_state"
        return rec
    t0 = time.time()
    # est = br.prepare_workspace(cid, cname, True)
    est = br.prepare_workspace(
        cid,
        cname,
        True,
        a.model,
        a.api_base,
        preprocess=False,
    )
    br.write_lf(est, br.read_text(start))
    src_lines = br.read_text(br.BACKUP_SRC / f"{cid}.java").splitlines()
    tests_start = br.count_tests(est)

    def run_pit(tag):
        rc, _, to = br.run_cmd(pit_cmd(mvn, cname, not a.no_matrix), out / f"pit_{tag}.log", 1800, env=env)
        if rc != 0:
            return None
        shutil.rmtree(out / f"pit_{tag}", ignore_errors=True)
        shutil.copytree(br.PROJ / "target" / "pit-reports", out / f"pit_{tag}")
        return oc.parse_pit_xml(out / f"pit_{tag}" / "mutations.xml")
    
    def save_jacoco(tag, run_tests=False):
        if run_tests:
            rc, _, _ = br.run_cmd(
                [mvn, "test"],
                out / f"jacoco_{tag}_test.log",
                900,
                env=env,
            )
            if rc != 0:
                return False

        rc, _, _ = br.run_cmd(
            [mvn, "jacoco:report"],
            out / f"jacoco_{tag}_report.log",
            900,
            env=env,
        )

        if rc != 0:
            return False

        exec_file = br.PROJ / "target" / "jacoco.exec"
        report_dir = br.PROJ / "target" / "site" / "jacoco"

        destination = out / f"jacoco_{tag}"
        destination.mkdir(parents=True, exist_ok=True)

        if exec_file.exists():
            shutil.copy2(exec_file, destination / "jacoco.exec")
        else:
            return False

        if report_dir.exists():
            shutil.copytree(
                report_dir,
                destination / "report",
                dirs_exist_ok=True,
            )
        else:
            return False

        return True

    ms = run_pit("iter0")
    if ms is None:
        rec["status"] = "pit_start_fail"
        return rec
    if not save_jacoco("iter0", run_tests=True):
        rec["status"] = "jacoco_start_fail"
        return rec
    weak0, unc0, _, _ = oc.split_mutants(ms)
    S0 = {m.key for m in weak0}
    rec.update(tests_start=tests_start, s0=len(S0), uncovered_start=len(unc0))
    n_start, k_start, sc_start = score_of(ms)
    rec.update(mutants=n_start, killed_start=k_start, score_start=sc_start)
    cur, stop = ms, "max_iter"
    skip = set()  # survivors the LLM declared equivalent (prompt v2): dropped so cluster-mates get a turn

    for k in range(1, a.max_iter + 1):
        weak, unc, _, _ = oc.split_mutants(cur)
        weak = [m for m in weak if m.key not in skip]
        if not weak:
            stop = "remaining_claimed_equivalent" if skip else "no_weak_survivors"
            break
        itd = out / f"iter{k}"
        itd.mkdir(exist_ok=True)
        snapshot = br.read_text(est)
        it = {"iter": k, "weak_in": len(weak)}

        # ---- STEP 03-06: build the prompt for this mode
        clusters, info = None, None
        if mode in ("baseline", "cluster-lite", "random-lite"):
            # MUTGEN's own prompt format. baseline lists every survivor; the *-lite modes list only the cluster
            # representatives, so the ONLY thing that differs from baseline is which mutants are listed.
            if mode == "baseline":
                chosen = [m for m in cur if m.status in ("SURVIVED", "NO_COVERAGE")]
            else:
                clusters, D, info = oc.cluster_mutants(
                    weak, strategy="random" if mode == "random-lite" else "medoid", seed=a.seed + k, **cluster_args(a))
                chosen = [weak[c.medoid] for c in clusters]
                (itd / "clusters.json").write_text(json.dumps(oc.to_jsonable(clusters, weak, info), indent=2), encoding="utf-8")
                it.update(clusters=len(clusters), exec_informative=info["exec_informative"])
            live = [{"line": m.line, "desc": m.description, "mutator": m.mutator, "status": m.status} for m in chosen]
            br.TEMPLATE.write_bytes(orig_template)
            br.set_template(live, src_lines)
            it.update(prompt_chars=len(br.injection_text(live, src_lines)), targets=len(live))
        else:
            clusters, D, info = oc.cluster_mutants(
                weak, strategy="random" if mode == "random-rep" else "medoid", seed=a.seed + k, **cluster_args(a))
            report = oc.render_oracle_report(clusters, weak, src_lines, oc.extract_test_methods(snapshot),
                                             hints=(a.prompt in ("v2", "v3", "v5")), lean=(a.prompt == "v3"))
            write_oracle_template(report)
            (itd / "prompt_report.txt").write_text(report, encoding="utf-8")
            (itd / "clusters.json").write_text(json.dumps(oc.to_jsonable(clusters, weak, info), indent=2), encoding="utf-8")
            it.update(prompt_chars=len(report), targets=len(clusters), clusters=len(clusters), exec_informative=info["exec_informative"])

        # ---- STEP 06: one LLM call
        gen = [sys.executable, "-m", "mutahunter.main", "gen", "--test-command", "mvn.cmd test",
               "--source-file-path", f"src/main/java/original/{cid}.java",
               "--test-file-path", f"src/test/java/original/{cname}_ESTest.java",
               "--coverage-type", "jacoco", "--model", a.model, "--max-attempts", "1"]
        if mode != "baseline":
            gen += [
                "--yaml-fixer-template",
                "utils/yaml_fixer_user_cluster.txt",
            ]
        if a.api_base and a.api_base.lower() != "none":  # --api-base none for hosted models
            gen += ["--api-base", a.api_base]
        # genv = dict(env, PYTHONPATH=str(br.ROOT), PYTHONIOENCODING="utf-8")

        genv = dict(env, PYTHONPATH=str(br.ROOT), PYTHONIOENCODING="utf-8")

        system_template = (
            br.ROOT / "mutahunter" / "core" / "templates"
            / "test_generation" / "test_generator_system.txt"
        )

        oracle_system_template = system_template.with_name(
            "test_generator_system.oracle_v5.txt"
        )

        if a.prompt == "v5" and mode == "cluster":
            original_system = system_template.read_bytes()
            try:
                system_template.write_bytes(oracle_system_template.read_bytes())
                _, gsec, to = br.run_cmd(
                    gen, itd / "gen.log", a.gen_timeout, env=genv
                )
            finally:
                system_template.write_bytes(original_system)
        else:
            _, gsec, to = br.run_cmd(
                gen, itd / "gen.log", a.gen_timeout, env=genv
            )

        # _, gsec, to = br.run_cmd(gen, itd / "gen.log", a.gen_timeout, env=genv)
        # Display the actual Ollama request from gen.log in PowerShell
        gen_log_text = br.read_text(itd / "gen.log")
        start_marker = "========== ACTUAL REQUEST SENT TO OLLAMA =========="
        end_marker = "========== END OLLAMA REQUEST =========="

        if start_marker in gen_log_text and end_marker in gen_log_text:
            actual_request = gen_log_text.split(start_marker, 1)[1].split(end_marker, 1)[0].strip()
            print("\n" + start_marker)
            print(actual_request)
            print(end_marker + "\n")
        else:
            print("\nWARNING: Actual Ollama request was not found in gen.log.\n")
        g = br.parse_gen_log(itd / "gen.log")
        if a.prompt in ("v2", "v3", "v5") and mode in ("cluster", "random-rep"):
            it["llm_equivalent_lines"] = equivalent_claims(br.read_text(itd / "gen.log"))
            if clusters:
                claimed = set(it["llm_equivalent_lines"])
                new_skips = {weak[c.medoid].key for c in clusters if weak[c.medoid].line in claimed}
                it["representatives_claimed_equivalent"] = len(new_skips)
                skip |= new_skips
        it.update(gen_seconds=round(gsec), gen_timeout=to, gen_fails=g["gen_total_fails"], gen_fixed=g["gen_fixed"],
                  tests_added=br.count_tests(est) - snapshot.count("@Test"))

        # ---- STEP 07: validate on the original code, then re-run PIT
        rc, _, _ = br.run_cmd([mvn, "test"], itd / "validate_test.log", 900, env=env)
        if rc != 0:
            br.write_lf(est, snapshot)  # reject a suite that fails on the ORIGINAL code
            it.update(reverted=True, killed=0)
            rec["iterations"].append(it)
            stop = "validation_failed"
            break
        if not save_jacoco(f"iter{k}", run_tests=False):
            it["jacoco_report_failed"] = True
        shutil.copy(est, itd / "ESTest.java")
        new = run_pit(f"iter{k}")
        if new is None:
            br.write_lf(est, snapshot)
            it.update(reverted=True, killed=0)
            rec["iterations"].append(it)
            stop = "pit_fail"
            break
        weak_new = oc.split_mutants(new)[0]
        still = {m.key for m in weak_new}
        killed = {m.key for m in weak} - still
        it.update(reverted=False, killed=len(killed), weak_out=len(weak_new))
        if clusters:  # does killing the representative also kill its cluster-mates?
            rk = sum(1 for c in clusters if weak[c.medoid].key in killed)
            others = [weak[i].key for c in clusters for i in c.members if i != c.medoid]
            mk_given = [weak[i].key for c in clusters if weak[c.medoid].key in killed for i in c.members if i != c.medoid]
            it.update(reps_killed=rk, members_total=len(others), members_killed=sum(1 for x in others if x in killed),
                      members_of_killed_reps=len(mk_given), members_killed_given_rep=sum(1 for x in mk_given if x in killed))
        rec["iterations"].append(it)
        cur = new
        if not killed and not it.get("representatives_claimed_equivalent"):
            stop = "no_progress"
            break

    weak_f = oc.split_mutants(cur)[0]
    S_f = {m.key for m in weak_f}
    n_f, k_f, sc_f = score_of(cur)
    its = rec["iterations"]
    rec.update(
        status="ok", stop_reason=stop, iterations_used=len(its), llm_calls=len(its),
        killed_from_s0=len(S0 - S_f), kill_rate_s0=(len(S0 - S_f) / len(S0)) if S0 else None,
        survivors_final=len(S_f), killed_final=k_f, score_final=sc_f,
        tests_final=br.count_tests(est), tests_added_total=br.count_tests(est) - tests_start,
        prompt_chars_total=sum(i.get("prompt_chars", 0) for i in its),
        gen_seconds_total=sum(i.get("gen_seconds", 0) for i in its),
        gen_fails_total=sum(i.get("gen_fails") or 0 for i in its),
        reverted_iterations=sum(1 for i in its if i.get("reverted")),
        claimed_equivalent=len(skip), claimed_equivalent_keys=sorted(skip),
        total_seconds=round(time.time() - t0))
    shutil.copy(est, out / "ESTest.final.java")
    return rec


def cmd_run(a):
    global ORACLE_TEMPLATE, OUT_ROOT
    OUT_ROOT = br.ROOT / a.out
    ORACLE_TEMPLATE = ORACLE_TEMPLATES[a.prompt]
    mvn = preflight(a)
    rows = class_list(a)
    modes = [m for m in a.modes.split(",") if m]
    for m in modes:
        if m not in ("cluster", "baseline", "random-rep", "cluster-lite", "random-lite"):
            sys.exit(f"unknown mode {m}")
    orig_template = br.TEMPLATE.read_bytes()
    env = dict(__import__("os").environ)
    n = 0
    try:
        for row in rows:
            for mode in modes:
                done = OUT_ROOT / mode / row["id"] / "summary.json"
                if done.exists() and not a.redo:
                    continue
                if a.limit and n >= a.limit:
                    return
                n += 1
                print(f"\n=== {row['id']} ({row['class_name']}) mode={mode} ===")
                try:
                    rec = run_class(row, mode, a, mvn, env, orig_template)
                except Exception as e:  # keep the batch going
                    rec = {"id": row["id"], "mode": mode, "status": "runner_error", "note": repr(e)}
                print("   ->", rec.get("status"), {k: rec.get(k) for k in ("s0", "killed_from_s0", "iterations_used", "stop_reason")})
                (OUT_ROOT / mode / row["id"]).mkdir(parents=True, exist_ok=True)
                done.write_text(json.dumps(rec, indent=2), encoding="utf-8")
    finally:
        br.TEMPLATE.write_bytes(orig_template)  # leave the prompt template exactly as found


# ----------------------------------------------------------------------------- compare
def cmd_compare(a):
    global OUT_ROOT
    OUT_ROOT = br.ROOT / a.out
    recs = []
    for p in sorted(OUT_ROOT.glob("*/*/summary.json")):
        r = json.loads(p.read_text(encoding="utf-8"))
        if r.get("status") == "ok":
            recs.append(r)
    if not recs:
        sys.exit("No finished runs under results_cluster/")
    cols = ["id", "class_name", "mode", "s0", "killed_from_s0", "kill_rate_s0", "iterations_used", "stop_reason",
            "tests_added_total", "prompt_chars_total", "gen_seconds_total", "gen_fails_total", "reverted_iterations",
            "score_start", "score_final", "survivors_final", "total_seconds"]
    OUT_ROOT.mkdir(exist_ok=True)
    with open(OUT_ROOT / "comparison_per_class.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        w.writerows(recs)

    def mean(xs):
        xs = [x for x in xs if x is not None]
        return sum(xs) / len(xs) if xs else float("nan")

    lines = [f"{'mode':11} {'classes':>7} {'S0':>4} {'killed':>6} {'pooled':>7} {'mean/class':>10} {'iters':>5} "
             f"{'prompt_chars':>12} {'tests+':>6} {'score_end':>9} {'P(mate|rep)':>11}"]
    for mode in sorted({r["mode"] for r in recs}):
        rs = [r for r in recs if r["mode"] == mode]
        s0 = sum(r["s0"] for r in rs)
        kl = sum(r["killed_from_s0"] for r in rs)
        mg = sum(i.get("members_of_killed_reps", 0) for r in rs for i in r["iterations"])
        mk = sum(i.get("members_killed_given_rep", 0) for r in rs for i in r["iterations"])
        lines.append(f"{mode:11} {len(rs):7d} {s0:4d} {kl:6d} {kl / s0 if s0 else float('nan'):7.1%} "
                     f"{mean([r['kill_rate_s0'] for r in rs]):10.1%} {mean([r['iterations_used'] for r in rs]):5.1f} "
                     f"{mean([r['prompt_chars_total'] for r in rs]):12.0f} {mean([r['tests_added_total'] for r in rs]):6.1f} "
                     f"{mean([r['score_final'] for r in rs]):9.1%} " + (f"{mk / mg:11.1%}" if mg else f"{'n/a':>11}"))
    # paired Wilcoxon: cluster vs baseline on per-class kill-rate of S0
    by = {}
    for r in recs:
        by.setdefault(r["id"], {})[r["mode"]] = r
    for other in sorted({r["mode"] for r in recs} - {"baseline"}):
        pairs = [(v[other]["kill_rate_s0"], v["baseline"]["kill_rate_s0"]) for v in by.values()
                 if other in v and "baseline" in v and v[other]["s0"] > 0]
        if len(pairs) >= 2:
            lines.append(f"\npaired classes ({other} vs baseline): {len(pairs)}; {other} better {sum(c > b for c, b in pairs)}, "
                         f"equal {sum(c == b for c, b in pairs)}, worse {sum(c < b for c, b in pairs)}")
            try:
                from scipy.stats import wilcoxon
                if any(c != b for c, b in pairs):
                    st = wilcoxon([c for c, _ in pairs], [b for _, b in pairs])
                    lines.append(f"Wilcoxon signed-rank on kill-rate of S0: statistic={st.statistic:.2f} p={st.pvalue:.4f}")
            except Exception as e:  # scipy missing or too few non-zero differences
                lines.append(f"(Wilcoxon not computed: {e})")
    text = "\n".join(lines)
    print(text)
    (OUT_ROOT / "comparison_summary.txt").write_text(text, encoding="utf-8")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p):
        p.add_argument("--tau", type=float, default=0.5, help="Jaccard distance cut (0..1); larger = fewer, bigger clusters")
        p.add_argument("--linkage", default="average", choices=["average", "complete", "single", "ward"],
                       help="ward = Euclidean on binary features (cannot use Jaccard)")
        p.add_argument("--weights", default="0.5,0.25,0.25", help="exec,mutator,location block weights")
        p.add_argument("--ids", default="")

    an = sub.add_parser("analyze")
    common(an)
    an.add_argument("--dir", default=str(DEFAULT_BASELINE))
    an.add_argument("--stage", default="pit_after", choices=["pit_before", "pit_after"])
    an.add_argument("--strategy", default="medoid", choices=["medoid", "random"])
    an.add_argument("--show-prompt", action="store_true")
    an.add_argument("--prompt", default="v1", choices=["v1", "v2", "v3", "v5", "v6"], help="v2 adds per-mutator kill hints to the preview")

    ru = sub.add_parser("run")
    common(ru)
    ru.add_argument("--modes", default="cluster,baseline")
    ru.add_argument("--baseline-dir", default=str(DEFAULT_BASELINE))
    ru.add_argument("--max-iter", type=int, default=3)
    ru.add_argument("--model", default="ollama/llama3.2:3b")
    ru.add_argument("--api-base", default="http://localhost:11434")
    ru.add_argument("--gen-timeout", type=int, default=1500)
    ru.add_argument("--seed", type=int, default=42)
    ru.add_argument("--limit", type=int, default=0)
    ru.add_argument("--redo", action="store_true")
    ru.add_argument("--prompt", default="v1", choices=["v1", "v2", "v3", "v5", "v6"],
                    help="v3 = like v2 but asks for NEW small inputs instead of reusing the existing tests' inputs (recommended); v1 = first oracle prompt; v2 = adds per-mutator kill hints, 'differs_when' reasoning and "
                         "an equivalent_mutants escape hatch (cluster/random-rep modes only)")
    ru.add_argument("--start", default="after", choices=["after", "evosuite"],
                    help="after = test file after MUTGEN's first LLM call (default); evosuite = EvoSuite-only tests "
                         "(more survivors per class). Use --out to keep the two experiments apart")
    ru.add_argument("--out", default="results_cluster", help="results folder name under the project root")
    ru.add_argument("--no-matrix", action="store_true", help="do not pass -DfullMutationMatrix=true to PIT")

    cp = sub.add_parser("compare")
    cp.add_argument("--out", default="results_cluster")
    a = ap.parse_args()
    {"analyze": cmd_analyze, "run": cmd_run, "compare": cmd_compare}[a.cmd](a)


if __name__ == "__main__":
    main()

