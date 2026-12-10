-- 006: rankings count a tracked machine once.
--  * machine: results uploaded with the same chart secret share a key; any other result is its own key. It is a hash of
--    the stored series hash, never the hash itself, so the API role cannot use it to read or manage a chart.
--  * uploaded_at: the newest upload represents the machine, so publishing an older run later changes nothing.
-- Both are used inside queries only and never returned. Columns are appended, so existing readers are unaffected.
-- Rollback: db/rollback/006_one_per_machine.down.sql

CREATE OR REPLACE VIEW public_results AS
  SELECT p.id,p.sanitized_data,p.published_at,
         coalesce(encode(sha256(convert_to('machine:' || s.series_hash,'UTF8')),'hex'), p.id::text) AS machine,
         s.created_at AS uploaded_at
  FROM publications p JOIN submissions s ON s.id=p.submission_id
  WHERE s.visibility='public' AND p.withdrawn_at IS NULL
    AND (SELECT c.decision FROM consents c WHERE c.submission_id=s.id AND c.purpose='publication' ORDER BY c.seq DESC LIMIT 1) IS TRUE;
