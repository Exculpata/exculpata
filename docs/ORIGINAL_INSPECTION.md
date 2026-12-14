# Inspect originals and attachments

Open a source, choose **Review actions** and select **Inspect original and
attachments**. For a recording, open **Source details & extraction** and
choose **Inspect recording clocks and silence**. The results are review
leads. Verify them in the original and document any competing explanations.

An upload triggers local inspection for supported originals. This includes
uploads without a source role. The Case Assistant's `inspect_artifact` tool
only receives explicitly designated discovery within its authorized selection.
A member leaving a matter loses live access. Replacing an original on disk
prevents retrieval of its previously computed findings. Process-local results
can be recomputed on demand after restart. A pending check or failed inspection
is a gap.

## Containers

ZIP, plain ustar TAR and MIME email retain the original as received.
Inventory records preserve the chain of parent digests, member ordinals,
occurrence identities and paths. A member hash covers the decoded attachment
or expanded archive bytes. Parent hashes cover the enclosing representation.
ZIP members must have consistent headers, complete stored or deflated data
and a matching length and CRC. A checksum matching only a prefix is insufficient.
The inventory does not make all attachment contents searchable.

Choose **Add as a source** to submit one accepted member to normal upload
validation, storage limits and processing. The application reopens the
original and checks the entire chain again. A new source starts unclassified.
Its name includes the occurrence digest and its collection identifies the
parent upload. Keep the parent to reproduce the family. Before sharing an
original, remember that a recipient can extract the entire family.

Inspection never extracts to member-supplied paths. The configured upload
scanner applies to containers and children. Unavailable required scans block
inspection. Traversal, links, encrypted members, unsupported encodings,
malformed structures and budget failures appear as gaps. Limits include
six levels, 256 member occurrences, 25 MiB per member and 50 MiB expanded
across the tree. ZIP, gzip and bzip2 expansion is limited to 100-fold.
The directory budget is 2,048 entries per archive. Single-volume ZIP64
with consistent ordinary or wide lengths is supported. Split archives,
ambiguous descriptors, extra compressed streams and incomplete TAR end
markers leave gaps. Gzip and bzip2 must contain a supported TAR. A mailbox
must have valid envelope boundaries. Escaped body lines remain part of the
original message bytes. MIME parsing permits 16 levels
of multipart nesting, 2,048 parts per message and 64 KiB per header block.
Base64 and quoted-printable attachment lengths count toward the shared
budget before decoding. An incomplete escape withholds the attachment.

## Recordings and clock anchors

MP4, MOV and M4A inspection works with the movie index at either end of
the file. The local decoder seeks within a read-only copy of the verified
bytes in a private temporary directory. It uses a fixed MOV demuxer with
external track references disabled. The copy is removed when inspection
returns or raises an error. Other supported recording formats use a pipe.
The inspector rejects playlists, external data references, invalid movie
atom boundaries and more than 16,384 atoms along the inspected paths.

The local tools inspect packet timing and decode signed PCM. Measurements use
10 ms windows at 8 kHz, aggregate power across one to eight channels and mark sustained
intervals of at least one second. Digital silence means zero amplitude in
the decoded windows. A low floor is at least 40 dB below the median power
of active windows. These observations cannot identify a cause. Placement
accounts for leading samples the decoder reports as skipped. A detected
audio packet gap prevents placement of derived intervals on that track.
A reported change in codec parameters or a change in the MPEG audio frame
header also blocks placement. The inspector reads MP3 frame headers at
reported byte offsets. It cannot rule out re-encoding, unchanged parameters
across an edit or changes that the container or decoder does not report.
A leading audio delay over 250 ms and differences in the relative start
and end times are review leads. Check intentional track offsets and
differing durations before interpreting them. Packet coverage alone
cannot establish synchronization of speech and image. A creation timestamp
can be compared with a single offset-qualified first-frame OCR candidate.
A camera's recording clock need not equal the container creation timestamp.
If a movie reports a long frame duration covering an interval, the inspector
can flag a change in frame spacing without claiming a gap in packet coverage.

A CSV or TSV can supply calibration anchors. Use literal headers in this order.
The following example is synthetic.

```csv
stream,local_ms,master_ms,uncertainty_ms
Camera A,123000,3000,150
Camera A,124000,4000,100
Camera B,2100,3000,5
```

Each input row is a cited assertion about the same shared clock. The offset is
`master_ms - local_ms`, widened by the stated uncertainty on both sides.
Camera A has a feasible offset between −120,100 and −119,900 ms. Conflicting
intervals withhold that stream's alignment. No event is matched by name alone.
The constant-offset assumption needs review. Drift or a clock reset can
invalidate it. A fifth column named `max_ppm` sets a common nonnegative
integer rate limit in parts per million. Every row must supply the same
limit, below one million. For example, with limit 150, an anchor at local
0 ms and master 30 ± 1 ms and an anchor at local 1,000,000 ms and master
1,000,130 ± 1 ms allow a rate difference of 98 to 102 ppm. The offset
applies at zero. The solver intersects the joint rate and offset constraints
using rational arithmetic and rounds projected millisecond bounds outward.
An empty intersection leaves the affected stream unresolved. A linear fit
cannot disprove nonlinear drift between observed anchors.

### Check a recording against a report

Designate the recording, calibration table and report as discovery in the
same matter. Select those sources together in the Case Assistant or review
the dossier. Use `sha256:` followed by the recording's 64 lowercase digest
characters as the stream identifier. A name, speaker cluster, or digest
matching more than one selected recording cannot establish a link. The
shared clock for dated narratives is UTC milliseconds since the Unix epoch.
For a report that explicitly uses a relative shared time, prefix a passage
with a tag such as `[master_ms=4300 uncertainty_ms=20]`. Check that the time
origin agrees across all exhibits. Calendar, time zone and precision matter.
A whole-second timestamp represents a window through the last millisecond
in that second. Multiple dated clocks on one line remain unresolved.

