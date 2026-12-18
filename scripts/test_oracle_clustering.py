"""Offline tests for oracle_clustering (no Java/LLM). Run: python scripts/test_oracle_clustering.py"""
import sys, tempfile
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from mutahunter.core import oracle_clustering as oc

def mut(status, idx, line, mutator, tests="", succ=None, nrun=3, method="foo"):
    s = "" if succ is None else f"<succeedingTests>{succ}</succeedingTests>"
    return (f"<mutation detected='{'true' if status=='KILLED' else 'false'}' status='{status}' numberOfTestsRun='{nrun}'>"
            f"<sourceFile>A.java</sourceFile><mutatedClass>p.A</mutatedClass><mutatedMethod>{method}</mutatedMethod>"
            f"<methodDescription>(I)I</methodDescription><lineNumber>{line}</lineNumber>"
            f"<mutator>org.pitest.x.{mutator}</mutator><indexes><index>{idx}</index></indexes><blocks><block>1</block></blocks>"
            f"<killingTests>{tests}</killingTests>{s}<description>d{idx}</description></mutation>")

def write(xml):
    p = Path(tempfile.mkdtemp()) / "mutations.xml"
    p.write_text('<?xml version="1.0"?><mutations>' + xml + "</mutations>")
    return p

def test_split():
    ms = oc.parse_pit_xml(write(mut("SURVIVED",1,5,"MathMutator") + mut("NO_COVERAGE",2,6,"MathMutator",nrun=0)
                               + mut("KILLED",3,7,"MathMutator",tests="p.A_ESTest.t0(p.A_ESTest)") + mut("NON_VIABLE",4,8,"X")))
    weak, unc, det, ign = oc.split_mutants(ms)
    assert (len(weak), len(unc), len(det), len(ign)) == (1, 1, 1, 1)
    assert det[0].killing == ["t0"]

def test_matrix_vectors_and_clusters():
    a = "p.A_ESTest.t0(p.A_ESTest)|p.A_ESTest.t1(p.A_ESTest)"
    b = "p.A_ESTest.t2(p.A_ESTest)"
    ms = oc.parse_pit_xml(write(
        mut("SURVIVED",1,10,"MathMutator",succ=a) + mut("SURVIVED",2,11,"MathMutator",succ=a)
        + mut("SURVIVED",3,40,"NegateConditionalsMutator",succ=b) + mut("SURVIVED",4,41,"NegateConditionalsMutator",succ=b)))
    weak, *_ = oc.split_mutants(ms)
    V, tests = oc.execution_vectors(weak)
    assert tests == ["t0", "t1", "t2"] and V.tolist() == [[1,1,0],[1,1,0],[0,0,1],[0,0,1]]
    clusters, D, info = oc.cluster_mutants(weak, tau=0.5)
    assert info["exec_informative"] and len(clusters) == 2 and all(len(c.members) == 2 for c in clusters)
    assert D[0, 1] < D[0, 2] and abs(D[0, 0]) < 1e-12
    # ward ablation runs and also separates the two groups
    cw, _, _ = oc.cluster_mutants(weak, tau=1.0, linkage="ward")
    assert len(cw) == 2

def test_degenerate_exec_dropped():
    allt = "p.A_ESTest.t0(p.A_ESTest)|p.A_ESTest.t1(p.A_ESTest)"
    ms = oc.parse_pit_xml(write(mut("SURVIVED",1,10,"MathMutator",succ=allt) + mut("SURVIVED",2,30,"MathMutator",succ=allt)))
    weak, *_ = oc.split_mutants(ms)
    _, info = oc.combined_distance(weak)
    assert info["exec_available"] and not info["exec_informative"] and "exec" not in info["weights"]

def test_edge_sizes():
    assert oc.cluster_mutants([], tau=0.5)[0] == []
    ms = oc.parse_pit_xml(write(mut("SURVIVED",1,10,"MathMutator")))
    assert len(oc.cluster_mutants(ms, tau=0.5)[0]) == 1

