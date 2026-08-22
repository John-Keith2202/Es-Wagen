# Schema Design — Robotic Colony Data Layer

Status: **implemented**. `DB/DB.sql` (raw DDL, runnable standalone) and the
Alembic migration + SQLAlchemy models under `DB/` are generated from this
document. This file is now the design record; schema changes going forward
should land as a new Alembic migration first, then get reflected back here.

## Key design decisions (confirmed with you)

| Decision | Choice | Why |
|---|---|---|
| `robots.robot_id` type | `UUID` (`gen_random_uuid()`, built into PG16 core) | Robots can be provisioned/pre-registered without waiting on a central sequence; safe for offline/field ID generation. Every FK that points at a robot (robot_state, sensor_readings, sensors, missions, observations, decisions, messages) is UUID too. |
| Position storage | `PostGIS geometry(PointZ, 0)` | SRID `0` = flat, unit-less arena coordinates (this is a bounded lab/sim testbed, not GPS/lat-long). Gets a real GiST spatial index for "nearest robot / resource" queries instead of hand-rolled float math. |
| Other PKs (`sensors`, `missions`, `observations`, `ai_models`, `ai_predictions`, `decisions`, `resources`) | `SERIAL`/`BIGSERIAL` | These rows are only ever created server-side by trusted services (ingestion, AI pipeline, mission planner) — no offline-generation need, so a small sequential integer keeps joins/indexes cheaper. Mixed-key strategy is intentional, documented here so it isn't mistaken for an inconsistency later. |
| Status/type fields | `TEXT` + `CHECK (... IN (...))` | Behaves like an enum but new values are a one-line `ALTER TABLE ... DROP/ADD CONSTRAINT` in a migration, not a `ALTER TYPE ... ADD VALUE` with PG's enum-transaction quirks. |

## Extensions required

- `timescaledb` — hypertables for the three time-series tables.
- `postgis` — `geometry` columns + GiST spatial indexes.

> **Deployment decision (confirmed):** native/bare-metal PostgreSQL 16 on
> Windows — no Docker. PostGIS is installed via the EDB Postgres installer's
> Stack Builder add-on; TimescaleDB is installed via its official Windows
> `.zip` release copied into the same Postgres install (both documented step
> by step in `DB/README.md`). This is more setup work up front than the
> Docker image, but matches how the project will actually run.

## Entity-relationship diagram

```mermaid
erDiagram
    ROBOTS ||--o{ ROBOT_STATE : "has"
    ROBOTS ||--o{ SENSORS : "carries"
    ROBOTS ||--o{ SENSOR_READINGS : "reports"
    ROBOTS ||--o{ OBSERVATIONS : "makes"
    ROBOTS ||--o{ DECISIONS : "acts on"
    ROBOTS ||--o{ MESSAGES : "sends/receives"
    ROBOTS ||--o{ MISSIONS : "assigned"

    MISSIONS ||--o{ ROBOT_STATE : "current_mission"
    MISSIONS ||--o{ OBSERVATIONS : "context for"
    MISSIONS ||--o{ DECISIONS : "context for"

    SENSORS ||--o{ SENSOR_READINGS : "produces"
    SENSOR_READINGS ||--o{ OBSERVATIONS : "validated into"
    OBSERVATIONS ||--o{ RESOURCES : "identifies"
    OBSERVATIONS ||--o{ AI_PREDICTIONS : "input to"

    AI_MODELS ||--o{ AI_PREDICTIONS : "produces"
    AI_PREDICTIONS ||--o{ DECISIONS : "drives"

    ROBOTS {
        uuid robot_id PK
        text robot_code UK
        text name
        text hardware_type
        text status
        jsonb capabilities
    }
    ROBOT_STATE {
        timestamptz time PK
        uuid robot_id PK,FK
        geometry position
        numeric battery_pct
        text health_status
        int current_mission_id FK
    }
    SENSORS {
        int sensor_id PK
        uuid robot_id FK
        text sensor_type
        jsonb calibration_data
    }
    SENSOR_READINGS {
        bigint reading_id PK
        timestamptz time PK
        int sensor_id FK
        uuid robot_id FK
        double raw_value
        text quality_flag
        numeric confidence_score
        text validation_status
    }
    MISSIONS {
        int mission_id PK
        text mission_type
        smallint priority
        text status
        uuid assigned_robot_id FK
    }
    OBSERVATIONS {
        bigint observation_id PK
        uuid robot_id FK
        int mission_id FK
        bigint source_reading_id FK
        timestamptz source_reading_time FK
        geometry location
    }
    RESOURCES {
        int resource_id PK
        bigint observation_id FK
        text resource_type
        numeric confidence
        geometry location
    }
    AI_MODELS {
        int model_id PK
        text name
        text version
        jsonb training_params
        jsonb validation_metrics
        text deployment_status
    }
    AI_PREDICTIONS {
        bigint prediction_id PK
        int model_id FK
        bigint observation_id FK
        jsonb prediction_output
        numeric confidence_score
    }
    DECISIONS {
        bigint decision_id PK
        bigint prediction_id FK
        uuid robot_id FK
        int mission_id FK
        text safety_verdict
        text action_taken
        text outcome
    }
    MESSAGES {
        bigint message_id PK
        timestamptz time PK
        uuid sender_robot_id FK
        uuid receiver_robot_id FK
        text message_type
        text status
    }
```

