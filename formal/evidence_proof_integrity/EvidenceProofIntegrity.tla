--------------------- MODULE EvidenceProofIntegrity ---------------------
EXTENDS Naturals

CONSTANTS MaxRevision, Mutant
Workers == {1, 2}
Versions == {1, 2}
Revisions == 0..MaxRevision

(* One source, one reviewer-owned decision, two independently delayed jobs.
   proof models live support, not retained historical excerpts. A version may
   change even if the bytes are identical. Digest equality is abstracted by
   "admitted" versus "changed". Every job captures the admitted bytes. *)
VARIABLES source, jobs, proof, review, access
vars == <<source, jobs, proof, review, access>>

Idle == [version |-> 0, revision |-> 0]
Empty == [version |-> 0, cited |-> FALSE, derived |-> FALSE, replayed |-> FALSE]
Live == proof.version # 0

Init ==
    /\ source = [version |-> 1, digest |-> "admitted"]
    /\ jobs = [w \in Workers |-> Idle]
    /\ proof = Empty
    /\ review = [revision |-> 0, visible |-> 0, lastHuman |-> 0]
    /\ access = [member |-> TRUE, projected |-> FALSE, export |-> "none"]

Start(w) ==
    /\ access.member /\ jobs[w] = Idle /\ source.digest = "admitted"
    /\ jobs' = [jobs EXCEPT ![w] = [version |-> source.version,
                                    revision |-> review.revision]]
    /\ UNCHANGED <<source, proof, review, access>>

(* The final admission rechecks the original and current authority. The
   proposed citation and receipt can independently be absent or invalid.
   Review proposals have no authority to edit a confirmed human field. *)
Finish(w, cited, derived, replayed) ==
    /\ jobs[w] # Idle
    /\ jobs' = [jobs EXCEPT ![w] = Idle]
    /\ LET sameSource == jobs[w].version = source.version /\ source.digest = "admitted"
           sameRevision == jobs[w].revision = review.revision
           eligible == access.member /\ (sameSource \/ Mutant = "E1_worker")
                       /\ (cited \/ Mutant = "E2_uncited")
                       /\ (~derived \/ replayed \/ Mutant = "E2_receipt")
           replaceHuman == IF sameRevision THEN Mutant = "E4_proposal"
                           ELSE Mutant = "E4_worker"
       IN /\ proof' = IF eligible /\ sameRevision
                      THEN [version |-> jobs[w].version, cited |-> cited,
                            derived |-> derived, replayed |-> replayed]
                      ELSE proof
          /\ review' = IF eligible /\ replaceHuman THEN [review EXCEPT !.visible = 0]
                       ELSE review
    /\ UNCHANGED <<source, access>>

(* A stale browser can submit any previously displayed revision. A separate
   history field records only a fresh human confirmation. Distinct edits have
   distinct identity even if the submitted texts happen to match. *)
HumanEdit(shown) ==
    /\ access.member /\ review.revision < MaxRevision
    /\ shown <= review.revision
    /\ (shown = review.revision \/ Mutant = "E4_editor")
    /\ review' = [revision |-> review.revision + 1, visible |-> review.revision + 1,
                  lastHuman |-> IF shown = review.revision THEN review.revision + 1
                                ELSE review.lastHuman]
    /\ UNCHANGED <<source, jobs, proof, access>>

(* All live reads revalidate the current binding. A completed download is
   external and remains recorded under its admission-time authority. *)
ChangeBytes ==
    /\ source.digest = "admitted"
    /\ source' = [source EXCEPT !.digest = "changed"]
    /\ proof' = IF Mutant = "E1_bytes" THEN proof ELSE Empty
    /\ access' = [access EXCEPT !.projected = FALSE]
    /\ UNCHANGED <<jobs, review>>

Supersede ==
    /\ source.version = 1
    /\ source' = [version |-> 2, digest |-> "admitted"]
    /\ proof' = IF Mutant = "E1_version" THEN proof ELSE Empty
    /\ access' = [access EXCEPT !.projected = FALSE]
    /\ UNCHANGED <<jobs, review>>

ChangeMembership ==
    /\ access' = [access EXCEPT !.member = ~@, !.projected = FALSE]
    /\ UNCHANGED <<source, jobs, proof, review>>

Project ==
    /\ Live /\ (access.member \/ Mutant = "A1_projection")
    /\ access' = [access EXCEPT !.projected = TRUE]
    /\ UNCHANGED <<source, jobs, proof, review>>

AdmitExport ==
    /\ Live /\ (access.member \/ Mutant = "A1_export")
    /\ access' = [access EXCEPT !.export = IF access.member THEN "admitted" ELSE "revoked"]
    /\ UNCHANGED <<source, jobs, proof, review>>

Next ==
    \/ \E w \in Workers: Start(w) \/ \E c, d, r \in BOOLEAN: Finish(w, c, d, r)
    \/ \E shown \in Revisions: HumanEdit(shown)
    \/ ChangeBytes \/ Supersede \/ ChangeMembership \/ Project \/ AdmitExport

TypeOK ==
    /\ source \in [version: Versions, digest: {"admitted", "changed"}]
    /\ jobs \in [Workers -> ({Idle} \cup [version: Versions, revision: Revisions])]
    /\ proof \in [version: Versions \cup {0}, cited: BOOLEAN, derived: BOOLEAN, replayed: BOOLEAN]
    /\ review \in [revision: Revisions, visible: Revisions, lastHuman: Revisions]
    /\ access \in [member: BOOLEAN, projected: BOOLEAN, export: {"none", "admitted", "revoked"}]

E1 == (Live => (proof.version = source.version /\ source.digest = "admitted"))
      /\ (access.projected => Live)
E2 == Live => (proof.cited /\ (proof.derived => proof.replayed))
E4 == review.visible = review.lastHuman
A1 == (access.projected => access.member) /\ access.export # "revoked"

Spec == Init /\ [][Next]_vars
=============================================================================
