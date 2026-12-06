-- Operator administration: a hashed operator token, a moderation hold, and audited functions to list, read, take down
-- and delete submissions. Applied by scripts/init-db.sh in one transaction. Rollback: db/rollback/003_admin.down.sql
-- No token is created here. scripts/set-admin-token.sh stores the SHA-256 of one the operator generated; until then
-- every admin function answers "not found", exactly like a wrong token.

CREATE TABLE admin_credentials (id boolean PRIMARY KEY DEFAULT true CHECK (id),
  token_hash text NOT NULL CHECK (token_hash ~ '^[0-9a-f]{64}$'), set_at timestamptz NOT NULL DEFAULT now());
-- Set by an operator take-down: the owner can no longer publish this result until the hold is released.
ALTER TABLE submissions ADD COLUMN held boolean NOT NULL DEFAULT false;

CREATE FUNCTION ovb_admin_check(p_hash text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM admin_credentials WHERE token_hash = p_hash) THEN
    RAISE EXCEPTION 'not found' USING ERRCODE='OV404';
  END IF;
END $$;

-- Not granted to the API: only the database superuser (scripts/set-admin-token.sh) can set or rotate the token.
CREATE FUNCTION ovb_admin_set_token(p_hash text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
  INSERT INTO admin_credentials(token_hash) VALUES(p_hash)
    ON CONFLICT (id) DO UPDATE SET token_hash=EXCLUDED.token_hash, set_at=now();
  INSERT INTO audit_events(action) VALUES('admin_token_set');
END $$;

CREATE FUNCTION ovb_admin_overview(p_hash text) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
  PERFORM ovb_admin_check(p_hash);
  RETURN jsonb_build_object(
    'submissions',(SELECT count(*) FROM submissions),
    'published',(SELECT count(*) FROM public_results),
    'held',(SELECT count(*) FROM submissions WHERE held),
    'uploaded_24h',(SELECT count(*) FROM submissions WHERE created_at>now()-interval '24 hours'),
    'email',(SELECT coalesce(jsonb_object_agg(state,n),'{}'::jsonb) FROM (SELECT state,count(*) n FROM email_deliveries GROUP BY state) x),
    'suppressed_recipients',(SELECT count(*) FROM email_suppressions));
END $$;

-- p_state: all | published | private | held. p_q matches provider, region and CPU model (text, not a pattern).
CREATE FUNCTION ovb_admin_list(p_hash text, p_state text, p_q text, p_limit integer, p_offset integer) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE v_like text := '%' || replace(replace(replace(p_q,'\','\\'),'%','\%'),'_','\_') || '%';
BEGIN
  PERFORM ovb_admin_check(p_hash);
  RETURN (WITH base AS (
      SELECT s.id, s.created_at, s.visibility, s.held, r.system_info AS res,
        (SELECT p.id FROM publications p WHERE p.submission_id=s.id AND p.withdrawn_at IS NULL) AS public_id
      FROM submissions s JOIN benchmark_runs r ON r.id=s.run_id
      WHERE (p_state='all' OR (p_state='published' AND s.visibility='public') OR (p_state='private' AND s.visibility='private')
             OR (p_state='held' AND s.held))
        AND (p_q='' OR (coalesce(r.system_info->>'provider','')||' '||coalesce(r.system_info->>'region','')||' '||
                        coalesce(r.system_info->'system'->>'cpu_model','')) ILIKE v_like))
    SELECT jsonb_build_object('total',(SELECT count(*) FROM base),
      'items',coalesce((SELECT jsonb_agg(to_jsonb(i) ORDER BY i.created_at DESC) FROM (
        SELECT b.id, b.created_at, b.visibility, b.held, b.public_id,
          b.res->>'profile' AS profile, b.res->>'provider' AS provider, b.res->>'region' AS region,
          b.res->'system'->>'vcpu_count' AS vcpu_count, b.res->'system'->>'cpu_model' AS cpu_model,
          (SELECT count(*) FROM jsonb_each(coalesce(b.res->'metrics','{}'::jsonb)) m WHERE m.value->>'status'='ok') AS measurements,
          (SELECT c.decision FROM consents c WHERE c.submission_id=b.id AND c.purpose='publication' ORDER BY c.seq DESC LIMIT 1) AS publication_consent,
          (SELECT c.decision FROM consents c WHERE c.submission_id=b.id AND c.purpose='email' ORDER BY c.seq DESC LIMIT 1) AS email_consent,
          coalesce((SELECT jsonb_agg(e.state ORDER BY e.created_at) FROM email_deliveries e WHERE e.submission_id=b.id AND e.kind='report'),'[]'::jsonb) AS report_emails
        FROM base b ORDER BY b.created_at DESC LIMIT p_limit OFFSET p_offset) i),'[]'::jsonb)));
END $$;

-- The complete stored result and every consent, delivery state (never an address) and event of one submission.
CREATE FUNCTION ovb_admin_get(p_hash text, p_sid uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE v jsonb;
BEGIN
  PERFORM ovb_admin_check(p_hash);
  SELECT jsonb_build_object('id',s.id,'created_at',s.created_at,'visibility',s.visibility,'held',s.held,
      'public_id',(SELECT p.id FROM publications p WHERE p.submission_id=s.id AND p.withdrawn_at IS NULL),
      'result',r.system_info,
      'consents',(SELECT coalesce(jsonb_agg(jsonb_build_object('purpose',c.purpose,'decision',c.decision,'policy_version',c.policy_version,
                    'at',c.recorded_at,'evidence',c.evidence) ORDER BY c.seq),'[]'::jsonb) FROM consents c WHERE c.submission_id=s.id),
      'emails',(SELECT coalesce(jsonb_agg(jsonb_build_object('kind',e.kind,'state',e.state,'attempts',e.attempt_count,
                    'created_at',e.created_at,'updated_at',e.updated_at) ORDER BY e.created_at),'[]'::jsonb) FROM email_deliveries e WHERE e.submission_id=s.id),
      'events',(SELECT coalesce(jsonb_agg(jsonb_build_object('action',a.action,'at',a.created_at,'metadata',a.metadata) ORDER BY a.id),'[]'::jsonb)
                FROM audit_events a WHERE a.subject_id=s.id))
    INTO v FROM submissions s JOIN benchmark_runs r ON r.id=s.run_id WHERE s.id=p_sid;
  IF v IS NULL THEN RAISE EXCEPTION 'not found' USING ERRCODE='OV404'; END IF;
  INSERT INTO audit_events(action,subject_id) VALUES('admin_view',p_sid);
  RETURN v;
END $$;

-- Withdraws a publication without the owner's say-so. Not a consent decision of the owner: it is recorded as the operator's.
-- With p_hold the owner also cannot publish it again until ovb_admin_release.
CREATE FUNCTION ovb_admin_takedown(p_hash text, p_sid uuid, p_hold boolean) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
  PERFORM ovb_admin_check(p_hash);
  PERFORM 1 FROM submissions WHERE id=p_sid FOR UPDATE;
  IF NOT FOUND THEN RAISE EXCEPTION 'not found' USING ERRCODE='OV404'; END IF;
  INSERT INTO consents(submission_id,purpose,decision,policy_version,evidence)
    VALUES(p_sid,'publication',false,'v1','{"actor":"operator"}'::jsonb);
  UPDATE submissions SET visibility='private', held=(held OR p_hold) WHERE id=p_sid;
  UPDATE publications SET sanitized_data='{}'::jsonb, withdrawn_at=coalesce(withdrawn_at,now()) WHERE submission_id=p_sid;
  INSERT INTO audit_events(action,subject_id,metadata) VALUES('admin_takedown',p_sid,jsonb_build_object('hold',p_hold));
END $$;

CREATE FUNCTION ovb_admin_release(p_hash text, p_sid uuid) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
  PERFORM ovb_admin_check(p_hash);
  UPDATE submissions SET held=false WHERE id=p_sid;
  IF NOT FOUND THEN RAISE EXCEPTION 'not found' USING ERRCODE='OV404'; END IF;
  INSERT INTO audit_events(action,subject_id) VALUES('admin_release',p_sid);
END $$;

CREATE FUNCTION ovb_admin_delete(p_hash text, p_sid uuid) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE v_run uuid;
BEGIN
  PERFORM ovb_admin_check(p_hash);
  SELECT run_id INTO v_run FROM submissions WHERE id=p_sid FOR UPDATE;
  IF NOT FOUND THEN RAISE EXCEPTION 'not found' USING ERRCODE='OV404'; END IF;
  DELETE FROM benchmark_runs WHERE id=v_run;
  DELETE FROM email_rate_events WHERE submission_id=p_sid AND created_at < now()-interval '24 hours';
  INSERT INTO audit_events(action,subject_id) VALUES('admin_delete',p_sid);
END $$;

CREATE FUNCTION ovb_admin_audit(p_hash text, p_limit integer) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
  PERFORM ovb_admin_check(p_hash);
  RETURN coalesce((SELECT jsonb_agg(jsonb_build_object('id',a.id,'action',a.action,'subject_id',a.subject_id,'at',a.created_at,'metadata',a.metadata) ORDER BY a.id DESC)
    FROM (SELECT * FROM audit_events ORDER BY id DESC LIMIT p_limit) a),'[]'::jsonb);
END $$;

-- Delivery rows without recipients: state only.
CREATE FUNCTION ovb_admin_emails(p_hash text, p_limit integer) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
  PERFORM ovb_admin_check(p_hash);
  RETURN coalesce((SELECT jsonb_agg(jsonb_build_object('id',e.id,'submission_id',e.submission_id,'kind',e.kind,'state',e.state,
      'attempts',e.attempt_count,'created_at',e.created_at,'updated_at',e.updated_at) ORDER BY e.created_at DESC)
    FROM (SELECT * FROM email_deliveries ORDER BY created_at DESC LIMIT p_limit) e),'[]'::jsonb);
END $$;

-- The owner cannot publish a held result. Same body as 002 plus the check.
CREATE OR REPLACE FUNCTION ovb_publish(p_sid uuid, p_hash text, p_sanitized jsonb, p_policy text) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE v_pub uuid;
BEGIN
  PERFORM ovb_auth(p_sid,p_hash);
  IF (SELECT held FROM submissions WHERE id=p_sid) THEN RAISE EXCEPTION 'publication blocked' USING ERRCODE='OV403'; END IF;
  INSERT INTO consents(submission_id,purpose,decision,policy_version) VALUES(p_sid,'publication',true,p_policy);
  INSERT INTO publications(submission_id,sanitized_data) VALUES(p_sid,p_sanitized)
    ON CONFLICT(submission_id) DO UPDATE SET sanitized_data=EXCLUDED.sanitized_data, withdrawn_at=NULL, published_at=now()
    RETURNING id INTO v_pub;
  UPDATE submissions SET visibility='public' WHERE id=p_sid;
  INSERT INTO audit_events(action,subject_id) VALUES('publish',p_sid);
  RETURN v_pub;
END $$;

-- Ownership and grants as in 002.
ALTER TABLE admin_credentials OWNER TO ovb_owner;
DO $$ DECLARE r record; BEGIN
  FOR r IN SELECT p.oid::regprocedure AS sig FROM pg_proc p WHERE p.pronamespace='public'::regnamespace AND p.proname LIKE 'ovb\_admin\_%' LOOP
    EXECUTE format('ALTER FUNCTION %s OWNER TO ovb_owner', r.sig);
    EXECUTE format('REVOKE ALL ON FUNCTION %s FROM PUBLIC', r.sig);
  END LOOP;
END $$;
GRANT EXECUTE ON FUNCTION ovb_admin_overview(text), ovb_admin_list(text,text,text,integer,integer), ovb_admin_get(text,uuid),
  ovb_admin_takedown(text,uuid,boolean), ovb_admin_release(text,uuid), ovb_admin_delete(text,uuid), ovb_admin_audit(text,integer),
  ovb_admin_emails(text,integer) TO ovb_api;
