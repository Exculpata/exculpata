CREATE TABLE IF NOT EXISTS workbench_trial_review (
    matter_id TEXT NOT NULL REFERENCES workbench_matter(matter_id) ON DELETE CASCADE,
    object_id TEXT NOT NULL CHECK (length(object_id)=64),
    kind TEXT NOT NULL CHECK (kind IN ('element','chapter','imported_chapter')),
    revision INTEGER NOT NULL CHECK (revision > 0),
    ordinal INTEGER NOT NULL CHECK (ordinal BETWEEN 0 AND 3),
    body TEXT NOT NULL CHECK (length(body) BETWEEN 1 AND 2000),
    source_refs_json TEXT NOT NULL,
    updated_by TEXT NOT NULL REFERENCES workbench_principal(principal_id),
    updated_at TEXT NOT NULL,
    PRIMARY KEY (matter_id, object_id, revision)
);
