-- ============================================================================
-- Robotic Colony Data Layer — initial schema
-- ============================================================================
-- Design record: DB/docs/schema.md
--
-- Requires: PostgreSQL 16, extensions `timescaledb` and `postgis` already
-- installed into the Postgres binaries directory (see DB/README.md — on
-- native Windows Postgres they are NOT bundled by default).
--
-- Idempotent: safe to re-run against a database that already has this
-- schema applied. Run with:
--   psql -U <user> -d <database> -f DB.sql
-- ============================================================================

BEGIN;

CREATE EXTENSION IF NOT EXISTS timescaledb;
CREATE EXTENSION IF NOT EXISTS postgis;

-- ----------------------------------------------------------------------------
-- shared trigger: keep updated_at current on plain (non-hypertable) tables
-- ----------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION set_updated_at()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = now();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

-- ----------------------------------------------------------------------------
-- robots — identity, capabilities, status
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS robots (
    robot_id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    robot_code        TEXT NOT NULL UNIQUE,
    name              TEXT NOT NULL,
    hardware_type     TEXT NOT NULL DEFAULT 'ESP32-S3',
    firmware_version  TEXT,
    capabilities      JSONB NOT NULL DEFAULT '{}',
    status            TEXT NOT NULL DEFAULT 'offline'
                        CHECK (status IN ('offline','idle','active','charging','error','decommissioned')),
    registered_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_seen_at      TIMESTAMPTZ,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT now()
);

DROP TRIGGER IF EXISTS trg_robots_updated_at ON robots;
CREATE TRIGGER trg_robots_updated_at
    BEFORE UPDATE ON robots
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

-- ----------------------------------------------------------------------------
-- missions — plain table
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS missions (
    mission_id         SERIAL PRIMARY KEY,
    mission_type       TEXT NOT NULL
                          CHECK (mission_type IN ('explore','patrol','return_to_base','resource_collection','recharge','follow','idle_hold','custom')),
    priority           SMALLINT NOT NULL DEFAULT 5 CHECK (priority BETWEEN 1 AND 10),
    status             TEXT NOT NULL DEFAULT 'pending'
                          CHECK (status IN ('pending','assigned','in_progress','completed','failed','aborted')),
    assigned_robot_id  UUID REFERENCES robots(robot_id),
    parameters         JSONB NOT NULL DEFAULT '{}',
    created_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    started_at         TIMESTAMPTZ,
    completed_at       TIMESTAMPTZ,
    created_by         TEXT NOT NULL DEFAULT 'central_planner',
    CHECK (completed_at IS NULL OR started_at IS NULL OR completed_at >= started_at)
);

CREATE INDEX IF NOT EXISTS idx_missions_status ON missions (status);
CREATE INDEX IF NOT EXISTS idx_missions_assigned_robot ON missions (assigned_robot_id);

-- ----------------------------------------------------------------------------
-- robot_state — hypertable, digital-twin backing store
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS robot_state (
    time                 TIMESTAMPTZ NOT NULL,
    robot_id             UUID NOT NULL REFERENCES robots(robot_id),
    position              geometry(PointZ, 0),
    heading_deg          DOUBLE PRECISION CHECK (heading_deg IS NULL OR (heading_deg >= 0 AND heading_deg <= 360)),
    linear_velocity      DOUBLE PRECISION,
    angular_velocity     DOUBLE PRECISION,
    battery_pct          NUMERIC(5,2) CHECK (battery_pct IS NULL OR (battery_pct >= 0 AND battery_pct <= 100)),
    health_status        TEXT NOT NULL DEFAULT 'ok'
                            CHECK (health_status IN ('ok','degraded','critical','fault')),
    current_mission_id   INTEGER REFERENCES missions(mission_id),
    raw_telemetry        JSONB,
    PRIMARY KEY (robot_id, time)
);

SELECT create_hypertable('robot_state', 'time', chunk_time_interval => INTERVAL '1 day', if_not_exists => TRUE);
CREATE INDEX IF NOT EXISTS idx_robot_state_position ON robot_state USING GIST (position);

-- ----------------------------------------------------------------------------
-- sensors — per-robot sensor registry
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS sensors (
    sensor_id          SERIAL PRIMARY KEY,
    robot_id           UUID NOT NULL REFERENCES robots(robot_id),
    sensor_type        TEXT NOT NULL
                          CHECK (sensor_type IN ('ultrasonic','infrared','imu','camera','lidar','temperature','humidity','gas','current','voltage','encoder','gps','other')),
    model              TEXT,
    default_unit       TEXT NOT NULL,
    calibration_data   JSONB NOT NULL DEFAULT '{}',
    calibration_date   TIMESTAMPTZ,
    mount_offset       JSONB,
    is_active          BOOLEAN NOT NULL DEFAULT true,
    created_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at         TIMESTAMPTZ NOT NULL DEFAULT now()
);

