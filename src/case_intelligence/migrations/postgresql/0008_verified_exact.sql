BEGIN;
CREATE EXTENSION IF NOT EXISTS pg_trgm WITH SCHEMA public;

-- Derived data only. Removal of a matter retires its postings and cursor keys.
CREATE TABLE IF NOT EXISTS review_exact_meta (
  matter_id text PRIMARY KEY REFERENCES review_matter(matter_id) ON DELETE CASCADE,
  generation bigint NOT NULL DEFAULT 0,
  population bigint NOT NULL DEFAULT 0 CHECK (population >= 0),
  eligible bigint NOT NULL DEFAULT 0 CHECK (eligible BETWEEN 0 AND population),
  cursor_key bytea NOT NULL
);
CREATE TABLE IF NOT EXISTS review_exact_doc (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  matter_id text NOT NULL REFERENCES review_exact_meta(matter_id) ON DELETE CASCADE,
  document_id text COLLATE "C" NOT NULL,
  version text NOT NULL,
  digest text NOT NULL,
  address text NOT NULL,
  state text NOT NULL,
  body text COLLATE "C" NOT NULL,
  positions bytea NOT NULL,
  seal text NOT NULL,
  UNIQUE(matter_id, document_id)
);
CREATE INDEX IF NOT EXISTS review_exact_gaps ON review_exact_doc(matter_id, document_id)
  WHERE state <> 'ready';
CREATE INDEX IF NOT EXISTS review_exact_grams ON review_exact_doc USING gin(body gin_trgm_ops);
CREATE TABLE IF NOT EXISTS review_exact_field (
  doc bigint NOT NULL REFERENCES review_exact_doc(id) ON DELETE CASCADE,
  name text NOT NULL,
  value_hash text NOT NULL,
  prefix_hash text NOT NULL,
  ordinal text COLLATE "C" NOT NULL,
  PRIMARY KEY(doc, name, value_hash)
);
CREATE INDEX IF NOT EXISTS review_exact_values ON review_exact_field(name, value_hash, doc);
CREATE INDEX IF NOT EXISTS review_exact_bounds ON review_exact_field(name, prefix_hash, ordinal, doc);
CREATE INDEX IF NOT EXISTS review_exact_intervals ON review_exact_field(doc) WHERE ordinal='interval';

-- Serialize changes to the projection without a connection-wide lock.
-- Both functions run with the caller's rights and inside its transaction.
CREATE FUNCTION review_exact_lock(p_matter text, p_nonce bytea)
RETURNS void LANGUAGE plpgsql SECURITY INVOKER AS $$
BEGIN
  INSERT INTO review_matter(matter_id,display_name) VALUES (p_matter,p_matter)
    ON CONFLICT (matter_id) DO NOTHING;
  INSERT INTO review_exact_meta(matter_id,cursor_key) VALUES (p_matter,p_nonce)
    ON CONFLICT (matter_id) DO NOTHING;
  PERFORM 1 FROM review_exact_meta WHERE matter_id=p_matter FOR UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'Exact search projection retired during update';
  END IF;
END;
$$;

CREATE FUNCTION review_exact_apply(
  p_matter text, p_document text, p_nonce bytea, p_remove boolean, p_force boolean,
  p_version text, p_digest text, p_address text, p_state text, p_body text,
  p_positions bytea, p_seal text, p_fields jsonb
) RETURNS boolean LANGUAGE plpgsql SECURITY INVOKER AS $$
DECLARE
  prior_id bigint;
  prior_address text;
  prior_state text;
  replacement_id bigint;
BEGIN
  IF p_remove THEN
    PERFORM 1 FROM review_exact_meta WHERE matter_id=p_matter FOR UPDATE;
    IF NOT FOUND THEN RETURN false; END IF;
  ELSE
    PERFORM review_exact_lock(p_matter, p_nonce);
  END IF;
  SELECT id,address,state INTO prior_id,prior_address,prior_state
    FROM review_exact_doc WHERE matter_id=p_matter AND document_id=p_document;
  IF p_remove AND prior_id IS NULL THEN RETURN false; END IF;
  IF NOT p_remove AND NOT p_force AND prior_address=p_address AND prior_state=p_state THEN
    RETURN false;
  END IF;
  IF prior_id IS NOT NULL THEN
    DELETE FROM review_exact_doc WHERE id=prior_id;
  END IF;
  IF NOT p_remove THEN
    INSERT INTO review_exact_doc(matter_id,document_id,version,digest,address,state,body,positions,seal)
      VALUES (p_matter,p_document,p_version,p_digest,p_address,p_state,p_body,p_positions,p_seal)
      RETURNING id INTO replacement_id;
    INSERT INTO review_exact_field(doc,name,value_hash,prefix_hash,ordinal)
      SELECT replacement_id, item->>0, item->>1, item->>2, item->>3
        FROM jsonb_array_elements(p_fields) AS fields(item);
  END IF;
  UPDATE review_exact_meta SET generation=generation+1,
    population=population + CASE WHEN p_remove THEN -1 WHEN prior_id IS NULL THEN 1 ELSE 0 END,
    eligible=eligible + CASE WHEN NOT p_remove AND p_state='ready' THEN 1 ELSE 0 END
                      - CASE WHEN prior_state='ready' THEN 1 ELSE 0 END
    WHERE matter_id=p_matter;
  RETURN true;
END;
$$;

INSERT INTO review_schema_migration(version) VALUES (8) ON CONFLICT DO NOTHING;
COMMIT;
