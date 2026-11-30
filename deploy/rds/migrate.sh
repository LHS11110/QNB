#!/usr/bin/env bash
# Copy the Compose-internal PostgreSQL databases to AWS RDS.
#
#   deploy/rds/migrate.sh check     # test both RDS connections only
#   deploy/rds/migrate.sh           # stop writers, dump, restore into RDS
#
# Reads QNB_POSTGRES_DSN and QNB_CATDB_DSN from the environment or the project .env.
# The target databases and users must already exist on RDS. Existing objects in them are
# replaced (pg_restore --clean --if-exists). Dumps are kept under deploy/rds/dumps/.
set -euo pipefail

cd "$(dirname "$0")/../.."
ROOT=$PWD
BUNDLE="$ROOT/deploy/rds/global-bundle.pem"

dsn_from_env_file() {
  [[ -f .env ]] || return 0
  sed -n "s/^$1=//p" .env | tail -n 1
}
POSTGRES_DSN=${QNB_POSTGRES_DSN:-$(dsn_from_env_file QNB_POSTGRES_DSN)}
CATDB_DSN=${QNB_CATDB_DSN:-$(dsn_from_env_file QNB_CATDB_DSN)}

for name in POSTGRES_DSN CATDB_DSN; do
  value=${!name}
  if [[ -z $value || $value == *"<"* || $value == *"/var/run/"* ]]; then
    echo "QNB_$name is not set to an RDS connection string (.env entry still commented or a placeholder)." >&2
    exit 1
  fi
done

# Runs PostgreSQL client tools with the RDS CA bundle at the path the DSNs reference. They must be
# at least the RDS server version (17) and still read the dumps of the local PostgreSQL 16.
PG_CLIENT_IMAGE=${PG_CLIENT_IMAGE:-postgres:17}

pg_client() {
  docker run --rm -i -v "$BUNDLE:/etc/ssl/rds/global-bundle.pem:ro" "$PG_CLIENT_IMAGE" "$@"
}

check() {
  echo "Checking proof journal target..."
  pg_client psql "$POSTGRES_DSN" -Atc "SELECT current_database(), current_user, version()"
  echo "Checking categorical database target..."
  pg_client psql "$CATDB_DSN" -Atc "SELECT current_database(), current_user, version()"
}

if [[ ${1:-} == check ]]; then
  check
  exit 0
fi
check

DUMPS="$ROOT/deploy/rds/dumps/$(date +%Y%m%d-%H%M%S)"
mkdir -p "$DUMPS"

echo "Stopping writers (web, persistence) so the dumps are consistent..."
docker compose stop web persistence

echo "Dumping proof journal (postgres:qnb)..."
docker compose exec -T postgres pg_dump -U qnb -Fc qnb > "$DUMPS/qnb.dump"
echo "Dumping categorical databases (catdb:qnb_catalog)..."
docker compose exec -T catdb pg_dump -U qnb_catalog -Fc qnb_catalog > "$DUMPS/qnb_catalog.dump"

echo "Restoring into RDS..."
pg_client pg_restore --clean --if-exists --no-owner --no-acl --exit-on-error -d "$POSTGRES_DSN" < "$DUMPS/qnb.dump"
pg_client pg_restore --clean --if-exists --no-owner --no-acl --exit-on-error -d "$CATDB_DSN" < "$DUMPS/qnb_catalog.dump"

echo "Comparing table counts..."
count_sql="SELECT count(*) FROM information_schema.tables WHERE table_schema NOT IN ('pg_catalog','information_schema')"
echo "  qnb:         local $(docker compose exec -T postgres psql -U qnb -d qnb -Atc "$count_sql") / rds $(pg_client psql "$POSTGRES_DSN" -Atc "$count_sql")"
echo "  qnb_catalog: local $(docker compose exec -T catdb psql -U qnb_catalog -d qnb_catalog -Atc "$count_sql") / rds $(pg_client psql "$CATDB_DSN" -Atc "$count_sql")"

echo "Done. Dumps: $DUMPS"
echo "Start the app against RDS with: docker compose up -d web persistence"
