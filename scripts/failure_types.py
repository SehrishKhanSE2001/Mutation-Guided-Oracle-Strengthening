You've run a lot in that session, and one result is important enough to look at before anything else. Of the 48 failed LLM tests, **67% were compile errors and only 33% were assertion failures**. That affects how you frame your thesis, so I'll check it carefully. I'll also extend the script so it shows which failures MUTGEN repaired and which stayed broken. Then the split of the unrepaired ones, which is the group the MUTGEN paper's "74%" refers to, is something you can measure yourself.

The script doesn't line up with the `id_0` log yet, so I'll look at the event sequence it sees.

## What your last run shows

Your first `failure_types.py` run covered the 48 tests that failed on their first run:

| Type | Count | Share |
|---|---|---|
| Compile errors | 32 | 67% |
| Assertion failures | 16 | 33% |

Within those:

- **25 "ambiguous assertEquals".** That's more than half of all 48 failures. It fits my earlier guess about `assertEquals(1, list.get(0))` mixing `int` and `Integer`, but the log only says "ambiguous", so that part is still a guess.
- **11 assertEquals, 3 assertTrue and 2 assertFalse failures** are real assertion failures.
- **4 "incompatible types" and 3 duplicate method names** make up the rest of the compile errors.

By class, `id_107` produced 20 compile errors and no assertion failures. `id_121` had 9 assertion failures and 4 compile errors, `id_75` had 3 and 3, and `id_37` had 5 compile errors.

For your thesis this means the LLM's failures in your run are mostly not wrong expected values. Most are compile errors, and the biggest group is an assertion call that doesn't compile. Don't assume that assertion failures dominate.

## Other points from your session

- **`id_159` crashed with the same YAML error as `id_24`.** The reply was cut off in the middle of `test_behavior: "Verify user login with need greater`. So 2 of your 9 classes lose the LLM step to the same MUTGEN weakness, where a cut-off reply crashes the YAML parser.
- **Duplicate tests are rare in these classes.** The reports show 6 added tests with 5 distinct in `id_101`, and 5 added with 4 distinct in `id_107`. The other classes show every test distinct. That's very different from `id_0`, where one test was copied 17 times.
- **The results backup copied without errors,** so `results_backup_10classes` exists.

## Updated script: repaired vs not repaired

The paper's claim is about failures MUTGEN **could not repair**, not about all failures. The attached `failure_types.py` now also matches each failed test to its repair by method name and reports the split. I tested it on your `id_0` log. It found 5 repaired, matching MUTGEN's own `fixed: 5`, and 4 unrepaired (2 assertion, 2 compile), which is what I worked out by hand earlier. I haven't run it on the new logs.

Replace the file at `C:\MUTGEN\scripts\failure_types.py`, then check the new version is in place and run it:

```powershell
Select-String -Path C:\MUTGEN\scripts\failure_types.py -Pattern "def repair_outcomes"
python C:\MUTGEN\scripts\failure_types.py
```

The first command should find a match. The output will now end with "Repaired by MUTGEN" and "NOT repaired" lines, each split into assertion and compile. If a class's log doesn't match MUTGEN's own fixed count, the script says so for that class and leaves it out of the split instead of guessing.

This is the closest figure to the paper's "74% of unrepaired failures" that you can measure in your setup. The settings still differ (a 3B model and one repair attempt per test), so don't present it as the same number.

Paste the new output, and then we can decide what your weak-oracle approach needs from this data.