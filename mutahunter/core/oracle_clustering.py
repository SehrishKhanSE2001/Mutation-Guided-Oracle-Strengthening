"""
oracle_clustering.py -- weak-oracle identification + hierarchical mutant clustering for MUTGEN.

Pipeline implemented here (STEP numbers follow the research plan):

  STEP 02  split_mutants()            PIT status decides: SURVIVED = weak-oracle candidate
                                      (a test executed the mutant but no assertion failed),
                                      NO_COVERAGE = uncovered (kept apart, NOT sent to oracle repair).
  STEP 03  execution_vectors() /      binary vectors per weak-oracle mutant:
           combined_distance()          exec block     : which tests reach the mutant   (needs PIT fullMutationMatrix)
                                        mutator block  : which mutation operator
                                        location block : method / basic block / line
  STEP 04  cluster_mutants()          scikit-learn AgglomerativeClustering, cut at Jaccard distance tau
  STEP 05  pick_medoids()             one representative per cluster (min sum of distances to its cluster)
  STEP 06  render_oracle_report()     prompt text: representative + the existing tests that reach it

Linkage note: Ward linkage is only defined for Euclidean distance, so it cannot consume a Jaccard
matrix. Default is therefore  linkage="average" + metric="precomputed" (Jaccard).  linkage="ward"
is supported as an ablation and then runs on the weighted binary feature matrix (Euclidean).
"""
from __future__ import annotations

import random
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

DETECTED_STATUSES = {"KILLED", "TIMED_OUT", "MEMORY_ERROR", "RUN_ERROR"}  # PIT counts these as detected


# ----------------------------------------------------------------------------- data model
@dataclass
class Mutant:
    key: str  # stable identity across PIT runs while the source is unchanged
    status: str
    detected: bool
    mutated_class: str
    method: str
    method_desc: str
    line: int
    mutator: str
    index: str
    block: str
    description: str
    tests_run: int  # -1 = attribute missing
    killing: list = field(default_factory=list)
    succeeding: list | None = None  # None => PIT was not run with fullMutationMatrix


@dataclass
class Cluster:
    id: int
    members: list  # indices into the `weak` list
    medoid: int  # index into the `weak` list
    mean_intra: float = 0.0


def norm_test_name(raw: str) -> str:
    """PIT test ids look like 'pkg.X_ESTest.test00(pkg.X_ESTest)' or '[test:test00()]' -> 'test00'."""
    m = re.search(r"(\w+)\(", raw)
    return m.group(1) if m else raw.strip()


# ----------------------------------------------------------------------------- STEP 02
def parse_pit_xml(path) -> list:
    """Parse PIT's mutations.xml. Reads <succeedingTests>/<killingTests> if fullMutationMatrix was on."""
    out = []
    for m in ET.parse(path).getroot().iter("mutation"):
        def txt(tag):
            return (m.findtext(tag) or "").strip()

        succ_el = m.find("succeedingTests")
        succ = None
        if succ_el is not None:
            succ = [norm_test_name(t) for t in (succ_el.text or "").split("|") if t.strip()]
        kill = []
        for tag in ("killingTests", "killingTest"):
            el = m.find(tag)
            if el is not None and (el.text or "").strip():
                kill += [norm_test_name(t) for t in el.text.split("|") if t.strip()]
        idx = ",".join(i.text or "" for i in m.iterfind("indexes/index"))
        blk = ",".join(b.text or "" for b in m.iterfind("blocks/block"))
        mutator = txt("mutator").split(".")[-1]
        cls, meth, mdesc = txt("mutatedClass"), txt("mutatedMethod"), txt("methodDescription")
        nrun = m.get("numberOfTestsRun")
        out.append(Mutant(
            key=f"{cls}|{meth}{mdesc}|{mutator}|{idx}",
            status=m.get("status", "?"), detected=m.get("detected") == "true",
            mutated_class=cls, method=meth, method_desc=mdesc,
            line=int(txt("lineNumber") or 0), mutator=mutator, index=idx, block=blk,
            description=txt("description"), tests_run=int(nrun) if nrun else -1,
            killing=kill, succeeding=succ,
        ))
    return out