DROP TRIGGER IF EXISTS trg_sensors_updated_at ON sensors;
CREATE TRIGGER trg_sensors_updated_at
    BEFORE UPDATE ON sensors
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

CREATE INDEX IF NOT EXISTS idx_sensors_robot ON sensors (robot_id);

-- ----------------------------------------------------------------------------
-- sensor_readings — hypertable, "never discard, annotate"
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS sensor_readings (
    time                TIMESTAMPTZ NOT NULL,
    reading_id          BIGINT GENERATED ALWAYS AS IDENTITY,
    sensor_id           INTEGER NOT NULL REFERENCES sensors(sensor_id),
    robot_id            UUID NOT NULL REFERENCES robots(robot_id),
    raw_value           DOUBLE PRECISION NOT NULL,
    unit                TEXT NOT NULL,
    quality_flag        TEXT NOT NULL DEFAULT 'ok'
                           CHECK (quality_flag IN ('ok','anomalous','out_of_range','sensor_fault','noisy','stale')),
    confidence_score    NUMERIC(4,3) NOT NULL DEFAULT 1.0 CHECK (confidence_score >= 0 AND confidence_score <= 1),
    validation_status   TEXT NOT NULL DEFAULT 'unvalidated'
                           CHECK (validation_status IN ('unvalidated','validated','rejected')),
    validated_at        TIMESTAMPTZ,
    validated_by        TEXT,
    metadata            JSONB,
    PRIMARY KEY (reading_id, time)
);

SELECT create_hypertable('sensor_readings', 'time', chunk_time_interval => INTERVAL '1 day', if_not_exists => TRUE);

CREATE INDEX IF NOT EXISTS idx_sensor_readings_robot_time ON sensor_readings (robot_id, time DESC);
CREATE INDEX IF NOT EXISTS idx_sensor_readings_anomalous ON sensor_readings (robot_id, time DESC) WHERE quality_flag <> 'ok';
CREATE INDEX IF NOT EXISTS idx_sensor_readings_unvalidated ON sensor_readings (validation_status) WHERE validation_status = 'unvalidated';

-- ----------------------------------------------------------------------------
-- observations — validated readings promoted to meaning
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS observations (
    observation_id       BIGSERIAL PRIMARY KEY,
    robot_id             UUID NOT NULL REFERENCES robots(robot_id),
    mission_id           INTEGER REFERENCES missions(mission_id),
    source_reading_id    BIGINT NOT NULL,
    source_reading_time  TIMESTAMPTZ NOT NULL,
    observation_type     TEXT NOT NULL,
    observed_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    location             geometry(PointZ, 0),
    description          TEXT,
    derived_metrics      JSONB,
    created_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
    FOREIGN KEY (source_reading_id, source_reading_time) REFERENCES sensor_readings (reading_id, time)
);

CREATE INDEX IF NOT EXISTS idx_observations_location ON observations USING GIST (location);
CREATE INDEX IF NOT EXISTS idx_observations_robot ON observations (robot_id, observed_at DESC);
CREATE INDEX IF NOT EXISTS idx_observations_mission ON observations (mission_id);

-- ----------------------------------------------------------------------------
-- resources — plain table
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS resources (
    resource_id          SERIAL PRIMARY KEY,
    observation_id       BIGINT NOT NULL REFERENCES observations(observation_id),
    resource_type        TEXT NOT NULL
                            CHECK (resource_type IN ('water','mineral','energy_source','obstacle','charging_station','landmark','unknown')),
    confidence           NUMERIC(4,3) NOT NULL CHECK (confidence >= 0 AND confidence <= 1),
    location              geometry(PointZ, 0),
    estimated_quantity   NUMERIC,
    status               TEXT NOT NULL DEFAULT 'detected'
                            CHECK (status IN ('detected','confirmed','depleted','false_positive')),
    metadata             JSONB,
    created_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at           TIMESTAMPTZ NOT NULL DEFAULT now()
);

DROP TRIGGER IF EXISTS trg_resources_updated_at ON resources;
CREATE TRIGGER trg_resources_updated_at
    BEFORE UPDATE ON resources
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

CREATE INDEX IF NOT EXISTS idx_resources_location ON resources USING GIST (location);
CREATE INDEX IF NOT EXISTS idx_resources_observation ON resources (observation_id);

-- ----------------------------------------------------------------------------
-- ai_models — plain table, model registry / governance
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS ai_models (
    model_id             SERIAL PRIMARY KEY,
    name                 TEXT NOT NULL,
    version              TEXT NOT NULL,
    dataset_version      TEXT NOT NULL,
    training_params      JSONB NOT NULL DEFAULT '{}',
    training_date        TIMESTAMPTZ,
    validation_metrics   JSONB NOT NULL DEFAULT '{}',
    deployment_status    TEXT NOT NULL DEFAULT 'staged'
                            CHECK (deployment_status IN ('staged','deployed','deprecated','archived')),
    deployed_at          TIMESTAMPTZ,
    created_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (name, version)
);

