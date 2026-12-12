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
across the tree. ZIP expansion is limited to 100-fold. The directory budget
is 2,048 entries per archive, including the end marker for TAR. A directory
over budget can be rejected as a whole. ZIP64, multipart ZIP and compressed
TAR are outside this inspection contract. MIME parsing permits 16 levels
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
10 ms windows at 8 kHz, aggregate mono or stereo power and mark sustained
intervals of at least one second. Digital silence means zero amplitude in
the decoded windows. A low floor is at least 40 dB below the median power
of active windows. These observations cannot identify a cause. Placement
accounts for leading samples the decoder reports as skipped. A detected
audio packet gap prevents placement of derived intervals. A creation timestamp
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
invalidate it.

## Coverage and lifecycle

- The worker reads uploaded originals up to 64 MiB. Email review is bounded
  at 25 MiB. Registered external sources require separate review. The pending
  queue holds 10,000 identities and the in-memory cache holds up to 512
  reports or 16 MiB. Closing the service clears both. Matter deletion waits
  for active inspection to stop.
- The packet report is bounded at 16 MiB. Signal review covers the first
  audio track of recordings up to ten minutes, with explicit omissions for
  additional tracks, larger inputs and incompatible streaming containers.
  Each decoder invocation has a 15-second timeout. Decoder errors, flagged
  corrupt packets, diagnostics over 64 KiB and incomplete outputs leave gaps.
  Ordinary warnings alone do not invalidate a measurement. Packet timing and
  first-frame review cannot certify that every video frame is decodable.
- Native PDF text regions are compared against local rendering and OCR
  on up to 12 pages. Solid dark or white regions may cover extractable words.
  Layout, fonts and OCR errors can also produce differences. Review the
  visible page without redistributing its underlying text. An unmatched
  text region outside the page bounds makes that comparison unavailable.
- PDF, JPEG, TIFF and email timestamps can be missing, unverifiable or in
  different time zones. A local wall-clock reversal alone cannot establish
  which event came first.

Run the synthetic controls with
`.venv/bin/python -m pytest -q tests/test_discovery_forensics.py tests/test_singularity_review_media.py tests/test_singularity_gauntlet_multimodal_forensics.py`.
