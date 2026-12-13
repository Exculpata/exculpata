CREATE TABLE IF NOT EXISTS workbench_review_sweep (
    matter_id TEXT NOT NULL REFERENCES workbench_matter(matter_id) ON DELETE CASCADE,
    actor_id TEXT NOT NULL REFERENCES workbench_principal(principal_id),
    generation INTEGER NOT NULL CHECK(generation > 0),
    state TEXT NOT NULL CHECK(state IN ('running','paused','cancelled','complete','stale','failed')),
    fingerprint TEXT NOT NULL CHECK(length(fingerprint)=64),
    checkpoint TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY(matter_id,actor_id)
);
