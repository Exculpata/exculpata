# Evidence proof integrity

This bounded TLA+ model checks the admission and invalidation rules in
[IDEAL](../../docs/IDEAL.md) for one matter, one proof, one original, two
concurrently running workers, and one reviewer-owned decision. It permits two
confirmed edits. Either editor may submit any revision it could previously have
seen. The source can be superseded once, and the digest can change in either
version. The actor can lose and regain membership between any two actions.

## Replay

Use Java 21 or newer and the TLA+ tools v1.8.0 rolling pre-release. TLC2
2026.12.11.044615 (revision `308bdb6`) is pinned to SHA-256
`f2f243b0a8207e164e7291ef14d0c1fae7be9c7ff00f3b613a72fc407ac4e22a`.
The tag is rebuilt over time. If it changes, independently review the
[published release digest](https://github.com/tlaplus/tlaplus/releases/tag/v1.8.0)
and set `TLA2TOOLS_SHA256` to that digest for the reviewed build. The runner
copies the jar and model to a disposable directory and checks the pin before
invoking Java.

From the repository root, run

```sh
tools=$(mktemp -d)
export TLA2TOOLS_JAR="$tools/tla2tools.jar"
curl -fLsS https://github.com/tlaplus/tlaplus/releases/download/v1.8.0/tla2tools.jar -o "$TLA2TOOLS_JAR"
formal/evidence_proof_integrity/check.sh
formal/evidence_proof_integrity/check.sh mutants
.venv/bin/python -m pytest -q tests/test_evidence_proof_integrity_model.py
```

With the default pin, TLC explored **37,138 generated states, 2,394 distinct
states, depth 11, zero remaining**. The control passed all five invariants,
including `TypeOK`. All ten mutant runs terminated with TLC exit 12 and
the exact expected invariant violation. A loading error or a different failed
check cannot satisfy the mutant runner.

## Model and fault boundaries

| Rule | Actions and safety condition | Deliberate mutants |
| --- | --- | --- |
| E1 | `ChangeBytes` and `Supersede` invalidate live support. `Finish` checks the worker's captured version and admitted digest. | `E1_bytes`, `E1_version`, `E1_worker` |
| E2 | `Finish` accepts only a resolved citation and requires a replayed calculation for derived facts. | `E2_uncited`, `E2_receipt` |
| E4 | `HumanEdit` changes the visible decision only from a current form. `Finish` may propose work. The last fresh human edit remains visible after any worker completion. | `E4_editor`, `E4_worker`, `E4_proposal` |
| A1 | `ChangeMembership` removes live projection. `Project` and `AdmitExport` check membership at admission. The model preserves whether an earlier export was authorized when admitted. | `A1_projection`, `A1_export` |

`Start` captures the revision and source version. Each `Finish` represents a
final checked admission. The review history variable `lastHuman` tracks only
fresh human edits, independently of the visible value. Revision identities
stand for distinct reviewed contents. We treat original checks, receipt replay,
and authorization as atomic inputs to each admission decision. Changing a
source or revoking access can prevent future live use. An already delivered
offline copy remains outside the application's control.

The model abstracts the checks in `case_assistant.py`, `proof_bundle.py`,
`review_decision_repository.py`, `evidence_studio_routes.py` and
`courtroom_binder.py` under `src/case_intelligence/`. Compare the executable
synthetic traces in [proof tests](../../tests/test_trial_gauntlet_proof.py),
[authority tests](../../tests/test_trial_gauntlet_authority.py) and the
[loopback drill](../../tests/test_trial_prep_loopback.py).
The finite search assumes correct hash comparisons, exact source resolution,
trustworthy calculation replay and transaction isolation. It cannot prove
those implementations, user intent, statement accuracy, availability, or a
refinement relation between the Python source and the model.
