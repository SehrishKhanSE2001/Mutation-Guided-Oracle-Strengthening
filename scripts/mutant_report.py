r"""
mutant_report.py -- per-mutant report: which mutants survived MUTGEN's first LLM call (iter0)
and what happened to each of them after the next call, for every mode.

    python scripts\mutant_report.py                 # all classes found in results_cluster
    python scripts\mutant_report.py --ids id_148
Writes results_cluster\mutant_report_<id>.csv (open in Excel) and prints a readable table.
"""
import argparse, csv, re, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from mutahunter.core import oracle_clustering as oc  # noqa: E402


def last_pit(mode_dir):
    """(k, mutations.xml) of the highest pit_iter<k> that exists, or None."""
    best = None
    for d in mode_dir.glob("pit_iter*"):
        m = re.fullmatch(r"pit_iter(\d+)", d.name)
        if m and (d / "mutations.xml").exists() and (best is None or int(m.group(1)) > best[0]):
            best = (int(m.group(1)), d / "mutations.xml")
    return best


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--results", default=str(ROOT / "results_cluster"))
    ap.add_argument("--ids", default="")
    a = ap.parse_args()
    res = Path(a.results)
    ids = sorted({p.parent.name for p in res.glob("*/*/summary.json")})
    if a.ids:
        ids = [i for i in ids if i in set(a.ids.split(","))]
    if not ids:
        sys.exit(f"No finished runs under {res}")
    names = {"baseline": "plain MUTGEN", "cluster-lite": "clustering(lite)", "random-lite": "random(lite)",
             "cluster": "clustering(v-prompt)", "random-rep": "random-rep"}
    for cid in ids:
        modes = [m for m in ("baseline", "cluster-lite", "random-lite", "cluster", "random-rep") if (res / m / cid / "pit_iter0" / "mutations.xml").exists()]
        if not modes:
            continue
        s0 = oc.split_mutants(oc.parse_pit_xml(res / modes[0] / cid / "pit_iter0" / "mutations.xml"))[0]
        after = {}
        for m in modes:
            lp = last_pit(res / m / cid)
            after[m] = {x.key: x for x in oc.parse_pit_xml(lp[1])} if lp else {}
        print(f"\n=== {cid}: {len(s0)} mutants survived MUTGEN's first LLM call ===")
        rows = []
        for x in sorted(s0, key=lambda x: (x.line, x.mutator)):
            row = {"line": x.line, "mutator": x.mutator, "method": x.method, "what": x.description}
            for m in modes:
                y = after[m].get(x.key)
                row[names[m]] = "no PIT result" if y is None else ("KILLED" if y.detected else y.status)
            rows.append(row)
        cols = ["line", "mutator", "method"] + [names[m] for m in modes] + ["what"]
        print("  ".join(f"{c:<30}" if c in ("mutator", "method") + tuple(names.values()) else f"{c:<5}" for c in cols[:-1]) + "  what")
        for r in rows:
            print("  ".join(f"{str(r[c]):<30}" if c in ("mutator", "method") + tuple(names.values()) else f"{str(r[c]):<5}" for c in cols[:-1]) + "  " + r["what"])
        for m in modes:
            k = sum(1 for r in rows if r[names[m]] == "KILLED")
            print(f"  -> {names[m]}: killed {k} of {len(rows)}, still surviving {len(rows) - k}")
        out = res / f"mutant_report_{cid}.csv"
        with open(out, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, fieldnames=cols)
            w.writeheader()
            w.writerows(rows)
        print(f"  saved: {out}")


if __name__ == "__main__":
    main()