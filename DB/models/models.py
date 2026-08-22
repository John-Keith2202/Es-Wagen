"""SQLAlchemy ORM models mirroring DB/DB.sql — the robotic colony schema.

Design record: DB/docs/schema.md
Traceability chain (kept as a single comment here since it spans tables):
    Decision.prediction   -> AIPrediction
    AIPrediction.model    -> AIModel
    AIPrediction.observation -> Observation
    Observation.(source_reading_id, source_reading_time) -> SensorReading (composite FK)
    SensorReading.sensor  -> Sensor
    Sensor.robot          -> Robot

These models describe the schema for the ORM layer (ingestion service, AI
pipeline, etc.) to import. The schema itself is owned by DB.sql / the Alembic
migration — if you change a table, update both, not just one.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from geoalchemy2 import Geometry
from sqlalchemy import (
    CheckConstraint,
    ForeignKey,
    ForeignKeyConstraint,
    Identity,
    Numeric,
    SmallInteger,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .base import Base

# Shared column type aliases -------------------------------------------------
Point3D = Geometry(geometry_type="POINTZ", srid=0)


class Robot(Base):
    __tablename__ = "robots"
    __table_args__ = (
        CheckConstraint(
            "status IN ('offline','idle','active','charging','error','decommissioned')",
            name="ck_robots_status",
        ),
    )

    robot_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default="gen_random_uuid()"
    )
    robot_code: Mapped[str] = mapped_column(unique=True)
    name: Mapped[str]
    hardware_type: Mapped[str] = mapped_column(server_default="ESP32-S3")
    firmware_version: Mapped[str | None]
    capabilities: Mapped[dict] = mapped_column(JSONB, server_default="{}")
    status: Mapped[str] = mapped_column(server_default="offline")
    registered_at: Mapped[datetime] = mapped_column(server_default="now()")
    last_seen_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(server_default="now()")
    updated_at: Mapped[datetime] = mapped_column(server_default="now()")

    sensors: Mapped[list["Sensor"]] = relationship(back_populates="robot")
    states: Mapped[list["RobotState"]] = relationship(back_populates="robot")


class Mission(Base):
    __tablename__ = "missions"
    __table_args__ = (
        CheckConstraint(
            "mission_type IN ('explore','patrol','return_to_base','resource_collection','recharge','follow','idle_hold','custom')",
            name="ck_missions_type",
        ),
        CheckConstraint("priority BETWEEN 1 AND 10", name="ck_missions_priority"),
        CheckConstraint(
            "status IN ('pending','assigned','in_progress','completed','failed','aborted')",
            name="ck_missions_status",
        ),
        CheckConstraint(
            "completed_at IS NULL OR started_at IS NULL OR completed_at >= started_at",
            name="ck_missions_completed_after_started",
        ),
    )

    mission_id: Mapped[int] = mapped_column(primary_key=True)
    mission_type: Mapped[str]
    priority: Mapped[int] = mapped_column(SmallInteger, server_default="5")
    status: Mapped[str] = mapped_column(server_default="pending")
    assigned_robot_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("robots.robot_id")
    )
    parameters: Mapped[dict] = mapped_column(JSONB, server_default="{}")
    created_at: Mapped[datetime] = mapped_column(server_default="now()")
    started_at: Mapped[datetime | None]
    completed_at: Mapped[datetime | None]
    created_by: Mapped[str] = mapped_column(server_default="central_planner")


class RobotState(Base):
    """Hypertable — partitioned on `time`. One row per telemetry tick per robot."""

    __tablename__ = "robot_state"
    __table_args__ = (
        CheckConstraint(
            "heading_deg IS NULL OR (heading_deg >= 0 AND heading_deg <= 360)",
            name="ck_robot_state_heading",
        ),
        CheckConstraint(
            "battery_pct IS NULL OR (battery_pct >= 0 AND battery_pct <= 100)",
            name="ck_robot_state_battery",
        ),
        CheckConstraint(
            "health_status IN ('ok','degraded','critical','fault')",
            name="ck_robot_state_health",
        ),
    )

    time: Mapped[datetime] = mapped_column(primary_key=True)
    robot_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("robots.robot_id"), primary_key=True
    )
    position = mapped_column(Point3D, nullable=True)
    heading_deg: Mapped[float | None]
    linear_velocity: Mapped[float | None]
    angular_velocity: Mapped[float | None]
    battery_pct: Mapped[float | None] = mapped_column(Numeric(5, 2))
    health_status: Mapped[str] = mapped_column(server_default="ok")
    current_mission_id: Mapped[int | None] = mapped_column(ForeignKey("missions.mission_id"))
    raw_telemetry: Mapped[dict | None] = mapped_column(JSONB)

    robot: Mapped["Robot"] = relationship(back_populates="states")


class Sensor(Base):
    __tablename__ = "sensors"
    __table_args__ = (
        CheckConstraint(
            "sensor_type IN ('ultrasonic','infrared','imu','camera','lidar','temperature','humidity','gas','current','voltage','encoder','gps','other')",
            name="ck_sensors_type",
        ),
    )

    sensor_id: Mapped[int] = mapped_column(primary_key=True)
    robot_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("robots.robot_id"))
    sensor_type: Mapped[str]
    model: Mapped[str | None]
    default_unit: Mapped[str]
    calibration_data: Mapped[dict] = mapped_column(JSONB, server_default="{}")
    calibration_date: Mapped[datetime | None]
    mount_offset: Mapped[dict | None] = mapped_column(JSONB)
    is_active: Mapped[bool] = mapped_column(server_default="true")
    created_at: Mapped[datetime] = mapped_column(server_default="now()")
    updated_at: Mapped[datetime] = mapped_column(server_default="now()")

    robot: Mapped["Robot"] = relationship(back_populates="sensors")
    readings: Mapped[list["SensorReading"]] = relationship(back_populates="sensor")


class SensorReading(Base):
    """Hypertable — partitioned on `time`. Never overwritten, never deleted;
    quality_flag / confidence_score / validation_status annotate trust instead."""

    __tablename__ = "sensor_readings"
    __table_args__ = (
        # (reading_id, time) uniqueness comes from the composite primary key
        # below — not repeated here as a separate constraint, so it matches
        # DB.sql exactly and doesn't show up as a phantom diff under
        # `alembic revision --autogenerate`.
        CheckConstraint(
            "quality_flag IN ('ok','anomalous','out_of_range','sensor_fault','noisy','stale')",
            name="ck_sensor_readings_quality",
        ),
        CheckConstraint(
            "confidence_score >= 0 AND confidence_score <= 1",
            name="ck_sensor_readings_confidence",
        ),
        CheckConstraint(
            "validation_status IN ('unvalidated','validated','rejected')",
            name="ck_sensor_readings_validation_status",
        ),
    )

    time: Mapped[datetime] = mapped_column(primary_key=True)
    reading_id: Mapped[int] = mapped_column(Identity(always=True), primary_key=True)
    sensor_id: Mapped[int] = mapped_column(ForeignKey("sensors.sensor_id"))
    robot_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("robots.robot_id"))
    raw_value: Mapped[float]
    unit: Mapped[str]
    quality_flag: Mapped[str] = mapped_column(server_default="ok")
    confidence_score: Mapped[float] = mapped_column(Numeric(4, 3), server_default="1.0")
    validation_status: Mapped[str] = mapped_column(server_default="unvalidated")
    validated_at: Mapped[datetime | None]
    validated_by: Mapped[str | None]
    metadata_: Mapped[dict | None] = mapped_column("metadata", JSONB)

    sensor: Mapped["Sensor"] = relationship(back_populates="readings")


class Observation(Base):
    """A validated reading promoted to meaning ("something was detected"),
    not a raw measurement. See DB/docs/schema.md § "Observations and resources"."""

    __tablename__ = "observations"
    __table_args__ = (
        ForeignKeyConstraint(
            ["source_reading_id", "source_reading_time"],
            ["sensor_readings.reading_id", "sensor_readings.time"],
            name="fk_observations_source_reading",
        ),
    )

    observation_id: Mapped[int] = mapped_column(primary_key=True)
    robot_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("robots.robot_id"))
    mission_id: Mapped[int | None] = mapped_column(ForeignKey("missions.mission_id"))
    source_reading_id: Mapped[int]
    source_reading_time: Mapped[datetime]
    observation_type: Mapped[str]
    observed_at: Mapped[datetime] = mapped_column(server_default="now()")
    location = mapped_column(Point3D, nullable=True)
    description: Mapped[str | None]
    derived_metrics: Mapped[dict | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(server_default="now()")


class Resource(Base):
    __tablename__ = "resources"
    __table_args__ = (
        CheckConstraint(
            "resource_type IN ('water','mineral','energy_source','obstacle','charging_station','landmark','unknown')",
            name="ck_resources_type",
        ),
        CheckConstraint("confidence >= 0 AND confidence <= 1", name="ck_resources_confidence"),
        CheckConstraint(
            "status IN ('detected','confirmed','depleted','false_positive')",
            name="ck_resources_status",
        ),
    )

    resource_id: Mapped[int] = mapped_column(primary_key=True)
    observation_id: Mapped[int] = mapped_column(ForeignKey("observations.observation_id"))
    resource_type: Mapped[str]
    confidence: Mapped[float] = mapped_column(Numeric(4, 3))
    location = mapped_column(Point3D, nullable=True)
    estimated_quantity: Mapped[float | None] = mapped_column(Numeric)
    status: Mapped[str] = mapped_column(server_default="detected")
    metadata_: Mapped[dict | None] = mapped_column("metadata", JSONB)
    created_at: Mapped[datetime] = mapped_column(server_default="now()")
    updated_at: Mapped[datetime] = mapped_column(server_default="now()")


class AIModel(Base):
    """Model registry / governance: TRAINING -> CANDIDATE -> VALIDATED ->
    STAGING -> PRODUCTION happens in application logic; deployment_status
    here tracks the coarse-grained state the database needs to enforce
    "never let a model promote itself"."""

    __tablename__ = "ai_models"
    __table_args__ = (
        UniqueConstraint("name", "version", name="uq_ai_models_name_version"),
        CheckConstraint(
            "deployment_status IN ('staged','deployed','deprecated','archived')",
            name="ck_ai_models_deployment_status",
        ),
    )

    model_id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str]
    version: Mapped[str]
    dataset_version: Mapped[str]
    training_params: Mapped[dict] = mapped_column(JSONB, server_default="{}")
    training_date: Mapped[datetime | None]
    validation_metrics: Mapped[dict] = mapped_column(JSONB, server_default="{}")
    deployment_status: Mapped[str] = mapped_column(server_default="staged")
    deployed_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(server_default="now()")


class AIPrediction(Base):
    __tablename__ = "ai_predictions"
    __table_args__ = (
        CheckConstraint(
            "confidence_score IS NULL OR (confidence_score >= 0 AND confidence_score <= 1)",
            name="ck_ai_predictions_confidence",
        ),
        CheckConstraint(
            "inference_latency_ms IS NULL OR inference_latency_ms >= 0",
            name="ck_ai_predictions_latency",
        ),
    )

    prediction_id: Mapped[int] = mapped_column(primary_key=True)
    model_id: Mapped[int] = mapped_column(ForeignKey("ai_models.model_id"))
    observation_id: Mapped[int] = mapped_column(ForeignKey("observations.observation_id"))
    predicted_at: Mapped[datetime] = mapped_column(server_default="now()")
    prediction_type: Mapped[str]
    prediction_output: Mapped[dict] = mapped_column(JSONB)
    confidence_score: Mapped[float | None] = mapped_column(Numeric(4, 3))
    inference_latency_ms: Mapped[int | None]
    created_at: Mapped[datetime] = mapped_column(server_default="now()")


class Decision(Base):
    """The traceability anchor: SENSORS -> PREDICTION -> DECISION -> ACTION
    -> OUTCOME. safety_verdict is the deterministic-safety-layer checkpoint —
    the AI proposes, this table records whether an independent check
    approved/overrode/rejected/escalated it before the robot ever acted."""

    __tablename__ = "decisions"
    __table_args__ = (
        CheckConstraint(
            "safety_verdict IN ('approved','overridden','rejected','escalated')",
            name="ck_decisions_safety_verdict",
        ),
        CheckConstraint(
            "outcome IN ('success','failure','partial','pending')",
            name="ck_decisions_outcome",
        ),
        CheckConstraint(
            "executed_at IS NULL OR executed_at >= decided_at",
            name="ck_decisions_executed_after_decided",
        ),
    )

    decision_id: Mapped[int] = mapped_column(primary_key=True)
    prediction_id: Mapped[int] = mapped_column(ForeignKey("ai_predictions.prediction_id"))
    robot_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("robots.robot_id"))
    mission_id: Mapped[int | None] = mapped_column(ForeignKey("missions.mission_id"))
    safety_verdict: Mapped[str]
    safety_notes: Mapped[str | None]
    action_taken: Mapped[str]
    action_params: Mapped[dict] = mapped_column(JSONB, server_default="{}")
    decided_at: Mapped[datetime] = mapped_column(server_default="now()")
    executed_at: Mapped[datetime | None]
    outcome: Mapped[str] = mapped_column(server_default="pending")
    outcome_notes: Mapped[str | None]
    created_at: Mapped[datetime] = mapped_column(server_default="now()")


class Message(Base):
    """Hypertable — partitioned on `time`. Communication reliability metrics
    (latency_ms, retry_count, status) live here so network health is
    queryable the same way sensor health is."""

    __tablename__ = "messages"
    __table_args__ = (
        CheckConstraint(
            "message_type IN ('heartbeat','telemetry','command','ack','alert','mission_update','custom')",
            name="ck_messages_type",
        ),
        CheckConstraint(
            "status IN ('sent','delivered','failed','acked','timeout')",
            name="ck_messages_status",
        ),
        CheckConstraint("latency_ms IS NULL OR latency_ms >= 0", name="ck_messages_latency"),
        CheckConstraint("retry_count >= 0", name="ck_messages_retry_count"),
        CheckConstraint(
            "sender_robot_id IS NOT NULL OR receiver_robot_id IS NOT NULL",
            name="ck_messages_has_a_side",
        ),
    )

    time: Mapped[datetime] = mapped_column(primary_key=True)
    message_id: Mapped[int] = mapped_column(Identity(always=True), primary_key=True)
    sender_robot_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("robots.robot_id")
    )
    receiver_robot_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("robots.robot_id")
    )
    message_type: Mapped[str]
    payload: Mapped[dict | None] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(server_default="sent")
    latency_ms: Mapped[int | None]
    retry_count: Mapped[int] = mapped_column(SmallInteger, server_default="0")
    correlation_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
