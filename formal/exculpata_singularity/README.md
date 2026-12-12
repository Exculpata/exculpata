# Trial preparation safety checks

Use Java 21+, the repository development environment and the
[reviewed TLC build](../evidence_proof_integrity/README.md). Both integrity
runners pin the same upstream jar. Verify the rolling release before use.
The scripts reject an unrecognized build before launching Java.

Run from the repository root in a synthetic test environment without an
external managed storage root, database or model endpoint.

```sh
export TLA2TOOLS_JAR=/path/to/reviewed/tla2tools.jar
formal/exculpata_singularity/check.sh
.venv/bin/python -m formal.exculpata_singularity.mutations
.venv/bin/python -m pytest -q tests/test_singularity_gauntlet_proof_refinement.py tests/test_singularity_mutation_controls.py
```

The shell runner copies the models and jar to temporary storage. With no
arguments it checks the control, all model faults, live traces and a forged
trace. Use `control`, `mutants` or `replay` to run an individual stage.
`check_trace_refinement.sh` runs the last stage on its own. To keep the
synthetic JSON observations, pass an empty temporary output directory to
`.venv/bin/python -m formal.exculpata_singularity.chaos`. The harness starts
a new local installation for each trial. It creates and removes only those
disposable fixtures.

## Model boundary

[Singularity.tla](Singularity.tla) covers one matter, an admitted original
with a nested occurrence, a changed production, a worker and a replacement,
two editors and a revocable reviewer. It tracks live applicability of a
proof separately from copies already delivered. Admission, replay, digest
comparisons and authorization decisions are atomic inputs to the model.

| Invariant | Required observation | Deliberate faults |
| --- | --- | ---: |
| Recovery | Interrupted writes roll back, progress agrees with saved decisions, retry changes lease | 3 |
| Review | A competing form, supplemental production, worker or restore cannot replace an accepted choice | 5 |
| Lineage | A child retains its original and the supplement changes coverage | 2 |
| Support | Live proofs have cited, checked, current inputs | 3 |
| Access | A live opening requires a current grant | 4 |
| Disclosure | The projection excludes private material | 1 |
| RestoreSafety | The imported copy passes authentication | 1 |
| Erasure | Confirmation precedes removal of the original, child, grants, proof and decisions | 5 |

TLC explores interleavings from a fresh worker claim. Every deliberate
fault must return exit status 12 **and** report its designated invariant.
The [exit model](../case_exit_purge/README.md) separately explores
confirmation freshness and [evidence integrity](../evidence_proof_integrity/README.md)
checks supersession, receipts and multiple workers.

## Runtime observations

[chaos.py](chaos.py) runs real workbench and repository operations. Its
thread-local profiling hook pauses selected method entries without
recording arguments or frame contents. It restores the previous hook on
exit. The application does not import this harness.

1. Admit a synthetic email and search for its exact passage. Kill a
   spawned worker after both decision and progress writes, before commit.
   Read committed state from the parent, recover and claim the job, then
   resolve the original citation and finish the decision.
2. Overlap two submissions of the same revision using separate connections.
   The seed selects which transaction gets the write lock first. Require
   a stale revision conflict and a rejected late worker.
3. Vary the order of nested ZIP inspection and re-resolution, reading,
   disclosure, a replacement with the same Bates label, and authenticated
   export and import on a clean workbench. Compare the original byte digests,
   check the saved review in the encrypted archive and reject a changed
   authentication tag before matter creation. Historical approvals remain
   historical. They grant no authority in the destination.
4. Revoke a grant while another connection waits at its export check.
   In selected schedules the supplement arrives during that wait. Require
   denial on both the cached capability and the paused read.
5. Begin explicit exit, refuse an early confirmation, advance only the
   fixture clock and obtain a fresh confirmation. Complete deletion during
   a pending owner read and require denial. Check the source tree,
   quarantine and matter listings.

Each of 13 seeds yields 17 observations. [refinement.py](refinement.py)
accepts only a closed set of booleans, integers, action names and columns.
It requires a complete trace, checks the expected changes and serializes
the synthetic values in a fixed order. [TraceReplay.tla](TraceReplay.tla)
starts a distinct TLC stream for each seed. Every adjacent pair must satisfy
the **same** `Step` relation as the bounded model, all state invariants
must hold and the trace must end in deletion. Changing a recovery action
after Python validation must trigger the TLC invariant `Refines`.

The trace captures public outcomes and committed state at selected boundaries.
Several implementation operations may correspond to a single step. A failed
write preserving the visible state can be a stuttering step. These checks
establish the relation on the recorded schedules only. They cannot establish
all possible schedules, power loss durability, deployed isolation,
cryptographic strength, the truth of evidence or secure physical erasure.
A synthetic clean scanner stands in for malware detection.

## Python mutations

[mutations.py](mutations.py) requires the original named pytest controls
to pass first. It changes one expression at a unique source location in a
temporary module, then runs the associated test in a fresh interpreter.
The runner confirms the changed module was loaded and requires the expected
test to fail an assertion. Collection, fixture, startup and timeout errors
do not count. Source files in the checkout stay unchanged.

The 32 mutations cover matter capabilities and review workers (7), portable
Merkle and disclosure checks including calculation edges and minimal
infeasible cores (13), time and original span admission (3), recording and
document inspection (7), and supplemental reporting (2). The result measures
these specific faults. It leaves other implementation mistakes possible.