def split_mutants(mutants):
    """Return (weak_oracle, uncovered, detected, ignored).

    weak_oracle : SURVIVED and executed by >=1 test  -> assertions failed to notice the change
    uncovered   : NO_COVERAGE                        -> needs new inputs, not stronger oracles
    detected    : KILLED / TIMED_OUT / MEMORY_ERROR / RUN_ERROR
    ignored     : NON_VIABLE and anything else
    """
    weak, unc, det, ign = [], [], [], []
    for m in mutants:
        if m.status == "SURVIVED" and m.tests_run != 0:
            weak.append(m)
        elif m.status == "NO_COVERAGE" or (m.status == "SURVIVED" and m.tests_run == 0):
            unc.append(m)
        elif m.status in DETECTED_STATUSES:
            det.append(m)
        else:
            ign.append(m)
    return weak, unc, det, ign


# ----------------------------------------------------------------------------- STEP 03
def _binary_matrix(sets):
    universe = sorted(set().union(*sets)) if sets else []
    pos = {t: i for i, t in enumerate(universe)}
    A = np.zeros((len(sets), len(universe)), dtype=np.float64)
    for i, s in enumerate(sets):
        for t in s:
            A[i, pos[t]] = 1.0
    return A, universe


def _jaccard_distance(A: np.ndarray) -> np.ndarray:
    inter = A @ A.T
    size = A.sum(axis=1)
    union = size[:, None] + size[None, :] - inter
    with np.errstate(divide="ignore", invalid="ignore"):
        sim = np.where(union > 0, inter / union, 1.0)  # two empty sets are identical
    d = 1.0 - sim
    np.fill_diagonal(d, 0.0)
    return d


def _exec_sets(weak):
    return [frozenset(m.succeeding or []) | frozenset(m.killing) for m in weak]


def _mutator_sets(weak):
    return [frozenset({m.mutator}) for m in weak]


def _location_sets(weak):
    return [frozenset({m.method, f"{m.method}#b{m.block}", f"L{m.line}"}) for m in weak]


def execution_vectors(weak):
    """The binary execution vectors of STEP 03 (rows = weak mutants, columns = tests)."""
    A, tests = _binary_matrix(_exec_sets(weak))
    return A.astype(int), tests


def _block_plan(weak, weights):
    w_exec, w_mut, w_loc = weights
    has_matrix = bool(weak) and all(m.succeeding is not None for m in weak)
    informative = has_matrix and len(set(_exec_sets(weak))) > 1
    plan = []
    if informative:
        plan.append(("exec", _exec_sets(weak), w_exec))
    plan += [("mutator", _mutator_sets(weak), w_mut), ("location", _location_sets(weak), w_loc)]
    total = sum(w for _, _, w in plan) or 1.0
    plan = [(n, s, w / total) for n, s, w in plan]
    info = {"exec_available": has_matrix, "exec_informative": informative,
            "distinct_exec_vectors": len(set(_exec_sets(weak))) if has_matrix else None,
            "weights": {n: round(w, 3) for n, _, w in plan}}
    return plan, info


def combined_distance(weak, weights=(0.5, 0.25, 0.25)):
    """Weighted sum of per-block Jaccard distances (still a metric, range 0..1).

    If the execution block carries no signal (matrix missing, or every mutant is reached by exactly
    the same tests) it is dropped and the remaining weights are renormalised. This matters for your
    data: PIT reported numberOfTestsRun == total tests for every survivor, so exec vectors may be
    all-ones unless PIT resolves coverage per test method.
    """
    plan, info = _block_plan(weak, weights)
    D = np.zeros((len(weak), len(weak)))
    for _, sets, w in plan:
        A, _ = _binary_matrix(sets)
        D += w * _jaccard_distance(A)
    return D, info


def feature_matrix(weak, weights=(0.5, 0.25, 0.25)):
    """Weighted binary feature matrix for the Euclidean (Ward) ablation."""
    plan, _ = _block_plan(weak, weights)
    cols = []
    for _, sets, w in plan:
        A, _ = _binary_matrix(sets)
        cols.append(A * np.sqrt(w))
    return np.hstack(cols) if cols else np.zeros((len(weak), 1))