The shared review compares verified TXT, DOCX and native PDF passages,
current saved transcript turns and timed recording observations. It checks
the transcript job against the recording and compares current revisions
with the search copy. A machine speaker cluster cannot establish identity.
The displayed clock interval accounts for the supplied calibration and
timestamp precision. Speech recognition and speaker attribution errors have
no inferred numerical bound. Use the local clip times to check the audio.
Recording observations are relative to the earliest verified packet start
after priming. Times outside the anchor span are marked as extrapolations.
The solver considers up to 10,000 anchors and 25,000 observations per
stream, with a budget of 100,000 supporting links. Oversized or unavailable
evidence requires separate review.

## Production families

Keep the DAT and accompanying OPT, LFP or DII together in one production
directory and collection. An unambiguous shared stem disambiguates multiple
pairs. Supply document and attachment bounds, including on the parent.
For example, a parent at G010 and child at G011–G012 share attachment
bounds G010–G012. Every declared interval must be accounted for. A blank
attachment range on a separate row does not justify overlapping the family.
DII records corroborate the image count and document start only.
The inspector never synthesizes individual page labels from a count.

Native and text paths are matched only against admitted members. For
image-only DAT records, a single identified image may support one member.
Multiple possible originals, conflicting declarations and changed bytes
leave gaps. No supplied path is opened as a filesystem path. The family
review allows 16 MiB per load or index file, 64 MiB in a request and
25,000 records per file. Inspect the source selection and collection before
relying on the search label, comparison or production summary.

## Coverage and lifecycle

- Non-recording originals are limited to 64 MiB. Email review is bounded
  at 25 MiB. Registered external sources require separate review. The pending
  queue holds 10,000 identities and the in-memory cache holds up to 512
  reports or 16 MiB. Closing the service clears both. Matter deletion waits
  for active inspection to stop.
- Recordings allow the upload limits of 5 GiB and 12 hours. Plan space
  for a private copy, up to 64 million bytes of ordered packet times and
  about 35 million bytes of frame powers. One track is decoded at a time.
  Signal power uses the exact median of nonnegative active frame powers
  (RMS at least 32 in signed 16-bit units). The separate speech preflight
  still samples the first audio track for up to ten minutes.
- The inspector permits 16 streams, four million packets and 512 MiB of
  streamed packet fields. It reorders up to 256 packets and accepts up to
  4,096 distinct display intervals per stream and 20,000 packet changes
  overall. Packet and signal subprocesses allow 300 seconds wall time
  each. New signal passes stop after 600 seconds of track review. Decoder
  CPU is bounded at 20 seconds per invocation and address space at 1.5 GiB.
  Other decoder calls default to 15 seconds wall time. Decoder errors, flagged
  corrupt packets, diagnostics over 64 KiB and incomplete outputs leave gaps.
  Ordinary warnings alone do not invalidate a measurement. Packet timing and
  first-frame review cannot certify that every video frame is decodable.
- PDF review inspects 12-page windows up to the 500-page intake ceiling.
  Failed windows split down to single pages. The inspector allows 420 seconds
  for starting comparisons, plus any decoder calls already in progress.
  It reports total, inspected, visually compared, unreadable and capped
  pages separately. Each comparison permits 20,000 native words and eight
  million sampled pixels. Solid dark, white or uniform gray regions may
  cover extractable words. The same word appearing visibly elsewhere cannot
  clear a covered occurrence. Layout, fonts, scan errors and empty regions
  can produce false leads. Inspect the rendered page before acting. Review
  leads omit the obscured words. The original may still disclose them.
- A separate, resource-limited PDF reader follows the final cross-reference
  offset and decreasing predecessor pointers. It verifies each prefix end
  and compares page ordinals across versions. Reports retain byte lengths,
  offsets, SHA-256 and change flags. They omit historical text and annotation
  bodies. This check covers ordinary tables and cross-reference streams,
  up to 64 versions, 8,192 page comparisons and 4,096 annotations per page.
  Hybrid references, unrecoverable structures, encrypted files and some
  nonstandard writers can leave an unverified chain. Page reordering and
  technical rewrites can produce changes. This is neither signature
  validation nor a conclusion about who made a change.
- Office review reads named package parts without following external links.
  Search and replay isolate visible text. Inspect the original for tracked
  insertions and deletions, hidden runs, notes, footnotes, comments, hidden
  slides, unlisted slides and metadata. Author and time labels are supplied
  by the file. There is no independent authentication. When an explicit
  slide list is absent, numbered parts are marked as a fallback. Embedded
  media, fields, layout effects and alternate rendering can affect visibility.
  The package allows 2,000 entries, 50 MiB total expansion and 16 MiB per
  XML part. XML depth, node counts and extracted characters have independent
  limits. The bounded child refuses DTDs and never runs macros or fields.
- Classic TIFF recognition handles up to 100 frames, 25 million pixels per
  frame, 100 million pixels in total and 96 MiB of cumulative previews.
  A single-frame preview can address a chain of up to 500 frames. Cycles,
  inconsistent extents or truncated frames block the batch. The inspector
  records the digest of each 2,048-pixel-edge preview and the original.
  Machine readings can be wrong. Blank or unreadable frames retain their
  original page positions and a coverage gap.
- PDF, JPEG, TIFF and email timestamps can be missing, unverifiable or in
  different time zones. A local wall-clock reversal alone cannot establish
  which event came first.

Run the synthetic controls with
`.venv/bin/python -m pytest -q tests/test_discovery_forensics.py tests/test_singularity_review_media.py tests/test_singularity_gauntlet_multimodal_forensics.py`.
