#!/usr/bin/env bash
# Refreshes staging's bs_* data (Barrin's Scripture: tournaments, decks,
# deck cards, rounds, matches, standings) with production's last
# RETENTION_DAYS days (90 by default), so Karn Tablets' staging runs and the
# Karn Jupyter workbench have realistic, current-but-bounded data (see
# apps/karn_tablets/karn_tablets/extract.py for the tables it reads).
#
# Extract, then reinsert. Only the rows of the window are read from
# production, never whole tables: each table is exported with a filter on
# its tournament's date, all in ONE read-only REPEATABLE READ transaction
# (one consistent snapshot, even if a scrape lands meanwhile), into files
# in a private temporary directory. Staging is then emptied and reloaded
# from those files in ONE transaction: if anything fails, staging keeps
# its previous data. (The previous version copied whole production tables
# into staging and pruned afterwards, which grows with production's
# history.)
#
# Schema: both databases must be at the same Alembic revision
# (`alembic_version`), or the script stops before extracting anything. Staging
# is often ahead of production: bring both to the same barrins_api version
# first, then refresh. Each table is then copied with an explicit column
# list, checked identical on both sides.
#
# Does NOT touch mj_sets/mj_cards: staging refreshes them through its own
# MTGJSON import (POST /api/v1/mtgjson/import), the authoritative way to
# update them there. Does not touch kt_* (Karn Tablets' results) either.
#
# Destructive on the staging side, by design: the six bs_* tables are
# emptied (TRUNCATE, no CASCADE: if another table ever references them,
# the TRUNCATE fails and nothing changes). This is an ops maintenance
# step, not a user-triggered delete (Constitution §11.8 does not apply),
# and it never writes to production.
#
# STAGING ONLY: the target database must end in "_staging".
#
# Run ON THE VPS, as root (PostgreSQL peer authentication as `postgres`,
# no password, nothing exposed on 5432):
#
#   sudo bash refresh_karn_tablets_data_staging.sh
#   sudo RETENTION_DAYS=120 bash refresh_karn_tablets_data_staging.sh
#
# From the operator's machine, copy it there first:
#
#   scp ops/my-server/scripts/refresh_karn_tablets_data_staging.sh spigushe@146.59.146.57:

set -euo pipefail

PROD_DB="${PROD_DB:-barrins_api}"
STAGING_DB="${STAGING_DB:-barrins_api_staging}"
RETENTION_DAYS="${RETENTION_DAYS:-90}"

# Parent first: the load order must satisfy the foreign keys.
TABLES=(bs_tournaments bs_decks bs_deck_cards bs_rounds bs_round_matches bs_standings)

fail() { echo "error: $*" >&2; exit 1; }

[ "$(id -u)" -eq 0 ] || fail "run as root on the VPS (sudo bash $0)"
[[ "$RETENTION_DAYS" =~ ^[1-9][0-9]*$ ]] || fail "RETENTION_DAYS must be a positive integer"
[[ "$STAGING_DB" == *_staging ]] || fail "STAGING_DB must end in _staging (got $STAGING_DB)"
[ "$PROD_DB" != "$STAGING_DB" ] || fail "PROD_DB and STAGING_DB are the same database"

# psql runs as postgres, which cannot enter root's home directory.
cd /

psql_on() {
  local db=$1
  shift
  sudo -u postgres psql -X -q -v ON_ERROR_STOP=1 -d "$db" "$@"
}

cutoff=$(date -u -d "-${RETENTION_DAYS} days" +%F)

# Rows of each table that belong to a tournament dated on or after the
# cutoff (production side).
tournaments="SELECT id FROM bs_tournaments WHERE date >= DATE '$cutoff'"
declare -A WHERE=(
  [bs_tournaments]="date >= DATE '$cutoff'"
  [bs_decks]="tournament_id IN ($tournaments)"
  [bs_deck_cards]="deck_id IN (SELECT id FROM bs_decks WHERE tournament_id IN ($tournaments))"
  [bs_rounds]="tournament_id IN ($tournaments)"
  [bs_round_matches]="round_id IN (SELECT id FROM bs_rounds WHERE tournament_id IN ($tournaments))"
  [bs_standings]="tournament_id IN ($tournaments)"
)

