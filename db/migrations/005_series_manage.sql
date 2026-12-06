-- 005: the private chart address of a machine also manages that machine's results.
-- The API asks this function which stored management hash a chart secret stands for, for one result. It answers only
-- when that result belongs to that chart; otherwise it returns NULL and the request is treated as an ordinary token.
-- Rollback: db/rollback/005_series_manage.down.sql

CREATE FUNCTION ovb_owner_hash(p_sid uuid, p_series text) RETURNS text
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
  SELECT management_token_hash FROM submissions WHERE id = p_sid AND series_hash = p_series;
$$;

ALTER FUNCTION ovb_owner_hash(uuid,text) OWNER TO ovb_owner;
REVOKE ALL ON FUNCTION ovb_owner_hash(uuid,text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ovb_owner_hash(uuid,text) TO ovb_api;