## Tables (full column detail)

### `robots` — identity, capabilities, status (plain table)
| column | type | notes |
|---|---|---|
| robot_id | UUID PK | `DEFAULT gen_random_uuid()` |
| robot_code | TEXT UNIQUE NOT NULL | human label, e.g. `ESP32-01` |
| name | TEXT NOT NULL | |
| hardware_type | TEXT NOT NULL DEFAULT 'ESP32-S3' | |
| firmware_version | TEXT | |
| capabilities | JSONB NOT NULL DEFAULT '{}' | onboard sensors/actuators manifest |
| status | TEXT NOT NULL DEFAULT 'offline' | CHECK IN (offline, idle, active, charging, error, decommissioned) |
| registered_at | TIMESTAMPTZ NOT NULL DEFAULT now() | |
| last_seen_at | TIMESTAMPTZ | updated by ingestion heartbeat |
| created_at / updated_at | TIMESTAMPTZ NOT NULL DEFAULT now() | `updated_at` maintained by trigger |

### `robot_state` — **hypertable**, digital-twin backing store
PK `(robot_id, time)` — time is the Timescale partitioning column, robot_id leads the composite so the same index also serves "latest state per robot."
| column | type | notes |
|---|---|---|
| time | TIMESTAMPTZ NOT NULL | partition column, chunk interval **1 day** |
| robot_id | UUID NOT NULL FK → robots | |
| position | geometry(PointZ, 0) | x/y/z in arena units |
| heading_deg | DOUBLE PRECISION | CHECK 0–360 |
| linear_velocity / angular_velocity | DOUBLE PRECISION | |
| battery_pct | NUMERIC(5,2) | CHECK 0–100 |
| health_status | TEXT NOT NULL DEFAULT 'ok' | CHECK IN (ok, degraded, critical, fault) |
| current_mission_id | INTEGER FK → missions | nullable |
| raw_telemetry | JSONB | catch-all for fields not yet modeled |

### `sensors` — per-robot sensor registry (plain table)
| column | type | notes |
|---|---|---|
| sensor_id | SERIAL PK | |
| robot_id | UUID NOT NULL FK → robots | |
| sensor_type | TEXT NOT NULL | CHECK IN (ultrasonic, infrared, imu, camera, lidar, temperature, humidity, gas, current, voltage, encoder, gps, other) |
| model | TEXT | |
| default_unit | TEXT NOT NULL | |
| calibration_data | JSONB NOT NULL DEFAULT '{}' | |
| calibration_date | TIMESTAMPTZ | |
| mount_offset | JSONB | `{x,y,z,yaw}` relative to robot frame |
| is_active | BOOLEAN NOT NULL DEFAULT true | |
| created_at / updated_at | TIMESTAMPTZ | |

### `sensor_readings` — **hypertable**, "never discard, annotate"
PK `(reading_id, time)`.
| column | type | notes |
|---|---|---|
| time | TIMESTAMPTZ NOT NULL | chunk interval **1 day** |
| reading_id | BIGINT GENERATED ALWAYS AS IDENTITY | |
| sensor_id | INTEGER NOT NULL FK → sensors | |
| robot_id | UUID NOT NULL FK → robots | denormalized on purpose — avoids a join on the hottest query path (`WHERE robot_id = ? AND time > ?`) |
| raw_value | DOUBLE PRECISION NOT NULL | |
| unit | TEXT NOT NULL | |
| quality_flag | TEXT NOT NULL DEFAULT 'ok' | CHECK IN (ok, anomalous, out_of_range, sensor_fault, noisy, stale) |
| confidence_score | NUMERIC(4,3) NOT NULL DEFAULT 1.0 | CHECK 0–1 |
| validation_status | TEXT NOT NULL DEFAULT 'unvalidated' | CHECK IN (unvalidated, validated, rejected) |
| validated_at | TIMESTAMPTZ | |
| validated_by | TEXT | rule/service name |
| metadata | JSONB | |