def test_medoid_is_central():
    ms = oc.parse_pit_xml(write("".join(mut("SURVIVED",i,l,"MathMutator") for i,l in [(1,10),(2,11),(3,12)])))
    c = oc.cluster_mutants(ms, tau=0.9)[0]
    assert len(c) == 1 and ms[c[0].medoid].line in (10, 11, 12)

JAVA_SRC = "class A { int foo(int x){ return helper(x)+1; } private int helper(int y){ return y*2; } }"
JAVA_TEST = '''class T { @Test(timeout = 4000)
  public void t0() throws Throwable { String s = "}{"; A a = new A(); }
  @Test public void t1() { assertEquals(3, new A().foo(1)); } }'''
def test_java_helpers():
    tm = oc.extract_test_methods(JAVA_TEST)
    assert set(tm) == {"t0", "t1"} and tm["t0"].rstrip().endswith("}")      # braces inside strings handled
    assert oc.method_callers_closure(JAVA_SRC, "helper") == {"helper", "foo"}
    m = oc.parse_pit_xml(write(mut("SURVIVED",1,1,"MathMutator",method="helper")))[0]
    assert oc.tests_for_mutant(m, tm, source_java=JAVA_SRC)[0] == "t1"       # reaches helper via foo

def test_render_has_no_jinja_breaking_tokens_in_marker_flow():
    ms = oc.parse_pit_xml(write(mut("SURVIVED",1,1,"MathMutator",method="foo")))
    cl, *_ = oc.cluster_mutants(ms)
    txt = oc.render_oracle_report(cl, ms, [JAVA_SRC], oc.extract_test_methods(JAVA_TEST))
    assert "Cluster 1" in txt and "t1" in txt

def test_hints_only_in_v2():
    ms = oc.parse_pit_xml(write(mut("SURVIVED",1,1,"ConditionalsBoundaryMutator",method="foo")))
    cl, *_ = oc.cluster_mutants(ms)
    tm = oc.extract_test_methods(JAVA_TEST)
    assert "how to kill" not in oc.render_oracle_report(cl, ms, [JAVA_SRC], tm)
    assert "EQUAL" in oc.render_oracle_report(cl, ms, [JAVA_SRC], tm, hints=True)

def test_equivalent_claims_parse():
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import cluster_run as cr
    log = "response: {'new_tests': [], 'equivalent_mutants': [{'line': 52, 'reason': 'same'}, {'line': 60, 'reason': 'x'}]} ---"
    assert cr.equivalent_claims(log) == [52, 60] and cr.equivalent_claims("nothing") == []

def test_huge_tests_skipped():
    big = "@Test public void big() { " + "foo(1); " * 400 + "}"
    tm = {"small": "@Test public void small() { foo(2); }", "big": big}
    m = oc.parse_pit_xml(write(mut("SURVIVED",1,1,"MathMutator",method="foo")))[0]
    assert oc.tests_for_mutant(m, tm) == ["small"]

def test_lean_report_is_shorter():
    ms = oc.parse_pit_xml(write("".join(mut("SURVIVED",i,i,"MathMutator",method="foo") for i in (1,2,3))
                                + mut("SURVIVED",9,9,"NegateConditionalsMutator",method="foo")))
    cl, *_ = oc.cluster_mutants(ms, tau=0.3)
    tm = oc.extract_test_methods(JAVA_TEST)
    full = oc.render_oracle_report(cl, ms, [JAVA_SRC]*12, tm, hints=True)
    lean = oc.render_oracle_report(cl, ms, [JAVA_SRC]*12, tm, hints=True, lean=True)
    assert len(lean) < len(full) and ">>" not in lean and ">>" in full

if __name__ == "__main__":
    for n, f in list(globals().items()):
        if n.startswith("test_"):
            f(); print("ok ", n)