# ----------------------------------------------------------------------------- STEP 04 / 05
def _agglomerative(**kw):
    from sklearn.cluster import AgglomerativeClustering
    try:
        return AgglomerativeClustering(**kw)
    except TypeError:  # scikit-learn < 1.2 used 'affinity'
        if "metric" in kw:
            kw["affinity"] = kw.pop("metric")
        return AgglomerativeClustering(**kw)


def cluster_labels(weak, tau=0.5, linkage="average", weights=(0.5, 0.25, 0.25)):
    n = len(weak)
    D, info = combined_distance(weak, weights)
    if n == 0:
        return np.array([], dtype=int), D, info
    if n == 1:
        return np.array([0]), D, info
    if linkage == "ward":
        model = _agglomerative(n_clusters=None, distance_threshold=tau, linkage="ward")
        labels = model.fit_predict(feature_matrix(weak, weights))
    else:
        model = _agglomerative(n_clusters=None, distance_threshold=tau, linkage=linkage, metric="precomputed")
        labels = model.fit_predict(D)
    return labels, D, info


def pick_medoids(weak, labels, D, strategy="medoid", seed=0):
    """One representative per cluster. strategy='random' is the ablation baseline."""
    rng = random.Random(seed)
    clusters = []
    for lab in sorted(set(labels.tolist())):
        idx = [i for i, l in enumerate(labels) if l == lab]
        sub = D[np.ix_(idx, idx)]
        sums = sub.sum(axis=1)
        if strategy == "random":
            rep = rng.choice(idx)
        else:  # medoid; ties -> lowest line, then key (deterministic)
            rep = idx[min(range(len(idx)), key=lambda i: (round(float(sums[i]), 12), weak[idx[i]].line, weak[idx[i]].key))]
        mean_intra = float(sub.sum() / (len(idx) * (len(idx) - 1))) if len(idx) > 1 else 0.0
        clusters.append(Cluster(id=0, members=idx, medoid=rep, mean_intra=mean_intra))
    clusters.sort(key=lambda c: (weak[c.medoid].line, weak[c.medoid].key))
    for i, c in enumerate(clusters, 1):
        c.id = i
    return clusters


def cluster_mutants(weak, tau=0.5, linkage="average", weights=(0.5, 0.25, 0.25), strategy="medoid", seed=0):
    labels, D, info = cluster_labels(weak, tau, linkage, weights)
    clusters = pick_medoids(weak, labels, D, strategy, seed) if len(weak) else []
    info = dict(info, tau=tau, linkage=linkage, n_weak=len(weak), n_clusters=len(clusters),
                compression=round(len(clusters) / len(weak), 3) if weak else None)
    return clusters, D, info


def sweep_tau(weak, taus=(0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8), linkage="average", weights=(0.5, 0.25, 0.25)):
    """How many clusters (= LLM targets) each threshold yields; use it to choose tau."""
    return {t: len(set(cluster_labels(weak, t, linkage, weights)[0].tolist())) for t in taus}


# ----------------------------------------------------------------------------- java helpers
def _match_brace(src: str, open_idx: int) -> int:
    depth, i, n = 0, open_idx, len(src)
    while i < n:
        c = src[i]
        if c in "\"'":
            i += 1
            while i < n and src[i] != c:
                i += 2 if src[i] == "\\" else 1
        elif src.startswith("//", i):
            i = src.find("\n", i)
            if i == -1:
                return -1
        elif src.startswith("/*", i):
            j = src.find("*/", i + 2)
            if j == -1:
                return -1
            i = j + 1
        elif c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return -1


_TEST_HEADER = re.compile(
    r"@Test\b(?:\s*\([^)]*\))?\s*(?:@\w+(?:\([^)]*\))?\s*)*public\s+void\s+(\w+)\s*\([^)]*\)[^{;]*\{")


