-- 004: the owner's long-term view and the operator's own results.
--  * series: an optional client-held secret groups one machine's uploads; only its SHA-256 is stored. The holder can
--    read those results (private ones too) to draw a chart over time. Nothing ties a series to a person or an address.
--  * operator_owned: the operator marks a result as their own, which is the only case where the operator may publish.
-- Rollback: db/rollback/004_series.down.sql

ALTER TABLE submissions ADD COLUMN series_hash text CHECK (series_hash IS NULL OR series_hash ~ '^[0-9a-f]{64}$');
ALTER TABLE submissions ADD COLUMN operator_owned boolean NOT NULL DEFAULT false;
CREATE INDEX submissions_series_idx ON submissions(series_hash, created_at DESC) WHERE series_hash IS NOT NULL;

DROP FUNCTION ovb_create_submission(text,jsonb,text);
CREATE FUNCTION ovb_create_submission(p_hash text, p_result jsonb, p_policy text, p_series text DEFAULT NULL) RETURNS uuid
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
  INSERT INTO submissions(run_id,management_token_hash,series_hash) VALUES(v_run,p_hash,p_series) RETURNING id INTO v_sid;
  INSERT INTO consents(submission_id,purpose,decision,policy_version) VALUES(v_sid,'upload',true,p_policy);
  INSERT INTO audit_events(action,subject_id) VALUES('upload',v_sid);
  RETURN v_sid;
END $$;

-- At most the 120 newest results of one series, oldest first. A wrong or unknown secret is "not found".
CREATE FUNCTION ovb_series(p_hash text) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE v jsonb;
BEGIN
  SELECT coalesce(jsonb_agg(to_jsonb(i) ORDER BY i.created_at), '[]'::jsonb) INTO v FROM (
    SELECT s.id, s.created_at, s.visibility, r.system_info->>'profile' AS profile,
           r.system_info->>'provider' AS provider, r.system_info->>'region' AS region,
           (SELECT coalesce(jsonb_object_agg(m.k, jsonb_build_object('method',m.val->>'method','values',m.val->'values')), '{}'::jsonb)
              FROM jsonb_each(coalesce(r.system_info->'metrics','{}'::jsonb)) m(k,val) WHERE m.val->>'status'='ok') AS metrics
    FROM submissions s JOIN benchmark_runs r ON r.id=s.run_id
    WHERE s.series_hash=p_hash ORDER BY s.created_at DESC LIMIT 120) i;
  IF v = '[]'::jsonb THEN RAISE EXCEPTION 'not found' USING ERRCODE='OV404'; END IF;
  RETURN v;
END $$;

