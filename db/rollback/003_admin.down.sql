-- Reverses 003_admin.sql. Run as the database superuser, with the API and worker stopped:
--   psql --single-transaction -v ON_ERROR_STOP=1 -f db/rollback/003_admin.down.sql
-- LOSES: the admin token hash and the "held" flags (held results become publishable by their owners again).
-- Audit events written by admin actions stay.
DROP FUNCTION ovb_admin_emails(text,integer), ovb_admin_audit(text,integer), ovb_admin_delete(text,uuid), ovb_admin_release(text,uuid),
  ovb_admin_takedown(text,uuid,boolean), ovb_admin_get(text,uuid), ovb_admin_list(text,text,text,integer,integer),
  ovb_admin_overview(text), ovb_admin_set_token(text), ovb_admin_check(text);
DROP TABLE admin_credentials;
ALTER TABLE submissions DROP COLUMN held;
CREATE OR REPLACE FUNCTION ovb_publish(p_sid uuid, p_hash text, p_sanitized jsonb, p_policy text) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE v_pub uuid;
BEGIN
  PERFORM ovb_auth(p_sid,p_hash);
  INSERT INTO consents(submission_id,purpose,decision,policy_version) VALUES(p_sid,'publication',true,p_policy);
  INSERT INTO publications(submission_id,sanitized_data) VALUES(p_sid,p_sanitized)
    ON CONFLICT(submission_id) DO UPDATE SET sanitized_data=EXCLUDED.sanitized_data, withdrawn_at=NULL, published_at=now()
    RETURNING id INTO v_pub;
  UPDATE submissions SET visibility='public' WHERE id=p_sid;
  INSERT INTO audit_events(action,subject_id) VALUES('publish',p_sid);
  RETURN v_pub;
END $$;
DELETE FROM schema_migrations WHERE version='003_admin';