def extract_test_methods(java_src: str) -> dict:
    """{test method name: full source of the @Test method}."""
    out = {}
    java_src = java_src.replace("\r\n", "\n")
    for m in _TEST_HEADER.finditer(java_src):
        end = _match_brace(java_src, m.end() - 1)
        if end != -1:
            out[m.group(1)] = java_src[m.start(): end + 1]
    return out


_METHOD_DECL = re.compile(
    r"(?:public|private|protected|static|final|synchronized|\s)+[\w<>\[\],.?\s]+?\s+(\w+)\s*\([^)]*\)\s*(?:throws[^{;]*)?\{")


def method_callers_closure(source_java: str, method: str) -> set:
    """{method} plus every method that (transitively) calls it, from a regex call graph of the source."""
    src = source_java.replace("\r\n", "\n")
    bodies = {}
    for m in _METHOD_DECL.finditer(src):
        name = m.group(1)
        if name in ("if", "for", "while", "switch", "catch", "return", "new"):
            continue
        end = _match_brace(src, m.end() - 1)
        if end != -1:
            bodies[name] = bodies.get(name, "") + src[m.end(): end]
    closure, frontier = {method}, [method]
    while frontier:
        tgt = frontier.pop()
        for name, body in bodies.items():
            if name not in closure and re.search(r"\b" + re.escape(tgt) + r"\s*\(", body):
                closure.add(name)
                frontier.append(name)
    return closure


def tests_for_mutant(m: Mutant, test_methods: dict, max_tests=2, source_java: str | None = None, max_test_chars=1200):
    """Existing tests that reach the mutant.

    Order of evidence: (1) PIT fullMutationMatrix succeedingTests, narrowed to tests that call the mutated
    method or one of its callers; (2) static call graph: tests calling the mutated method or any caller of it
    (a private helper is reached through its public callers); (3) every test. Tests with no call into the
    closure (e.g. only a constructor) are ranked last; shorter tests first.
    """
    closure = method_callers_closure(source_java, m.method) if source_java else {m.method}

    def reaches(code):
        return any(re.search(r"\b" + re.escape(n) + r"\s*\(", code) for n in closure)

    pool = [n for n in (m.succeeding or []) if n in test_methods] or list(test_methods)
    direct = [n for n in pool if reaches(test_methods[n])]
    ranked = sorted(direct or pool, key=lambda n: (n not in direct, len(test_methods[n])))
    short = [n for n in ranked if len(test_methods[n]) <= max_test_chars]  # huge tests are noise for the LLM
    return (short or ranked)[:max_tests]



# Short, mutator-specific advice shown to the LLM (prompt v2). Keys = PIT mutator class names.
MUTATOR_HINTS = {
    "ConditionalsBoundaryMutator": "Boundary mutant (< vs <=, > vs >=). The outputs differ ONLY when the two compared values are EQUAL, so choose an input where they are equal and assert the exact result. If equal values give the same result in the original and the mutant, the mutant is equivalent.",
    "NegateConditionalsMutator": "The condition is inverted. Use one input that makes the condition true and one that makes it false, and assert the exact result for each.",
    "MathMutator": "An arithmetic operator was swapped. Avoid values where both operators agree (0 for + and -, 1 for * and /, equal operands). Use distinct non-zero values and assert the exact number or element.",
    "IncrementsMutator": "An increment/decrement was flipped. Assert the final counter value, or the exact number and order of elements the loop produces.",
    "InvertNegsMutator": "A numeric negation was removed. Use a non-zero value and assert the exact signed result.",
    "PrimitiveReturnsMutator": "The returned number is replaced by 0. Use an input where the original returns a NON-zero value and assert that exact value.",
    "BooleanTrueReturnValsMutator": "The returned boolean is replaced by true. Use an input where the original returns FALSE and assert it with assertFalse.",
    "BooleanFalseReturnValsMutator": "The returned boolean is replaced by false. Use an input where the original returns TRUE and assert it with assertTrue.",
    "EmptyObjectReturnValsMutator": "The returned object is replaced by an empty one. Use an input where the original returns something NON-empty and assert its exact contents.",
    "NullReturnValsMutator": "The returned object is replaced by null. Assert the result is not null and check its exact contents.",
    "VoidMethodCallMutator": "A void call (for example sort or set) was removed. Use an input where that call changes the outcome (for example unsorted data) and assert the resulting state or output.",
    "NonVoidMethodCallMutator": "A call's return value is replaced by a default. Use an input where that value matters and assert the exact final result.",
    "RemoveConditionalMutator_EQUAL_IF": "The condition is forced to true. Use an input where the original condition is false and assert the exact result.",
    "RemoveConditionalMutator_EQUAL_ELSE": "The condition is forced to false. Use an input where the original condition is true and assert the exact result.",
}

