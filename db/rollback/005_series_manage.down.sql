-- Reverses 005_series_manage.sql. Run as the database superuser:
--   psql --single-transaction -v ON_ERROR_STOP=1 -f db/rollback/005_series_manage.down.sql
-- LOSES nothing stored: chart addresses go back to read-only. Run it with the API stopped or already rolled back.
DROP FUNCTION ovb_owner_hash(uuid,text);
DELETE FROM schema_migrations WHERE version = '005_series_manage';
