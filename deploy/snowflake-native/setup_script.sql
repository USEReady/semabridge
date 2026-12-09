-- Snowflake Native App Setup Script (Hybrid Tables + Caller's Rights Service)
CREATE APPLICATION ROLE IF NOT EXISTS app_user;
CREATE OR ALTER VERSIONED SCHEMA core;
GRANT USAGE ON SCHEMA core TO APPLICATION ROLE app_user;

CREATE SCHEMA IF NOT EXISTS app_state;
CREATE HYBRID TABLE IF NOT EXISTS app_state.audit_checkpoint (
  checkpoint_id VARCHAR(64) PRIMARY KEY,
  model_hash VARCHAR(64),
  updated_at TIMESTAMP_TZ DEFAULT CURRENT_TIMESTAMP()
);

CREATE OR REPLACE PROCEDURE core.register_reference(ref_name STRING, operation STRING, ref_or_alias STRING)
RETURNS STRING
LANGUAGE SQL
AS $$
BEGIN
  CASE (operation)
    WHEN 'ADD' THEN SELECT SYSTEM$SET_REFERENCE(:ref_name, :ref_or_alias);
    WHEN 'REMOVE' THEN SELECT SYSTEM$REMOVE_REFERENCE(:ref_name, :ref_or_alias);
    WHEN 'CLEAR' THEN SELECT SYSTEM$REMOVE_ALL_REFERENCES(:ref_name);
  END CASE;
  RETURN 'OK';
END;
$$;
GRANT USAGE ON PROCEDURE core.register_reference(STRING, STRING, STRING) TO APPLICATION ROLE app_user;

CREATE OR REPLACE PROCEDURE core.start_app()
RETURNS STRING
LANGUAGE SQL
AS $$
DECLARE
  -- Fernet key = URL-safe base64 of 32 random bytes; created once and kept across restarts/upgrades.
  vault_key STRING DEFAULT REPLACE(REPLACE(BASE64_ENCODE(SHA2_BINARY(UUID_STRING() || UUID_STRING() || UUID_STRING(), 256)), '+', '-'), '/', '_');
BEGIN
  EXECUTE IMMEDIATE 'CREATE SECRET IF NOT EXISTS app_state.vault_key TYPE = GENERIC_STRING SECRET_STRING = ''' || :vault_key || '''';
  CREATE COMPUTE POOL IF NOT EXISTS semabridge_pool
    MIN_NODES = 1 MAX_NODES = 1 INSTANCE_FAMILY = CPU_X64_XS AUTO_RESUME = TRUE;
  CREATE SERVICE IF NOT EXISTS core.semabridge
    IN COMPUTE POOL semabridge_pool
    FROM SPECIFICATION_FILE = 'service.yaml';
  GRANT USAGE ON SERVICE core.semabridge TO APPLICATION ROLE app_user;
  GRANT SERVICE ROLE core.semabridge!ALL_ENDPOINTS_USAGE TO APPLICATION ROLE app_user;
  RETURN 'SemaBridge Native App started';
END;
$$;
GRANT USAGE ON PROCEDURE core.start_app() TO APPLICATION ROLE app_user;

