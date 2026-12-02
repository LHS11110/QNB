-- Create the QNB roles and databases on an AWS RDS or Aurora PostgreSQL (17+) instance.
--
-- Run once as the RDS master user (from the project root):
--
--   docker run --rm -it -v "$PWD/deploy/rds:/rds:ro" postgres:17 psql \
--     "host=<rds-endpoint>.rds.amazonaws.com port=5432 dbname=postgres user=<master-user> sslmode=verify-full sslrootcert=/rds/global-bundle.pem" \
--     -v qnb_password='<proof journal password>' \
--     -v catalog_password='<categorical database password>' \
--     -f /rds/init.sql
--
-- Use the same passwords in QNB_POSTGRES_DSN and QNB_CATDB_DSN in .env.
-- Safe to re-run: existing roles get the given password again, existing databases are kept.

\set ON_ERROR_STOP on

\if :{?qnb_password}
\else
  \echo 'Missing -v qnb_password=...'
  \quit
\endif
\if :{?catalog_password}
\else
  \echo 'Missing -v catalog_password=...'
  \quit
\endif

-- Application roles: LOGIN only, without CREATEDB or CREATEROLE (new roles are never superusers,
-- and the RDS master may not set that attribute either way).
SELECT 'CREATE ROLE qnb LOGIN' WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'qnb') \gexec
SELECT 'CREATE ROLE qnb_catalog LOGIN' WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'qnb_catalog') \gexec
ALTER ROLE qnb WITH LOGIN NOCREATEDB NOCREATEROLE PASSWORD :'qnb_password';
ALTER ROLE qnb_catalog WITH LOGIN NOCREATEDB NOCREATEROLE PASSWORD :'catalog_password';

-- The RDS master is not a superuser, so it must be a member of a role to create a database owned by it.
GRANT qnb TO CURRENT_USER;
GRANT qnb_catalog TO CURRENT_USER;

-- App database (qnb_store schema: the in-memory store's write-behind mirror). The owner creates its tables on start-up and during pg_restore.
SELECT 'CREATE DATABASE qnb OWNER qnb ENCODING ''UTF8'' TEMPLATE template0'
  WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = 'qnb') \gexec

-- Categorical databases (web). The owner needs CREATE on the database for the per-account
-- schemas qnb_<account>_<name>, which ownership provides.
SELECT 'CREATE DATABASE qnb_catalog OWNER qnb_catalog ENCODING ''UTF8'' TEMPLATE template0'
  WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = 'qnb_catalog') \gexec

-- Keep the two stores apart: only each owner may connect to its database.
REVOKE ALL ON DATABASE qnb FROM PUBLIC;
REVOKE ALL ON DATABASE qnb_catalog FROM PUBLIC;
GRANT CONNECT, TEMPORARY ON DATABASE qnb TO qnb;
GRANT CONNECT, TEMPORARY ON DATABASE qnb_catalog TO qnb_catalog;

-- In PostgreSQL 15+ each database's public schema belongs to pg_database_owner, i.e. the owner
-- above, so pg_restore --no-owner can recreate the objects there without further grants.

\echo 'QNB roles and databases are ready.'
