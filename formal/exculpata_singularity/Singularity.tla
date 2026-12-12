------------------------- MODULE Singularity -------------------------
EXTENDS Naturals, Sequences
CONSTANT Mutant
VARIABLE s

(* One fresh matter, a single admitted inventory row with one derived
   child, one supplement replacing its Bates identity and two reviewers.
   "proof" is current applicability, not possession of an offline copy. *)
Initial == [sources |-> 1, child |-> FALSE, member |-> TRUE, attempt |-> 1,
    crashed |-> FALSE, recovered |-> FALSE, written |-> FALSE, progress |-> 0, revision |-> 0, human |-> 0,
    lastHuman |-> 0, exposed |-> FALSE, delta |-> FALSE, proof |-> 0,
    cited |-> FALSE, checked |-> FALSE, private |-> FALSE, restored |-> FALSE,
    authenticated |-> FALSE, exiting |-> FALSE, confirmed |-> FALSE,
    purged |-> FALSE]
Init == s = Initial

(* A recoverable failure is atomic even if the process dies after SQL
   writes but before commit. Recovering a lease must fence the old token. *)
Crash(b,n) ==
    /\ ~b.crashed /\ b.attempt = 1 /\ ~b.written
    /\ n = [b EXCEPT !.crashed = TRUE, !.written = (Mutant = "Recovery_partial")]
Resume(b,n) ==
    /\ b.crashed /\ b.attempt = 1
    /\ n = [b EXCEPT !.attempt = IF Mutant = "Recovery_token" THEN 1 ELSE 2,
                     !.crashed = FALSE, !.recovered = TRUE, !.written = (Mutant = "Recovery_phantom")]
Record(b,n) ==
    /\ ~b.written /\ ~b.crashed /\ b.member
    /\ n = [b EXCEPT !.written = TRUE, !.progress = 1]
Edit(b,n) ==
    /\ b.written /\ b.member /\ b.revision = 0
    /\ \E choice \in {1,2}: n = [b EXCEPT !.revision = 1, !.human = choice,
                                     !.lastHuman = choice]
StaleEditor(b,n) ==
    /\ b.revision = 1
    /\ n = IF Mutant = "Review_stale" THEN [b EXCEPT !.human = 3 - @] ELSE b
LateWorker(b,n) ==
    /\ b.revision = 1
    /\ n = IF Mutant = "Review_worker" THEN [b EXCEPT !.human = 0]
           ELSE IF Mutant = "Review_revision" THEN [b EXCEPT !.revision = 0] ELSE b

(* An admitted child belongs to the first original. The old occurrence is
   retained even when the active production and every dependent change. *)
Child(b,n) ==
    /\ ~b.child
    /\ n = [b EXCEPT !.child = TRUE,
                     !.sources = IF Mutant = "Lineage_orphan" THEN 0 ELSE @]
