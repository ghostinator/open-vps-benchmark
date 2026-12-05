-- Least-privilege roles, audited SECURITY DEFINER access, ordered consent, email queue.
-- Applied by scripts/init-db.sh inside a single transaction. Rollback: db/rollback/002_security.down.sql
-- No role passwords here; init-db.sh enables LOGIN from the private .env.

DO $$ BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname='ovb_owner') THEN CREATE ROLE ovb_owner NOLOGIN; END IF;
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname='ovb_api') THEN CREATE ROLE ovb_api NOLOGIN; END IF;
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname='ovb_worker') THEN CREATE ROLE ovb_worker NOLOGIN; END IF;
  EXECUTE format('REVOKE TEMPORARY ON DATABASE %I FROM PUBLIC', current_database());
END $$;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT USAGE, CREATE ON SCHEMA public TO ovb_owner;
GRANT USAGE ON SCHEMA public TO ovb_api, ovb_worker;

-- Consent order must not depend on transaction start time or random UUIDs.
ALTER TABLE consents ADD COLUMN seq bigint GENERATED ALWAYS AS IDENTITY;
CREATE UNIQUE INDEX consents_latest_idx ON consents(submission_id,purpose,seq DESC);

-- Privacy repair (irreversible): the old delete path orphaned raw results, and the old
-- publication filter copied untrusted nested JSON. Owners must republish.
DELETE FROM benchmark_runs r WHERE NOT EXISTS (SELECT 1 FROM submissions s WHERE s.run_id=r.id);
UPDATE publications SET sanitized_data='{}'::jsonb, withdrawn_at=coalesce(withdrawn_at,now());
UPDATE submissions SET visibility='private' WHERE visibility='public';

CREATE OR REPLACE VIEW public_results AS
  SELECT p.id,p.sanitized_data,p.published_at FROM publications p JOIN submissions s ON s.id=p.submission_id
  WHERE s.visibility='public' AND p.withdrawn_at IS NULL
    AND (SELECT c.decision FROM consents c WHERE c.submission_id=s.id AND c.purpose='publication' ORDER BY c.seq DESC LIMIT 1) IS TRUE;

ALTER TABLE email_deliveries ALTER COLUMN recipient_ciphertext DROP NOT NULL;
ALTER TABLE email_deliveries ADD COLUMN kind text NOT NULL DEFAULT 'report' CHECK(kind IN ('verify','report'));
ALTER TABLE email_deliveries ADD COLUMN recipient_hash text NOT NULL CHECK(recipient_hash ~ '^[0-9a-f]{64}$');
ALTER TABLE email_deliveries ADD COLUMN parent_id uuid REFERENCES email_deliveries(id) ON DELETE CASCADE;
ALTER TABLE email_deliveries ADD COLUMN available_at timestamptz NOT NULL DEFAULT now();
ALTER TABLE email_deliveries DROP CONSTRAINT email_deliveries_state_check;
ALTER TABLE email_deliveries ADD CONSTRAINT email_deliveries_state_check
  CHECK(state IN ('pending_verification','queued','sending','accepted','delivered','failed','unknown','cancelled'));
CREATE TABLE email_suppressions (recipient_hash text PRIMARY KEY CHECK(recipient_hash ~ '^[0-9a-f]{64}$'), reason text NOT NULL CHECK(reason IN ('unsubscribe','bounce','operator')), created_at timestamptz NOT NULL DEFAULT now());
-- Independent of submissions, so deleting a submission cannot reset a recipient's rate limit.
CREATE TABLE email_rate_events (id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, recipient_hash text NOT NULL, submission_id uuid NOT NULL, created_at timestamptz NOT NULL DEFAULT now());
CREATE INDEX email_rate_events_idx ON email_rate_events(created_at,recipient_hash);

-- Internal: lock the submission and check the capability. Missing and wrong token are indistinguishable.
CREATE FUNCTION ovb_auth(p_sid uuid, p_hash text) RETURNS submissions
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE s submissions;
BEGIN
  SELECT * INTO s FROM submissions WHERE id=p_sid AND management_token_hash=p_hash FOR UPDATE;
  IF NOT FOUND THEN RAISE EXCEPTION 'not found' USING ERRCODE='OV404'; END IF;
  RETURN s;
END $$;