### `missions` — plain table
| column | type | notes |
|---|---|---|
| mission_id | SERIAL PK | |
| mission_type | TEXT NOT NULL | CHECK IN (explore, patrol, return_to_base, resource_collection, recharge, follow, idle_hold, custom) |
| priority | SMALLINT NOT NULL DEFAULT 5 | CHECK 1–10 |
| status | TEXT NOT NULL DEFAULT 'pending' | CHECK IN (pending, assigned, in_progress, completed, failed, aborted) |
| assigned_robot_id | UUID FK → robots | nullable until assigned |
| parameters | JSONB NOT NULL DEFAULT '{}' | |
| created_at / started_at / completed_at | TIMESTAMPTZ | CHECK completed_at ≥ started_at |
| created_by | TEXT NOT NULL DEFAULT 'central_planner' | |

### `observations` — validated readings promoted to meaning
| column | type | notes |
|---|---|---|
| observation_id | BIGSERIAL PK | |
| robot_id | UUID NOT NULL FK → robots | |
| mission_id | INTEGER FK → missions | nullable |
| (source_reading_id, source_reading_time) | (BIGINT, TIMESTAMPTZ) NOT NULL | **composite FK → sensor_readings(reading_id, time)** — Timescale requires the partition column in any FK that targets a hypertable, hence carrying `source_reading_time` alongside the id |
| observation_type | TEXT NOT NULL | |
| observed_at | TIMESTAMPTZ NOT NULL DEFAULT now() | |
| location | geometry(PointZ, 0) | |
| description | TEXT | |
| derived_metrics | JSONB | |
| created_at | TIMESTAMPTZ | |

### `resources` — plain table
| column | type | notes |
|---|---|---|
| resource_id | SERIAL PK | |
| observation_id | BIGINT NOT NULL FK → observations | |
| resource_type | TEXT NOT NULL | CHECK IN (water, mineral, energy_source, obstacle, charging_station, landmark, unknown) |
| confidence | NUMERIC(4,3) NOT NULL | CHECK 0–1 |
| location | geometry(PointZ, 0) | |
| estimated_quantity | NUMERIC | |
| status | TEXT NOT NULL DEFAULT 'detected' | CHECK IN (detected, confirmed, depleted, false_positive) |
| metadata | JSONB | |
| created_at / updated_at | TIMESTAMPTZ | |

### `ai_models` — plain table
| column | type | notes |
|---|---|---|
| model_id | SERIAL PK | |
| name / version | TEXT NOT NULL | UNIQUE(name, version) |
| dataset_version | TEXT NOT NULL | |
| training_params | JSONB NOT NULL DEFAULT '{}' | |
| training_date | TIMESTAMPTZ | |
| validation_metrics | JSONB NOT NULL DEFAULT '{}' | |
| deployment_status | TEXT NOT NULL DEFAULT 'staged' | CHECK IN (staged, deployed, deprecated, archived) |
| deployed_at | TIMESTAMPTZ | |
| created_at | TIMESTAMPTZ | |

### `ai_predictions` — plain table
| column | type | notes |
|---|---|---|
| prediction_id | BIGSERIAL PK | |
| model_id | INTEGER NOT NULL FK → ai_models | |
| observation_id | BIGINT NOT NULL FK → observations | |
| predicted_at | TIMESTAMPTZ NOT NULL DEFAULT now() | |
| prediction_type | TEXT NOT NULL | |
| prediction_output | JSONB NOT NULL | |
| confidence_score | NUMERIC(4,3) | CHECK 0–1 |
| inference_latency_ms | INTEGER | CHECK ≥ 0 |
| created_at | TIMESTAMPTZ | |

