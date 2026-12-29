#!/usr/bin/env bash
# Manage a PostgreSQL instance owned by your own Linux user — no sudo, no Docker.
#
# Use this when the system server on port 5432 has no role for you. The data
# lives in your home directory and the server listens on port 5433, so the
# system instance is left completely untouched.
#
#   ./scripts/pg.sh start | stop | status | psql | destroy
set -euo pipefail

PGBIN="${PGBIN:-/usr/lib/postgresql/17/bin}"
PGROOT="${PGROOT:-$HOME/.local/share/agentic-pg}"
PGDATA="$PGROOT/data"
PGPORT="${PGPORT:-5433}"
PGUSER_NAME="agentic"
PGPASS="agentic"

init() {
    [ -d "$PGDATA" ] && return 0
    mkdir -p "$PGDATA" && chmod 700 "$PGDATA"
    local pwfile
    pwfile="$(mktemp)"
    printf '%s' "$PGPASS" > "$pwfile"
    "$PGBIN/initdb" -D "$PGDATA" -U "$PGUSER_NAME" --pwfile="$pwfile" \
        --auth-local=scram-sha-256 --auth-host=scram-sha-256 -E UTF8 > "$PGROOT/initdb.log"
    rm -f "$pwfile"
    echo "Initialized cluster at $PGDATA"
}

case "${1:-status}" in
    start)
        init
        "$PGBIN/pg_ctl" -D "$PGDATA" \
            -o "-p $PGPORT -k /tmp -c listen_addresses=localhost" \
            -l "$PGROOT/server.log" start
        sleep 2
        PGPASSWORD="$PGPASS" psql -h localhost -p "$PGPORT" -U "$PGUSER_NAME" -d postgres \
            -tAc "SELECT 1 FROM pg_database WHERE datname='agentic'" | grep -q 1 || \
            PGPASSWORD="$PGPASS" psql -h localhost -p "$PGPORT" -U "$PGUSER_NAME" -d postgres \
                -c "CREATE DATABASE agentic OWNER $PGUSER_NAME;" \
                -c "CREATE DATABASE agentic_test OWNER $PGUSER_NAME;"
        "$PGBIN/pg_isready" -h localhost -p "$PGPORT"
        ;;
    stop)
        "$PGBIN/pg_ctl" -D "$PGDATA" stop
        ;;
    status)
        "$PGBIN/pg_isready" -h localhost -p "$PGPORT" || true
        ;;
    psql)
        shift
        PGPASSWORD="$PGPASS" psql -h localhost -p "$PGPORT" -U "$PGUSER_NAME" -d agentic "$@"
        ;;
    destroy)
        "$PGBIN/pg_ctl" -D "$PGDATA" stop || true
        rm -rf "$PGROOT"
        echo "Removed $PGROOT"
        ;;
    *)
        echo "usage: $0 {start|stop|status|psql|destroy}" >&2
        exit 2
        ;;
esac