CREATE OR REPLACE FUNCTION ovb_admin_list(p_hash text, p_state text, p_q text, p_limit integer, p_offset integer) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE v_like text := '%' || replace(replace(replace(p_q,'\','\\'),'%','\%'),'_','\_') || '%';
BEGIN
  PERFORM ovb_admin_check(p_hash);
  RETURN (WITH base AS (
      SELECT s.id, s.created_at, s.visibility, s.held, s.operator_owned AS mine, r.system_info AS res,
        (SELECT p.id FROM publications p WHERE p.submission_id=s.id AND p.withdrawn_at IS NULL) AS public_id
      FROM submissions s JOIN benchmark_runs r ON r.id=s.run_id
      WHERE (p_state='all' OR (p_state='published' AND s.visibility='public') OR (p_state='private' AND s.visibility='private')
             OR (p_state='held' AND s.held))
        AND (p_q='' OR (coalesce(r.system_info->>'provider','')||' '||coalesce(r.system_info->>'region','')||' '||
                        coalesce(r.system_info->'system'->>'cpu_model','')) ILIKE v_like))
    SELECT jsonb_build_object('total',(SELECT count(*) FROM base),
      'items',coalesce((SELECT jsonb_agg(to_jsonb(i) ORDER BY i.created_at DESC) FROM (
        SELECT b.id, b.created_at, b.visibility, b.held, b.public_id,
          b.mine, b.res->>'profile' AS profile, b.res->>'provider' AS provider, b.res->>'region' AS region,
          b.res->'system'->>'vcpu_count' AS vcpu_count, b.res->'system'->>'cpu_model' AS cpu_model,
          (SELECT count(*) FROM jsonb_each(coalesce(b.res->'metrics','{}'::jsonb)) m WHERE m.value->>'status'='ok') AS measurements,
          (SELECT c.decision FROM consents c WHERE c.submission_id=b.id AND c.purpose='publication' ORDER BY c.seq DESC LIMIT 1) AS publication_consent,
          (SELECT c.decision FROM consents c WHERE c.submission_id=b.id AND c.purpose='email' ORDER BY c.seq DESC LIMIT 1) AS email_consent,
          coalesce((SELECT jsonb_agg(e.state ORDER BY e.created_at) FROM email_deliveries e WHERE e.submission_id=b.id AND e.kind='report'),'[]'::jsonb) AS report_emails
        FROM base b ORDER BY b.created_at DESC LIMIT p_limit OFFSET p_offset) i),'[]'::jsonb)));
END $$;

CREATE OR REPLACE FUNCTION ovb_admin_get(p_hash text, p_sid uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE v jsonb;
BEGIN
  PERFORM ovb_admin_check(p_hash);
  SELECT jsonb_build_object('id',s.id,'created_at',s.created_at,'visibility',s.visibility,'held',s.held,'mine',s.operator_owned,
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

CREATE FUNCTION ovb_admin_set_mine(p_hash text, p_sid uuid, p_mine boolean) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
  PERFORM ovb_admin_check(p_hash);
  UPDATE submissions SET operator_owned=p_mine WHERE id=p_sid;
  IF NOT FOUND THEN RAISE EXCEPTION 'not found' USING ERRCODE='OV404'; END IF;
  INSERT INTO audit_events(action,subject_id,metadata) VALUES('admin_set_mine',p_sid,jsonb_build_object('mine',p_mine));
END $$;

-- Only for a result the operator marked as their own, and never over a hold. Records the consent as the operator's.
CREATE FUNCTION ovb_admin_publish(p_hash text, p_sid uuid, p_sanitized jsonb, p_policy text) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE v_pub uuid; s submissions;
BEGIN
  PERFORM ovb_admin_check(p_hash);
  SELECT * INTO s FROM submissions WHERE id=p_sid FOR UPDATE;
  IF NOT FOUND OR NOT s.operator_owned THEN RAISE EXCEPTION 'not found' USING ERRCODE='OV404'; END IF;
  IF s.held THEN RAISE EXCEPTION 'publication blocked' USING ERRCODE='OV403'; END IF;
  INSERT INTO consents(submission_id,purpose,decision,policy_version,evidence) VALUES(p_sid,'publication',true,p_policy,'{"actor":"operator-owner"}'::jsonb);
  INSERT INTO publications(submission_id,sanitized_data) VALUES(p_sid,p_sanitized)
    ON CONFLICT(submission_id) DO UPDATE SET sanitized_data=EXCLUDED.sanitized_data, withdrawn_at=NULL, published_at=now()
    RETURNING id INTO v_pub;
  UPDATE submissions SET visibility='public' WHERE id=p_sid;
  INSERT INTO audit_events(action,subject_id) VALUES('admin_publish',p_sid);
  RETURN v_pub;
END $$;

DO $$ DECLARE r record; BEGIN
  FOR r IN SELECT p.oid::regprocedure AS sig FROM pg_proc p WHERE p.pronamespace='public'::regnamespace
           AND p.proname IN ('ovb_series','ovb_create_submission','ovb_admin_set_mine','ovb_admin_publish') LOOP
    EXECUTE format('ALTER FUNCTION %s OWNER TO ovb_owner', r.sig);
    EXECUTE format('REVOKE ALL ON FUNCTION %s FROM PUBLIC', r.sig);
  END LOOP;
END $$;
GRANT EXECUTE ON FUNCTION ovb_create_submission(text,jsonb,text,text), ovb_series(text), ovb_admin_set_mine(text,uuid,boolean),
  ovb_admin_publish(text,uuid,jsonb,text) TO ovb_api;
