# Trial review

Use **Case file → Trial review** in an authorized matter. The case dossier links to the same review. No model is required. The examples below use synthetic records.

## Link an allegation to the record

1. Open a source and change its role. Choose **Charging document** for the allegations and **Discovery production** for each produced item. Defense background, defense investigation, legacy background and unclassified sources remain outside these comparisons.
2. Cite a charging passage in a Timeline **event**. Only active events can link evidence to an element. Ordinary assertions and dismissed events stay outside the review. Give the event a count and an element separated by a vertical bar, such as `Count 1 | Presence`. Use the cited text as the allegation. A line of extracted text in the form `Count 1 | Presence | A van arrived.` also creates an element before you link any evidence.
3. Attach produced passages to that same record. Choose **supporting** or **competing** for each passage. For a statement, attribute it to the witness using a consistent name. If known, append the recording time with its UTC offset, such as `River | 2026-09-01T04:00:00Z`. The event date belongs on the record itself.
4. Check the cited originals and the gaps. Set your assessment to **unreviewed**, **contested**, **verified** or **critical vulnerability**. Each save checks the current evidence and revision. A stale form returns a conflict, preserving the other reviewer's work.

The matrix uses explicit roles, the event link and the reviewer's stance. A matching filename or phrase alone cannot turn an allegation into support. A copy with the same SHA-256 digest as the charging original is excluded from both sides of that element. A single witness and a repeated original receive separate warnings. Two distinct originals can still contain the same report. Check for shared sources before treating them as corroboration.

## Test a theory

Enter a theory in **Test a theory**. For example, try *No van arrived at the gate*. Potential challenges are produced supporting statements ranked by the number of distinct matching terms in the passage and element name. Each branch includes competing accounts on that element. Inspect the passages for negation, context and credibility. Ranking measures shared words. It cannot decide how likely an account is or whether it defeats a defense.

The same read-only tool, `stress_test_theory`, is available to the case assistant. Restricting documents also restricts which charging records and accounts can participate. The tool omits private question edits and human assessments. A zero-result search may indicate missing links, unavailable originals, a restricted selection or different wording.

## Compare accounts and rehearse

The accounts section compares consecutive statements with the same event and case-insensitive attribution. Distinguish people who share a name when linking their statements. Text, extracted pages and transcript segments use the same citation mechanism. An account must be attached to an event to enter the comparison. Check source coverage, speaker attribution and transcription quality before relying on any difference.

The comparison flags explicit surface changes such as color, quantity, visibility and clock wording. An ambiguous time remains unresolved. A first-appearance label requires an unambiguous recording order and no earlier mention of that type of detail in the compared accounts. Several colors in one account, for example, count as a prior mention even when the individual colors cannot be paired. A report or video reference is a lead for review. It cannot establish influence, deception or intent.

Open a chapter to check its four steps. An admission advances to the next question. A denial or lapse of memory leads back to the cited passage. Page highlights and timed playback depend on the source's available coordinates and media. Each edited question retains its original anchor. Download the current version as Word or Markdown, or include it in a private courtroom binder. Treat every draft as counsel's work product.

## Changed evidence and handoff

The review checks original bytes, versions and passage digests again on use. Reclassification, changed sources or changed links can detach a saved assessment or question. Check the coverage messages and revisit the sources. Older revisions remain in the local matter's audit history until purge.

On an authenticated matter import, a saved question can reappear as an **imported draft** only when both original passages can be unambiguously rebound. Check the new citations and wording. Human assessments require a fresh review. The authenticated portable package and the full courtroom binder can include sensitive work product. Use the separate disclosure export only after checking the selected originals themselves for privileged content.
