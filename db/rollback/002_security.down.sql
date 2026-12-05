-- Reverses 002_security.sql. Run as the database superuser, with the API and worker stopped:
--   psql --single-transaction -v ON_ERROR_STOP=1 -f db/rollback/002_security.down.sql
-- NOT restored: orphaned runs deleted and publications withdrawn by the privacy repair.
-- LOSES: all email deliveries, suppressions (export first) and rate-limit events.
DROP FUNCTION ovb_claim_email(), ovb_finish_email(uuid,text,text), ovb_purge(), ovb_delivery_event(uuid,text),
  ovb_suppress(text,text), ovb_verify_email(uuid), ovb_withdraw_email(uuid,text,text),
  ovb_request_email(uuid,text,uuid,bytea,text,text,integer), ovb_delete(uuid,text), ovb_unpublish(uuid,text,text),
  ovb_publish(uuid,text,jsonb,text), ovb_get_status(uuid,text), ovb_get_result(uuid,text),
  ovb_create_submission(text,jsonb,text), ovb_auth(uuid,text);

DROP TABLE email_rate_events, email_suppressions;
DELETE FROM email_deliveries;
ALTER TABLE email_deliveries DROP COLUMN kind, DROP COLUMN recipient_hash, DROP COLUMN parent_id, DROP COLUMN available_at;
ALTER TABLE email_deliveries ALTER COLUMN recipient_ciphertext SET NOT NULL;
ALTER TABLE email_deliveries DROP CONSTRAINT email_deliveries_state_check;
ALTER TABLE email_deliveries ADD CONSTRAINT email_deliveries_state_check CHECK(state IN ('queued','sending','accepted','failed','unknown'));

CREATE OR REPLACE VIEW public_results AS SELECT p.id,p.sanitized_data,p.published_at FROM publications p JOIN submissions s ON s.id=p.submission_id WHERE s.visibility='public' AND p.withdrawn_at IS NULL AND EXISTS (SELECT 1 FROM consents c WHERE c.submission_id=s.id AND c.purpose='publication' AND c.decision=true AND NOT EXISTS (SELECT 1 FROM consents newer WHERE newer.submission_id=c.submission_id AND newer.purpose=c.purpose AND (newer.recorded_at,newer.id)>(c.recorded_at,c.id)));
DROP INDEX consents_latest_idx;
ALTER TABLE consents DROP COLUMN seq;

REASSIGN OWNED BY ovb_owner TO CURRENT_USER;
DROP OWNED BY ovb_owner, ovb_api, ovb_worker;
DO $$ BEGIN EXECUTE format('GRANT TEMPORARY ON DATABASE %I TO PUBLIC', current_database()); END $$;
DELETE FROM schema_migrations WHERE version='002_security';
-- Roles are cluster-wide; drop them only if no other database uses them:
-- DROP ROLE ovb_owner, ovb_api, ovb_worker;
