BEGIN;

-- Keep searchable discovery formats aligned with admission. Archives
-- have no searchable body and remain outside both derived projections.
ALTER TABLE review_document
  DROP CONSTRAINT IF EXISTS review_document_media_type_check;
ALTER TABLE review_document
  ADD CONSTRAINT review_document_media_type_check
  CHECK (media_type IN (
    'application/pdf',
    'text/plain',
    'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
    'image/jpeg',
    'image/png',
    'image/tiff',
    'message/rfc822',
    'text/csv',
    'text/tab-separated-values',
    'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    'audio/wav',
    'audio/mpeg',
    'audio/mp4',
    'audio/ogg',
    'video/mp4',
    'video/quicktime',
    'video/webm',
    'video/x-matroska',
    'application/xml',
    'text/html',
    'application/vnd.sqlite3',
    'application/vnd.openxmlformats-officedocument.presentationml.presentation'
  ));

ALTER TABLE review_source_version
  DROP CONSTRAINT IF EXISTS review_source_version_media_type_check;
ALTER TABLE review_source_version
  ADD CONSTRAINT review_source_version_media_type_check
  CHECK (media_type IN (
    'application/pdf',
    'text/plain',
    'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
    'image/jpeg',
    'image/png',
    'image/tiff',
    'message/rfc822',
    'text/csv',
    'text/tab-separated-values',
    'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    'audio/wav',
    'audio/mpeg',
    'audio/mp4',
    'audio/ogg',
    'video/mp4',
    'video/quicktime',
    'video/webm',
    'video/x-matroska',
    'application/xml',
    'text/html',
    'application/vnd.sqlite3',
    'application/vnd.openxmlformats-officedocument.presentationml.presentation'
  ));

INSERT INTO review_schema_migration(version) VALUES (9) ON CONFLICT DO NOTHING;
COMMIT;
