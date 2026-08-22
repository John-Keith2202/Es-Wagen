# Database setup — native Windows PostgreSQL

Design record: [`docs/schema.md`](docs/schema.md). This README gets you from
a bare Windows machine to a running `colony` database with the full schema
applied.

Your dev machine currently has **no Python, and no Postgres**, so start at
Step 1. If Postgres is already installed, skip to the step you need.

---

## 1. Install PostgreSQL 16

Download the EDB installer: https://www.postgresql.org/download/windows/

- Run it, accept the default install directory.
- When prompted for a superuser (`postgres`) password, pick one and remember
  it — you'll use it below.
- Keep the default port `5432`.
- **Leave "Stack Builder" checked** at the end of the installer — you need it
  for step 2. If you already closed it, launch it from
  `Start Menu → PostgreSQL 16 → Application Stack Builder`.

## 2. Install PostGIS (via Stack Builder)

In Stack Builder:

1. Select your PostgreSQL 16 installation → Next.
2. Expand **Spatial Extensions** → check **PostGIS Bundle for PostgreSQL 16**.
3. Finish the wizard; accept the PostGIS installer's defaults. When it asks
   whether to create a spatial database, say **No** — `DB.sql` creates the
   extension itself inside the `colony` database.

## 3. Install TimescaleDB

Native Windows Postgres does not bundle TimescaleDB, so this is a manual
copy-in rather than an installer:

1. Follow Timescale's official Windows guide (covers the exact zip for
   PG16 and where its files go):
   https://docs.timescale.com/self-hosted/latest/install/installation-windows/
2. In short: download the TimescaleDB Windows release matching **PostgreSQL
   16**, then copy its `lib\timescaledb*.dll` into your Postgres install's
   `lib\` folder and its `share\extension\timescaledb*` files into
   `share\extension\` (default install path is
   `C:\Program Files\PostgreSQL\16\`).
3. Edit `C:\Program Files\PostgreSQL\16\data\postgresql.conf`, find
   `shared_preload_libraries` and set it to:
   ```
   shared_preload_libraries = 'timescaledb'
   ```
4. Restart the Postgres service: `Start Menu → Services → postgresql-x64-16 →
   Restart` (or `net stop postgresql-x64-16` / `net start postgresql-x64-16`
   from an elevated PowerShell).

## 4. Create the role and database

Open `psql` (`Start Menu → PostgreSQL 16 → SQL Shell (psql)`, or
`"C:\Program Files\PostgreSQL\16\bin\psql.exe" -U postgres`) and run:

```sql
CREATE ROLE colony_app WITH LOGIN PASSWORD 'changeme';
CREATE DATABASE colony OWNER colony_app;
```

Use a real password, not `changeme` — it goes in your local `.env`, which is
gitignored, but don't leave it as the placeholder.

## 5. Apply the schema

`CREATE EXTENSION` requires superuser, so apply as `postgres` against the new
database, then hand it over to `colony_app`:

```powershell
& "C:\Program Files\PostgreSQL\16\bin\psql.exe" -U postgres -d colony -f DB.sql
& "C:\Program Files\PostgreSQL\16\bin\psql.exe" -U postgres -d colony -c "GRANT ALL ON ALL TABLES IN SCHEMA public TO colony_app; GRANT ALL ON ALL SEQUENCES IN SCHEMA public TO colony_app;"
```

Verify both extensions loaded:

```sql
SELECT extname, extversion FROM pg_extension WHERE extname IN ('postgis', 'timescaledb');
```

You should see both rows. If `timescaledb` is missing, the
`shared_preload_libraries` edit in step 3 either wasn't saved or the service
wasn't restarted after it.

At this point the database is fully usable — `DB.sql` alone gets you a
working schema with no Python involved.

## 6. Python tooling (for the ORM / Alembic going forward)

1. Install Python 3.11+ from https://www.python.org/downloads/windows/ —
   **check "Add python.exe to PATH"** during install.
2. From this `DB/` folder:
   ```powershell
   python -m venv .venv
   .venv\Scripts\Activate.ps1
   pip install -r requirements.txt
   copy .env.example .env
   ```
3. Edit `.env`, set `DATABASE_URL` to match the role/password/database from
   step 4, e.g.:
   ```
   DATABASE_URL=postgresql+psycopg://colony_app:<your-password>@localhost:5432/colony
   ```
4. Since you already applied `DB.sql` by hand in step 5, tell Alembic that
   revision is already satisfied instead of re-running it:
   ```powershell
   alembic stamp 0001
   ```
   From here on, schema changes go through `alembic revision -m "..."` +
   `alembic upgrade head` like any normal Alembic project.

   (If you'd rather skip step 5 entirely and let Alembic apply the schema
   for you the first time, that also works — `alembic upgrade head` runs
   migration `0001`, which executes `DB.sql` verbatim. You still need the
   role/database from step 4 and the extensions from steps 2–3 first, since
   `colony_app` alone can't `CREATE EXTENSION`.)

## Everyday commands

```powershell
# apply any new migrations
alembic upgrade head

# create a new migration after changing DB/models/models.py
alembic revision --autogenerate -m "add whatever_table"

# check current DB revision
alembic current
```

## Layout

```
DB/
  DB.sql                        # canonical DDL, runnable standalone via psql
  docs/schema.md                # design record — read this first
  alembic.ini, alembic/         # tracked migrations (0001 = DB.sql)
  models/                       # SQLAlchemy ORM models for the app/ingestion layer
  requirements.txt, .env.example
```