Supplement(b,n) ==
    /\ b.sources = 1
    /\ n = [b EXCEPT !.sources = 2,
                     !.delta = (Mutant # "Lineage_delta"),
                     !.proof = IF Mutant = "Support_supplement" THEN @ ELSE 0,
                     !.human = IF Mutant = "Review_supplement" THEN 0 ELSE @]
Revoke(b,n) ==
    /\ b.member
    /\ n = [b EXCEPT !.member = FALSE,
                     !.exposed = IF Mutant = "Access_revoke" THEN @ ELSE FALSE]
DeniedRead(b,n) ==
    /\ ~b.member
    /\ n = [b EXCEPT !.exposed = (Mutant = "Access_cached")]
Open(b,n) ==
    /\ b.member \/ Mutant = "Access_grant"
    /\ n = [b EXCEPT !.exposed = TRUE]

(* Selection is allowed only for a complete, replayed witness at the
   independently retained root. Inspect both a valid and a forged input.
   Private columns must never get through to an admitted projection. *)
Disclose(b,n) ==
    /\ b.member \/ Mutant = "Access_export"
    /\ \E cited, verified, hidden \in BOOLEAN:
       /\ cited \/ Mutant = "Support_uncited"
       /\ verified \/ Mutant = "Support_root"
       /\ ~hidden \/ Mutant = "Disclosure_notes"
       /\ n = [b EXCEPT !.proof = b.sources, !.cited = cited, !.checked = verified,
                        !.private = hidden, !.exposed = TRUE]
Restore(b,n) ==
    /\ ~b.restored /\ b.member
    /\ \E valid \in BOOLEAN:
       /\ valid \/ Mutant = "RestoreSafety_tag"
       /\ n = [b EXCEPT !.authenticated = valid, !.restored = TRUE,
                        !.human = IF Mutant = "Review_restore" THEN 0 ELSE @]
Exit(b,n) ==
    /\ b.written /\ ~b.crashed
    /\ n = [b EXCEPT !.exiting = TRUE, !.exposed = FALSE]
Confirm(b,n) ==
    /\ b.exiting /\ ~b.confirmed
    /\ n = [b EXCEPT !.confirmed = TRUE]
Purge(b,n) ==
    /\ b.exiting /\ (b.confirmed \/ Mutant = "Erasure_early")
    /\ n = [Initial EXCEPT !.purged = TRUE, !.exiting = TRUE,
       !.confirmed = b.confirmed,
       !.sources = IF Mutant = "Erasure_original" THEN b.sources ELSE 0,
       !.child = IF Mutant = "Erasure_child" THEN b.child ELSE FALSE,
       !.member = IF Mutant = "Erasure_grant" THEN b.member ELSE FALSE,
       !.proof = IF Mutant = "Erasure_proof" THEN b.proof ELSE 0,
       !.attempt = 0]

Actions == {"Crash", "Resume", "Record", "Edit", "StaleEditor", "LateWorker",
    "Child", "Supplement", "Revoke", "DeniedRead", "Open", "Disclose",
    "Restore", "Exit", "Confirm", "Purge"}
Step(b,a,n) ==
    /\ ~b.purged
    /\ IF b.exiting THEN (a = "Confirm" /\ Confirm(b,n)) \/ (a = "Purge" /\ Purge(b,n))
       ELSE CASE a = "Crash" -> Crash(b,n)
              [] a = "Resume" -> Resume(b,n)
              [] a = "Record" -> Record(b,n)
              [] a = "Edit" -> Edit(b,n)
              [] a = "StaleEditor" -> StaleEditor(b,n)
              [] a = "LateWorker" -> LateWorker(b,n)
              [] a = "Child" -> Child(b,n)
              [] a = "Supplement" -> Supplement(b,n)
              [] a = "Revoke" -> Revoke(b,n)
              [] a = "DeniedRead" -> DeniedRead(b,n)
              [] a = "Open" -> Open(b,n)
              [] a = "Disclose" -> Disclose(b,n)
              [] a = "Restore" -> Restore(b,n)
              [] a = "Exit" -> Exit(b,n)
              [] OTHER -> FALSE

Next == (\E a \in Actions: Step(s,a,s')) \/ UNCHANGED s
TypeOK == s \in [sources:0..2, child:BOOLEAN, member:BOOLEAN, attempt:0..2,
    crashed:BOOLEAN, recovered:BOOLEAN, written:BOOLEAN, progress:0..1, revision:0..1, human:0..2,
    lastHuman:0..2, exposed:BOOLEAN, delta:BOOLEAN, proof:0..2, cited:BOOLEAN,
    checked:BOOLEAN, private:BOOLEAN, restored:BOOLEAN, authenticated:BOOLEAN,
    exiting:BOOLEAN, confirmed:BOOLEAN, purged:BOOLEAN]
Recovery == (s.crashed => ~s.written) /\ (s.recovered => s.attempt = 2)
            /\ (s.written <=> s.progress = 1)
Review == s.human = s.lastHuman /\ (s.revision = 0 <=> s.human = 0)
Lineage == (s.child => s.sources > 0) /\ (s.sources = 2 <=> s.delta)
Support == s.proof # 0 => s.cited /\ s.checked /\ s.proof = s.sources
Access == s.exposed => s.member /\ ~s.exiting
Disclosure == ~s.private
RestoreSafety == s.restored => s.authenticated
Erasure == s.purged => s.exiting /\ s.confirmed /\ s.sources = 0 /\ ~s.child
              /\ s.proof = 0 /\ ~s.member /\ ~s.written /\ s.human = 0
Spec == Init /\ [][Next]_s
======================================================================
