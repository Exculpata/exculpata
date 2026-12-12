-- Replace only the source-role CHECK. The caller holds BEGIN IMMEDIATE and
-- restores the content fences before committing on an existing installation.
CREATE TABLE trial_source_organization (
    matter_id TEXT NOT NULL REFERENCES workbench_matter(matter_id) ON DELETE CASCADE,
    document_id TEXT NOT NULL,
    collection_id TEXT REFERENCES workbench_source_collection(collection_id) ON DELETE SET NULL,
    relative_path TEXT NOT NULL,
    review_state TEXT NOT NULL DEFAULT 'unreviewed'
        CHECK (review_state IN ('unreviewed', 'reviewed', 'flagged')),
    added_by TEXT REFERENCES workbench_principal(principal_id),
    added_at TEXT NOT NULL,
    updated_by TEXT REFERENCES workbench_principal(principal_id),
    updated_at TEXT NOT NULL,
    source_role TEXT NOT NULL DEFAULT 'unclassified' CHECK(source_role IN
        ('unclassified', 'background', 'charging_document', 'defense_background',
         'discovery_production', 'defense_investigation')),
    role_revision INTEGER NOT NULL DEFAULT 0 CHECK(role_revision >= 0),
    role_updated_by TEXT REFERENCES workbench_principal(principal_id),
    role_updated_at TEXT,
    PRIMARY KEY (matter_id, document_id),
    FOREIGN KEY (matter_id, collection_id)
        REFERENCES workbench_source_collection(matter_id, collection_id)
);
INSERT INTO trial_source_organization SELECT * FROM workbench_source_organization;
DROP TABLE workbench_source_organization;
ALTER TABLE trial_source_organization RENAME TO workbench_source_organization;
CREATE INDEX workbench_source_organization_library_idx ON workbench_source_organization(
    matter_id, collection_id, review_state, updated_at DESC, document_id
);