CREATE INDEX IF NOT EXISTS idx_ai_models_deployment_status ON ai_models (deployment_status);

-- ----------------------------------------------------------------------------
-- ai_predictions — plain table
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS ai_predictions (
    prediction_id          BIGSERIAL PRIMARY KEY,
    model_id               INTEGER NOT NULL REFERENCES ai_models(model_id),
    observation_id         BIGINT NOT NULL REFERENCES observations(observation_id),
    predicted_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
    prediction_type        TEXT NOT NULL,
    prediction_output      JSONB NOT NULL,
    confidence_score       NUMERIC(4,3) CHECK (confidence_score IS NULL OR (confidence_score >= 0 AND confidence_score <= 1)),
    inference_latency_ms   INTEGER CHECK (inference_latency_ms IS NULL OR inference_latency_ms >= 0),
    created_at             TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_ai_predictions_observation ON ai_predictions (observation_id);
CREATE INDEX IF NOT EXISTS idx_ai_predictions_model ON ai_predictions (model_id, predicted_at DESC);

-- ----------------------------------------------------------------------------
-- decisions — plain table, the traceability anchor
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS decisions (
    decision_id       BIGSERIAL PRIMARY KEY,
    prediction_id     BIGINT NOT NULL REFERENCES ai_predictions(prediction_id),
    robot_id          UUID NOT NULL REFERENCES robots(robot_id),
    mission_id        INTEGER REFERENCES missions(mission_id),
    safety_verdict    TEXT NOT NULL
                         CHECK (safety_verdict IN ('approved','overridden','rejected','escalated')),
    safety_notes      TEXT,
    action_taken      TEXT NOT NULL,
    action_params     JSONB NOT NULL DEFAULT '{}',
    decided_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    executed_at       TIMESTAMPTZ,
    outcome           TEXT NOT NULL DEFAULT 'pending'
                         CHECK (outcome IN ('success','failure','partial','pending')),
    outcome_notes     TEXT,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    CHECK (executed_at IS NULL OR executed_at >= decided_at)
);

CREATE INDEX IF NOT EXISTS idx_decisions_robot ON decisions (robot_id, decided_at DESC);
CREATE INDEX IF NOT EXISTS idx_decisions_prediction ON decisions (prediction_id);
CREATE INDEX IF NOT EXISTS idx_decisions_mission ON decisions (mission_id);

-- ----------------------------------------------------------------------------
-- messages — hypertable, communication reliability metrics
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS messages (
    time                TIMESTAMPTZ NOT NULL,
    message_id          BIGINT GENERATED ALWAYS AS IDENTITY,
    sender_robot_id     UUID REFERENCES robots(robot_id),
    receiver_robot_id   UUID REFERENCES robots(robot_id),
    message_type        TEXT NOT NULL
                           CHECK (message_type IN ('heartbeat','telemetry','command','ack','alert','mission_update','custom')),
    payload             JSONB,
    status               TEXT NOT NULL DEFAULT 'sent'
                           CHECK (status IN ('sent','delivered','failed','acked','timeout')),
    latency_ms          INTEGER CHECK (latency_ms IS NULL OR latency_ms >= 0),
    retry_count         SMALLINT NOT NULL DEFAULT 0 CHECK (retry_count >= 0),
    correlation_id      UUID,
    PRIMARY KEY (message_id, time),
    CHECK (sender_robot_id IS NOT NULL OR receiver_robot_id IS NOT NULL)
);

SELECT create_hypertable('messages', 'time', chunk_time_interval => INTERVAL '1 day', if_not_exists => TRUE);

CREATE INDEX IF NOT EXISTS idx_messages_sender_time ON messages (sender_robot_id, time DESC);
CREATE INDEX IF NOT EXISTS idx_messages_receiver_time ON messages (receiver_robot_id, time DESC);
CREATE INDEX IF NOT EXISTS idx_messages_correlation ON messages (correlation_id) WHERE correlation_id IS NOT NULL;

-- ----------------------------------------------------------------------------
-- robot_latest_state — always-fresh "current state per robot" view
-- (plain VIEW + LATERAL, not materialized: one indexed lookup per robot,
--  no refresh trigger needed on the hot robot_state write path)
-- ----------------------------------------------------------------------------
DROP VIEW IF EXISTS robot_latest_state;
CREATE VIEW robot_latest_state AS
SELECT
    r.robot_id,
    r.robot_code,
    r.name,
    r.status              AS robot_status,
    s.time                AS state_time,
    s.position,
    s.heading_deg,
    s.linear_velocity,
    s.angular_velocity,
    s.battery_pct,
    s.health_status,
    s.current_mission_id,
    s.raw_telemetry
FROM robots r
LEFT JOIN LATERAL (
    SELECT *
    FROM robot_state rs
    WHERE rs.robot_id = r.robot_id
    ORDER BY rs.time DESC
    LIMIT 1
) s ON true;

COMMIT;
