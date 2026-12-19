-- Migración inicial F1: modelo de dominio compartido, Carril A y tablas base de Carril B.
-- Todas las marcas de tiempo usan TIMESTAMPTZ (con zona horaria).

CREATE TABLE IF NOT EXISTS calls (
    id UUID PRIMARY KEY,
    source TEXT NOT NULL CHECK (source IN ('browser_agent', 'aircall')),
    direction TEXT NOT NULL CHECK (direction IN ('inbound', 'outbound')),
    status TEXT NOT NULL CHECK (
        status IN ('created', 'ringing', 'answered', 'transferred', 'hungup', 'ended', 'missed')
    ),
    external_call_id TEXT,
    ai_voice_agent_session_id TEXT,
    caller_masked TEXT,
    started_at TIMESTAMPTZ NOT NULL,
    answered_at TIMESTAMPTZ,
    ended_at TIMESTAMPTZ,
    duration_seconds INTEGER CHECK (duration_seconds IS NULL OR duration_seconds >= 0),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT calls_ended_after_started CHECK (ended_at IS NULL OR ended_at >= started_at),
    CONSTRAINT calls_answered_after_started CHECK (answered_at IS NULL OR answered_at >= started_at)
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_calls_source_external_id
    ON calls (source, external_call_id)
    WHERE external_call_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS transfers (
    id UUID PRIMARY KEY,
    call_id UUID NOT NULL REFERENCES calls (id) ON DELETE CASCADE,
    reason TEXT NOT NULL,
    target TEXT NOT NULL,
    transferred_at TIMESTAMPTZ NOT NULL,
    context_summary TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_transfers_call_id ON transfers (call_id);

CREATE TABLE IF NOT EXISTS call_summaries (
    id UUID PRIMARY KEY,
    call_id UUID NOT NULL REFERENCES calls (id) ON DELETE CASCADE,
    summary_text TEXT NOT NULL,
    outcome TEXT NOT NULL,
    intake_data JSONB NOT NULL DEFAULT '{}'::jsonb,
    sentiment TEXT,
    topics JSONB NOT NULL DEFAULT '[]'::jsonb,
    action_items JSONB NOT NULL DEFAULT '[]'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_call_summaries_call_id ON call_summaries (call_id);

-- Entidades específicas de Carril A (ADR 0001)
CREATE TABLE IF NOT EXISTS turns (
    id UUID PRIMARY KEY,
    call_id UUID NOT NULL REFERENCES calls (id) ON DELETE CASCADE,
    sequence_number INTEGER NOT NULL CHECK (sequence_number >= 1),
    speaker TEXT NOT NULL CHECK (speaker IN ('caller', 'agent', 'system')),
    transcript TEXT NOT NULL,
    started_at TIMESTAMPTZ NOT NULL,
    ended_at TIMESTAMPTZ,
    stt_ms INTEGER CHECK (stt_ms IS NULL OR stt_ms >= 0),
    llm_ttft_ms INTEGER CHECK (llm_ttft_ms IS NULL OR llm_ttft_ms >= 0),
    tts_ttfa_ms INTEGER CHECK (tts_ttfa_ms IS NULL OR tts_ttfa_ms >= 0),
    mouth_to_ear_ms INTEGER CHECK (mouth_to_ear_ms IS NULL OR mouth_to_ear_ms >= 0),
    UNIQUE (call_id, sequence_number)
);

CREATE TABLE IF NOT EXISTS tool_calls (
    id UUID PRIMARY KEY,
    call_id UUID NOT NULL REFERENCES calls (id) ON DELETE CASCADE,
    turn_id UUID REFERENCES turns (id) ON DELETE SET NULL,
    tool_name TEXT NOT NULL,
    arguments JSONB NOT NULL DEFAULT '{}'::jsonb,
    result JSONB,
    status TEXT NOT NULL CHECK (status IN ('pending', 'succeeded', 'failed')),
    started_at TIMESTAMPTZ NOT NULL,
    duration_ms INTEGER CHECK (duration_ms IS NULL OR duration_ms >= 0)
);

CREATE INDEX IF NOT EXISTS idx_tool_calls_call_id ON tool_calls (call_id);

-- Tablas base de webhooks y cola transaccional en Postgres (ADR 0007, usadas a partir de F2)
CREATE TABLE IF NOT EXISTS webhook_events (
    id UUID PRIMARY KEY,
    resource TEXT NOT NULL,
    event TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    event_timestamp BIGINT NOT NULL,
    payload_sha256 CHAR(64) NOT NULL,
    raw_payload_redacted JSONB NOT NULL,
    is_anomaly BOOLEAN NOT NULL DEFAULT FALSE,
    received_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_webhook_events_dedup
        UNIQUE (resource, event, entity_id, event_timestamp, payload_sha256)
);

CREATE INDEX IF NOT EXISTS idx_webhook_events_short_key
    ON webhook_events (resource, event, entity_id, event_timestamp);

CREATE TABLE IF NOT EXISTS webhook_jobs (
    id BIGSERIAL PRIMARY KEY,
    webhook_event_id UUID NOT NULL REFERENCES webhook_events (id) ON DELETE CASCADE,
    status TEXT NOT NULL DEFAULT 'pending' CHECK (
        status IN ('pending', 'processing', 'completed', 'failed')
    ),
    attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    max_attempts INTEGER NOT NULL DEFAULT 5 CHECK (max_attempts >= 1),
    next_attempt_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_error TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_webhook_jobs_pending
    ON webhook_jobs (next_attempt_at, id)
    WHERE status = 'pending';