CREATE FUNCTION ovb_create_submission(p_hash text, p_result jsonb, p_policy text) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE v_run uuid; v_sid uuid; v_old jsonb;
BEGIN
  -- Retrying with the same client-held token and result is idempotent.
  PERFORM pg_advisory_xact_lock(hashtext(p_hash));
  SELECT s.id, r.system_info INTO v_sid, v_old FROM submissions s JOIN benchmark_runs r ON r.id=s.run_id WHERE s.management_token_hash=p_hash;
  IF FOUND THEN
    IF v_old = p_result THEN RETURN v_sid; END IF;
    RAISE EXCEPTION 'token already used' USING ERRCODE='OV409';
  END IF;
  INSERT INTO benchmark_runs(started_at,completed_at,status,system_info) VALUES(now(),now(),'completed',p_result) RETURNING id INTO v_run;
  INSERT INTO submissions(run_id,management_token_hash) VALUES(v_run,p_hash) RETURNING id INTO v_sid;
  INSERT INTO consents(submission_id,purpose,decision,policy_version) VALUES(v_sid,'upload',true,p_policy);
  INSERT INTO audit_events(action,subject_id) VALUES('upload',v_sid);
  RETURN v_sid;
END $$;

CREATE FUNCTION ovb_get_result(p_sid uuid, p_hash text) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE s submissions;
BEGIN
  s := ovb_auth(p_sid,p_hash);
  RETURN (SELECT system_info FROM benchmark_runs WHERE id=s.run_id);
END $$;

CREATE FUNCTION ovb_get_status(p_sid uuid, p_hash text) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE s submissions;
BEGIN
  s := ovb_auth(p_sid,p_hash);
  RETURN jsonb_build_object('id',s.id,'visibility',s.visibility,'created_at',s.created_at,
    'public_id',(SELECT p.id FROM publications p WHERE p.submission_id=s.id AND p.withdrawn_at IS NULL),
    -- Only the report request is exposed: confirmation-message state would reveal facts about the recipient.
    'emails',coalesce((SELECT jsonb_agg(jsonb_build_object('state',e.state,'requested_at',e.created_at) ORDER BY e.created_at) FROM email_deliveries e WHERE e.submission_id=s.id AND e.kind='report'),'[]'::jsonb));
END $$;

CREATE FUNCTION ovb_publish(p_sid uuid, p_hash text, p_sanitized jsonb, p_policy text) RETURNS uuid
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