### `decisions` — plain table, the traceability anchor
| column | type | notes |
|---|---|---|
| decision_id | BIGSERIAL PK | |
| prediction_id | BIGINT NOT NULL FK → ai_predictions | |
| robot_id | UUID NOT NULL FK → robots | |
| mission_id | INTEGER FK → missions | nullable |
| safety_verdict | TEXT NOT NULL | CHECK IN (approved, overridden, rejected, escalated) |
| safety_notes | TEXT | |
| action_taken | TEXT NOT NULL | |
| action_params | JSONB NOT NULL DEFAULT '{}' | |
| decided_at | TIMESTAMPTZ NOT NULL DEFAULT now() | |
| executed_at | TIMESTAMPTZ | CHECK ≥ decided_at |
| outcome | TEXT NOT NULL DEFAULT 'pending' | CHECK IN (success, failure, partial, pending) |
| outcome_notes | TEXT | |
| created_at | TIMESTAMPTZ | |

**Traceability chain (FK-only, no app joins):**
`decisions.prediction_id → ai_predictions.prediction_id`
`ai_predictions.model_id → ai_models.model_id`
`ai_predictions.observation_id → observations.observation_id`
`observations.(source_reading_id, source_reading_time) → sensor_readings.(reading_id, time)`
`sensor_readings.sensor_id → sensors.sensor_id`
`sensors.robot_id → robots.robot_id`

### `messages` — **hypertable**, reliability metrics
PK `(message_id, time)`.
| column | type | notes |
|---|---|---|
| time | TIMESTAMPTZ NOT NULL | chunk interval **1 day** |
| message_id | BIGINT GENERATED ALWAYS AS IDENTITY | |
| sender_robot_id | UUID FK → robots | nullable (central can be sender) |
| receiver_robot_id | UUID FK → robots | nullable (central can be receiver) |
| message_type | TEXT NOT NULL | CHECK IN (heartbeat, telemetry, command, ack, alert, mission_update, custom) |
| payload | JSONB | |
| status | TEXT NOT NULL DEFAULT 'sent' | CHECK IN (sent, delivered, failed, acked, timeout) |
| latency_ms | INTEGER | CHECK ≥ 0 |
| retry_count | SMALLINT NOT NULL DEFAULT 0 | CHECK ≥ 0 |
| correlation_id | UUID | ties a command to its ack/response |
| — | CHECK (sender_robot_id IS NOT NULL OR receiver_robot_id IS NOT NULL) | at least one side must be a robot |

## Indexing plan (preview — full rationale goes in the README)

- Every hot time-series table gets `(robot_id, time DESC)`: `robot_state` gets it for free from its PK ordering; `sensor_readings` and `messages` get an explicit secondary composite index since their PK leads with the surrogate id instead.
- Partial index on `sensor_readings (robot_id, time DESC) WHERE quality_flag <> 'ok'` — anomaly lookups without scanning validated rows.
- Partial index on `sensor_readings (validation_status) WHERE validation_status = 'unvalidated'` — feeds the validation worker queue.
- GiST indexes on all three `geometry` columns (`robot_state.position`, `observations.location`, `resources.location`).
- `robot_latest_state` implemented as a plain `VIEW` using a `LATERAL` join (one indexed lookup per robot) rather than a materialized view — stays always-fresh and avoids adding a refresh trigger on every `robot_state` insert, which would add latency to the write path the requirements ask me to protect.

## Resolved decisions

1. **Deployment**: native Windows PostgreSQL 16 + PostGIS + TimescaleDB, no Docker. Setup steps in `DB/README.md`.
2. **Chunk intervals**: `1 day` on all three hypertables (`robot_state`, `sensor_readings`, `messages`). Revisit and shrink (e.g. to `1 hour`) if/when the colony scales toward the 50–500 agent simulation phase — chunk interval is a one-line `ALTER TABLE ... SET (timescaledb.chunk_time_interval = ...)`, no migration needed.
3. **Enum vocabularies** (`sensor_type`, `resource_type`, `mission_type`, `status`/`quality_flag`/etc.): using the placeholder lists below as-is. Extending them later is a one-line `ALTER TABLE ... DROP/ADD CONSTRAINT` migration (see the "Status/type fields" design decision above).

## Where the implementation lives

- `DB/DB.sql` — full DDL (extensions, tables, hypertables, indexes, views, triggers). Idempotent; safe to re-run. This is the fastest path to a working database and needs nothing but `psql`.
- `DB/alembic/versions/0001_initial_schema.py` — same schema, applied via Alembic so future changes are tracked migrations instead of hand-edited SQL.
- `DB/models/models.py` — SQLAlchemy ORM models mirroring every table, for the ingestion service / AI pipeline to import.
- `DB/README.md` — setup steps: install Postgres 16 + PostGIS + TimescaleDB on Windows, create the database, apply the schema, install the Python tooling.