columns() {  # $1 database, $2 table -> one column name per line, in order
  psql_on "$1" -At -c "SELECT column_name FROM information_schema.columns
    WHERE table_schema = 'public' AND table_name = '$2' ORDER BY ordinal_position"
}

counts() {  # $1 database
  psql_on "$1" -At -F ' ' -c "
    SELECT 'bs_tournaments', count(*) FROM bs_tournaments
    UNION ALL SELECT 'bs_decks', count(*) FROM bs_decks
    UNION ALL SELECT 'bs_deck_cards', count(*) FROM bs_deck_cards
    UNION ALL SELECT 'bs_rounds', count(*) FROM bs_rounds
    UNION ALL SELECT 'bs_round_matches', count(*) FROM bs_round_matches
    UNION ALL SELECT 'bs_standings', count(*) FROM bs_standings" |
    awk '{ printf "  %-18s %10s\n", $1, $2 }'
}

workdir=$(mktemp -d /tmp/staging_refresh.XXXXXX)
chown postgres: "$workdir"
chmod 700 "$workdir"
trap 'rm -rf "$workdir"' EXIT

echo "Window: tournaments dated $cutoff or later ($RETENTION_DAYS days)"
echo "Staging ($STAGING_DB) before:"
counts "$STAGING_DB"

# --- Same schema on both sides, or stop ----------------------------------------

revision() {  # $1 database -> its Alembic revision(s), sorted, comma-separated
  psql_on "$1" -At -c \
    "SELECT string_agg(version_num, ',' ORDER BY version_num) FROM alembic_version"
}
prod_rev=$(revision "$PROD_DB")
staging_rev=$(revision "$STAGING_DB")
[ -n "$prod_rev" ] || fail "no Alembic revision found in $PROD_DB"
[ "$prod_rev" = "$staging_rev" ] ||
  fail "Alembic revisions differ: $PROD_DB at $prod_rev, $STAGING_DB at" \
    "$staging_rev. Bring both to the same barrins_api version first."
echo "Alembic revision (both): $prod_rev"

declare -A COLS
for t in "${TABLES[@]}"; do
  staging_cols=$(columns "$STAGING_DB" "$t" | paste -sd, -)
  prod_cols=$(columns "$PROD_DB" "$t" | paste -sd, -)
  [ -n "$staging_cols" ] || fail "$t does not exist in $STAGING_DB"
  [ "$staging_cols" = "$prod_cols" ] ||
    fail "$t has different columns despite the same revision:" \
      "$PROD_DB ($prod_cols), $STAGING_DB ($staging_cols)"
  COLS[$t]=$(sed 's/[^,]*/"&"/g' <<< "$staging_cols")
done

# --- 1. Extract from production: one read-only snapshot ----------------------

echo "[1/2] Extracting from $PROD_DB..."
{
  echo "BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;"
  for t in "${TABLES[@]}"; do
    echo "\\copy (SELECT ${COLS[$t]} FROM $t WHERE ${WHERE[$t]}) TO '$workdir/$t.copy'"
  done
  echo "COMMIT;"
} | psql_on "$PROD_DB"

for t in "${TABLES[@]}"; do
  printf '  %-18s %10s rows\n' "$t" "$(wc -l < "$workdir/$t.copy")"
done

# --- 2. Reload staging: one transaction ---------------------------------------

echo "[2/2] Reloading $STAGING_DB (one transaction)..."
{
  echo "BEGIN;"
  echo "TRUNCATE TABLE bs_round_matches, bs_rounds, bs_standings, bs_deck_cards, bs_decks, bs_tournaments;"
  for t in "${TABLES[@]}"; do
    echo "\\copy $t (${COLS[$t]}) FROM '$workdir/$t.copy'"
  done
  echo "COMMIT;"
  echo "ANALYZE bs_tournaments, bs_decks, bs_deck_cards, bs_rounds, bs_round_matches, bs_standings;"
} | psql_on "$STAGING_DB"

echo "Staging ($STAGING_DB) after:"
counts "$STAGING_DB"
echo "Done. Re-run Karn Tablets on staging to recompute its results:"
echo "  sudo systemctl start karn_tablets-staging.service"