# ----------------------------------------------------------------------------- STEP 06
def _src_context(src_lines, line, radius=2):
    lo, hi = max(1, line - radius), min(len(src_lines), line + radius)
    return "\n".join(f"{'>>' if n == line else '  '} {n:3d}: {src_lines[n - 1]}" for n in range(lo, hi + 1))


def render_oracle_report(clusters, weak, src_lines, test_methods, max_code_chars=1800, source_java=None, hints=False,
                         lean=False):
    """Text that goes into the '## Mutation Report' slot of the oracle-strengthening prompt.

    lean=True (prompt v3) is written for small models: no multi-line code context, each kill hint shown once per
    mutator type, and only ONE short existing test per cluster. Long prompts made llama3.2:3b write tests that
    reference the source's private variables or assert nonsense.
    """
    if lean:
        max_code_chars = 600
    seen_hints = set()
    n_weak = sum(len(c.members) for c in clusters)
    parts = [
        f"{n_weak} mutants survived although existing tests EXECUTE them (weak assertions). They were grouped into "
        f"{len(clusters)} clusters of similar mutants; ONE representative per cluster is shown. A stronger assertion "
        f"that kills the representative is expected to kill the other members of its cluster as well.\n"
    ]
    for c in clusters:
        rep = weak[c.medoid]
        code = src_lines[rep.line - 1].strip() if 0 < rep.line <= len(src_lines) else ""
        others = [weak[i] for i in c.members if i != c.medoid]
        parts.append(f"Cluster {c.id} - representative mutant (cluster size {len(c.members)})")
        parts.append(f"- mutation: {rep.description} (mutator: {rep.mutator}) in method {rep.method}, line {rep.line}")
        parts.append(f"- mutated statement: {code}")
        if not lean:
            parts.append("```java\n" + _src_context(src_lines, rep.line) + "\n```")
        if hints and rep.mutator in MUTATOR_HINTS and not (lean and rep.mutator in seen_hints):
            parts.append("- how to kill this kind of mutant: " + MUTATOR_HINTS[rep.mutator])
            seen_hints.add(rep.mutator)
        if others:
            parts.append("- similar survivors in this cluster: " +
                         "; ".join(f"line {o.line} ({o.mutator})" for o in others[:8]) +
                         (" ..." if len(others) > 8 else ""))
        shown = tests_for_mutant(rep, test_methods, max_tests=1 if lean else 2, source_java=source_java or "\n".join(src_lines),
                                 max_test_chars=600 if lean else 1200)
        if shown:
            parts.append("- an existing test that runs this code but does NOT detect the mutation "
                         "(for context only, do not copy it):" if lean else
                         "- existing test(s) that run this code but do NOT detect the mutation "
                         "(their assertions are too weak):")
            for name in shown:
                body = test_methods[name]
                if len(body) > max_code_chars:
                    body = body[:max_code_chars] + "\n    // ... truncated"
                parts.append("```java\n" + body + "\n```")
        parts.append("")
    return "\n".join(parts)


def to_jsonable(clusters, weak, info):
    return {"info": info, "clusters": [{
        "id": c.id, "size": len(c.members), "mean_intra_distance": round(c.mean_intra, 3),
        "representative": weak[c.medoid].key,
        "members": [{"key": weak[i].key, "line": weak[i].line, "mutator": weak[i].mutator,
                     "description": weak[i].description} for i in c.members]} for c in clusters]}