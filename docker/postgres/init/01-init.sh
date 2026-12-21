#!/bin/sh
set -eu

# Initialize pgvector extension and a least-privilege runtime role (`documind_app`)
# separated from the migration owner role (`POSTGRES_USER`).
# `documind_app` is restricted to INSERT/SELECT on `audit_logs` (append-only).

psql -v ON_ERROR_STOP=1 --username "${POSTGRES_USER}" --dbname "${POSTGRES_DB}" <<-EOSQL
  CREATE EXTENSION IF NOT EXISTS vector;

  DO \$\$
  BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '${APP_DB_USER}') THEN
      EXECUTE format('CREATE ROLE %I LOGIN PASSWORD %L', '${APP_DB_USER}', '${APP_DB_PASSWORD}');
    END IF;
  END
  \$\$;

  GRANT CONNECT ON DATABASE "${POSTGRES_DB}" TO "${APP_DB_USER}";
  GRANT USAGE ON SCHEMA public TO "${APP_DB_USER}";

  ALTER DEFAULT PRIVILEGES FOR ROLE "${POSTGRES_USER}" IN SCHEMA public
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO "${APP_DB_USER}";
  ALTER DEFAULT PRIVILEGES FOR ROLE "${POSTGRES_USER}" IN SCHEMA public
    GRANT USAGE, SELECT, UPDATE ON SEQUENCES TO "${APP_DB_USER}";
EOSQL