CREATE FUNCTION ovb_unpublish(p_sid uuid, p_hash text, p_policy text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
  PERFORM ovb_auth(p_sid,p_hash);
  INSERT INTO consents(submission_id,purpose,decision,policy_version) VALUES(p_sid,'publication',false,p_policy);
  UPDATE submissions SET visibility='private' WHERE id=p_sid;
  UPDATE publications SET sanitized_data='{}'::jsonb, withdrawn_at=now() WHERE submission_id=p_sid;
  INSERT INTO audit_events(action,subject_id) VALUES('unpublish',p_sid);
END $$;

-- Deleting the run cascades to submission, consents, publication, email rows and verification records.
CREATE FUNCTION ovb_delete(p_sid uuid, p_hash text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE s submissions;
BEGIN
  s := ovb_auth(p_sid,p_hash);
  DELETE FROM benchmark_runs WHERE id=s.run_id;
  DELETE FROM email_rate_events WHERE submission_id=p_sid AND created_at < now()-interval '24 hours';
  INSERT INTO audit_events(action,subject_id) VALUES('delete',p_sid);
END $$;

CREATE FUNCTION ovb_request_email(p_sid uuid, p_hash text, p_report uuid, p_cipher bytea, p_rhash text, p_policy text, p_daily_cap integer) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE v_drop boolean;
BEGIN
  PERFORM ovb_auth(p_sid,p_hash);
  PERFORM pg_advisory_xact_lock(hashtext('ovb_email'));  -- ponytail: one global lock; per-recipient if volume demands
  IF (SELECT count(*) FROM email_rate_events WHERE submission_id=p_sid AND created_at>now()-interval '24 hours')>=3
     OR (SELECT count(*) FROM email_rate_events WHERE created_at>now()-interval '24 hours')>=p_daily_cap THEN
    RAISE EXCEPTION 'email rate limit' USING ERRCODE='OV429';
  END IF;
  INSERT INTO consents(submission_id,purpose,decision,policy_version) VALUES(p_sid,'email',true,p_policy);
  -- Suppressed or over-limit recipients look identical to the caller: the request is recorded and counted,
  -- but no address is stored and no message is queued.
  v_drop := EXISTS (SELECT 1 FROM email_suppressions WHERE recipient_hash=p_rhash)
    OR (SELECT count(*) FROM email_rate_events WHERE recipient_hash=p_rhash AND created_at>now()-interval '24 hours')>=3;
  INSERT INTO email_rate_events(recipient_hash,submission_id) VALUES(p_rhash,p_sid);
  INSERT INTO email_deliveries(id,submission_id,recipient_ciphertext,recipient_hash,kind,state)
    VALUES(p_report,p_sid,CASE WHEN v_drop THEN NULL ELSE p_cipher END,p_rhash,'report','pending_verification');
  IF NOT v_drop THEN
    INSERT INTO email_deliveries(submission_id,recipient_ciphertext,recipient_hash,kind,state,parent_id) VALUES(p_sid,p_cipher,p_rhash,'verify','queued',p_report);
  END IF;
  INSERT INTO audit_events(action,subject_id) VALUES('email_request',p_sid);
END $$;

CREATE FUNCTION ovb_withdraw_email(p_sid uuid, p_hash text, p_policy text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
  PERFORM ovb_auth(p_sid,p_hash);
  INSERT INTO consents(submission_id,purpose,decision,policy_version) VALUES(p_sid,'email',false,p_policy);
  UPDATE email_deliveries SET state='cancelled', recipient_ciphertext=NULL, updated_at=now() WHERE submission_id=p_sid AND state IN ('pending_verification','queued');
  INSERT INTO audit_events(action,subject_id) VALUES('email_withdraw',p_sid);
END $$;

-- The API verifies the HMAC link token before calling this.
CREATE FUNCTION ovb_verify_email(p_report uuid) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE v_sid uuid;
BEGIN
  UPDATE email_deliveries e SET state='queued', updated_at=now(), available_at=now()
    WHERE e.id=p_report AND e.kind='report' AND e.state='pending_verification' AND e.created_at>now()-interval '24 hours'
      AND (SELECT c.decision FROM consents c WHERE c.submission_id=e.submission_id AND c.purpose='email' ORDER BY c.seq DESC LIMIT 1) IS TRUE
    RETURNING e.submission_id INTO v_sid;
  IF NOT FOUND THEN RETURN false; END IF;
  UPDATE email_deliveries SET state='cancelled', recipient_ciphertext=NULL, updated_at=now() WHERE parent_id=p_report AND state='queued';
  INSERT INTO audit_events(action,subject_id) VALUES('email_verified',v_sid);
  RETURN true;
END $$;

CREATE FUNCTION ovb_suppress(p_rhash text, p_reason text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
  INSERT INTO email_suppressions(recipient_hash,reason) VALUES(p_rhash,p_reason) ON CONFLICT DO NOTHING;
  UPDATE email_deliveries SET state='cancelled', recipient_ciphertext=NULL, updated_at=now() WHERE recipient_hash=p_rhash AND state IN ('pending_verification','queued');
END $$;

-- Signature-verified Postal events. State only moves forward; a bounce may follow delivery.
CREATE FUNCTION ovb_delivery_event(p_id uuid, p_event text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE v_hash text;
BEGIN
  IF p_event='delivered' THEN
    UPDATE email_deliveries SET state='delivered', recipient_ciphertext=NULL, updated_at=now()
      WHERE id=p_id AND state IN ('sending','accepted','unknown');
  ELSIF p_event IN ('failed','bounced') THEN
    UPDATE email_deliveries SET state='failed', recipient_ciphertext=NULL, updated_at=now() WHERE id=p_id AND state IN ('sending','accepted','unknown','delivered') RETURNING recipient_hash INTO v_hash;
    IF p_event='bounced' AND v_hash IS NOT NULL THEN PERFORM ovb_suppress(v_hash,'bounce'); END IF;
  ELSE
    RAISE EXCEPTION 'unknown event' USING ERRCODE='22023';
  END IF;
END $$;

-- Worker: claim one job. The caller MUST commit before contacting Postal.
CREATE FUNCTION ovb_claim_email() RETURNS TABLE(delivery_id uuid, kind text, report_id uuid, recipient_hash text, recipient_ciphertext bytea, result jsonb, public_id uuid)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
#variable_conflict use_column
DECLARE e email_deliveries;
BEGIN
  -- A worker that died mid-send leaves an ambiguous outcome: never resend automatically.
  UPDATE email_deliveries SET state='unknown', recipient_ciphertext=NULL, updated_at=now() WHERE state='sending' AND updated_at<now()-interval '10 minutes';
  LOOP
    SELECT * INTO e FROM email_deliveries d WHERE d.state='queued' AND d.available_at<=now() ORDER BY d.available_at LIMIT 1 FOR UPDATE SKIP LOCKED;
    IF NOT FOUND THEN RETURN; END IF;
    IF e.recipient_ciphertext IS NULL
       OR EXISTS (SELECT 1 FROM email_suppressions x WHERE x.recipient_hash=e.recipient_hash)
       OR (SELECT c.decision FROM consents c WHERE c.submission_id=e.submission_id AND c.purpose='email' ORDER BY c.seq DESC LIMIT 1) IS NOT TRUE THEN
      UPDATE email_deliveries SET state='cancelled', recipient_ciphertext=NULL, updated_at=now() WHERE id=e.id;
      CONTINUE;
    END IF;
    UPDATE email_deliveries SET state='sending', attempt_count=attempt_count+1, updated_at=now() WHERE id=e.id;
    RETURN QUERY SELECT e.id, e.kind, coalesce(e.parent_id,e.id), e.recipient_hash, e.recipient_ciphertext, r.system_info,
        (SELECT v.id FROM public_results v JOIN publications p ON p.id=v.id WHERE p.submission_id=s.id)
      FROM submissions s JOIN benchmark_runs r ON r.id=s.run_id WHERE s.id=e.submission_id;
    RETURN;
  END LOOP;
END $$;

-- p_outcome 'retry' is only for failures that prove Postal never received the message.
CREATE FUNCTION ovb_finish_email(p_id uuid, p_outcome text, p_message_id text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
  IF p_outcome NOT IN ('accepted','failed','unknown','retry') THEN RAISE EXCEPTION 'bad outcome' USING ERRCODE='22023'; END IF;
  UPDATE email_deliveries SET
    state=CASE WHEN p_outcome<>'retry' THEN p_outcome WHEN attempt_count<5 THEN 'queued' ELSE 'failed' END,
    recipient_ciphertext=CASE WHEN p_outcome='retry' AND attempt_count<5 THEN recipient_ciphertext ELSE NULL END,
    available_at=now()+attempt_count*interval '5 minutes',
    postal_message_id=coalesce(p_message_id,postal_message_id), updated_at=now()
  WHERE id=p_id AND state='sending';
END $$;

-- Retention. Run daily (scripts/purge.sh) or by the worker.
CREATE FUNCTION ovb_purge() RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
  UPDATE email_deliveries SET state='cancelled', recipient_ciphertext=NULL, updated_at=now()
    WHERE (state='pending_verification' AND created_at<now()-interval '24 hours') OR (state='queued' AND created_at<now()-interval '7 days');
  UPDATE email_deliveries SET recipient_ciphertext=NULL WHERE state NOT IN ('pending_verification','queued','sending') AND recipient_ciphertext IS NOT NULL;
  DELETE FROM email_deliveries WHERE state NOT IN ('pending_verification','queued','sending') AND updated_at<now()-interval '90 days';
  DELETE FROM email_rate_events WHERE created_at<now()-interval '48 hours';
  DELETE FROM audit_events WHERE created_at<now()-interval '365 days';
END $$;

-- Ownership and grants: login roles get functions and the filtered view only, never tables.
DO $$ DECLARE r record; BEGIN
  FOR r IN SELECT c.relname, c.relkind FROM pg_class c WHERE c.relnamespace='public'::regnamespace AND c.relkind IN ('r','v') LOOP
    EXECUTE format('ALTER %s public.%I OWNER TO ovb_owner', CASE r.relkind WHEN 'v' THEN 'VIEW' ELSE 'TABLE' END, r.relname);
  END LOOP;
  FOR r IN SELECT p.oid::regprocedure AS sig FROM pg_proc p WHERE p.pronamespace='public'::regnamespace AND p.proname LIKE 'ovb\_%' LOOP
    EXECUTE format('ALTER FUNCTION %s OWNER TO ovb_owner', r.sig);
    EXECUTE format('REVOKE ALL ON FUNCTION %s FROM PUBLIC', r.sig);
  END LOOP;
END $$;
GRANT SELECT ON public_results TO ovb_api;
GRANT EXECUTE ON FUNCTION ovb_create_submission(text,jsonb,text), ovb_get_result(uuid,text), ovb_get_status(uuid,text),
  ovb_publish(uuid,text,jsonb,text), ovb_unpublish(uuid,text,text), ovb_delete(uuid,text),
  ovb_request_email(uuid,text,uuid,bytea,text,text,integer), ovb_withdraw_email(uuid,text,text),
  ovb_verify_email(uuid), ovb_suppress(text,text), ovb_delivery_event(uuid,text) TO ovb_api;
GRANT EXECUTE ON FUNCTION ovb_claim_email(), ovb_finish_email(uuid,text,text), ovb_purge() TO ovb_worker;
