-- Reverses 006_one_per_machine.sql. Run as the database superuser, with the API stopped or already rolled back:
--   psql --single-transaction -v ON_ERROR_STOP=1 -f db/rollback/006_one_per_machine.down.sql
-- LOSES nothing stored. A view cannot drop columns in place, so it is recreated as 002 defined it.
DROP VIEW public_results;
CREATE VIEW public_results AS
  SELECT p.id,p.sanitized_data,p.published_at FROM publications p JOIN submissions s ON s.id=p.submission_id
  WHERE s.visibility='public' AND p.withdrawn_at IS NULL
    AND (SELECT c.decision FROM consents c WHERE c.submission_id=s.id AND c.purpose='publication' ORDER BY c.seq DESC LIMIT 1) IS TRUE;
ALTER VIEW public_results OWNER TO ovb_owner;
GRANT SELECT ON public_results TO ovb_api;
DELETE FROM schema_migrations WHERE version = '006_one_per_machine';
