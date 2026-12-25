#!/usr/bin/env bash
set -euo pipefail

# Defaults target the existing local PostgreSQL cluster.
sudo -u postgres psql -X -v ON_ERROR_STOP=1 -d postgres -c "
    DO \$\$
    BEGIN
        IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'jarvis_memory') THEN
            CREATE ROLE jarvis_memory LOGIN;
        END IF;
    END
    \$\$;
"

# psql prompts twice and sends the new password without placing it in the command line.
sudo -u postgres psql -X -v ON_ERROR_STOP=1 -d postgres -c '\password jarvis_memory'

sudo -u postgres psql -X -v ON_ERROR_STOP=1 -d postgres <<'SQL'
SELECT 'CREATE DATABASE jarvis_memory OWNER jarvis_memory'
WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = 'jarvis_memory')
\gexec
SQL
