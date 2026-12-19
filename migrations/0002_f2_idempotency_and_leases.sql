-- Migración F2: claves únicas naturales para upserts idempotentes (ADR 0007),
-- tabla de etiquetas por llamada (call.tagged) y columnas de lease/fencing para
-- recuperación de jobs abandonados en 'processing'.
-- Debe aplicarse limpiamente sobre una base que ya ejecutó 0001_initial_schema.sql.

-- 1. Clave única natural en transfers para upserts idempotentes
ALTER TABLE transfers
    ADD CONSTRAINT uq_transfers_natural
    UNIQUE (call_id, target, transferred_at);

-- 2. Clave única natural en call_summaries (un resumen consolidado por llamada)
--    y marcas de tiempo por campo para resolver correcciones por evento más reciente
ALTER TABLE call_summaries
    ADD CONSTRAINT uq_call_summaries_call_id
    UNIQUE (call_id);

ALTER TABLE call_summaries
    ADD COLUMN IF NOT EXISTS summary_updated_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS outcome_updated_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS sentiment_updated_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS intake_key_timestamps JSONB NOT NULL DEFAULT '{}'::jsonb;

-- 3. Clave única natural en webhook_jobs (un job por evento único en webhook_events)
ALTER TABLE webhook_jobs
    ADD CONSTRAINT uq_webhook_jobs_webhook_event_id
    UNIQUE (webhook_event_id);

-- 4. Columnas de lease y fencing token en webhook_jobs para recuperar jobs
--    abandonados en 'processing' e impedir que un worker lento pise resultados
ALTER TABLE webhook_jobs
    ADD COLUMN IF NOT EXISTS locked_by TEXT,
    ADD COLUMN IF NOT EXISTS lease_token UUID,
    ADD COLUMN IF NOT EXISTS lease_expires_at TIMESTAMPTZ;

CREATE INDEX IF NOT EXISTS idx_webhook_jobs_processing_lease
    ON webhook_jobs (lease_expires_at, id)
    WHERE status = 'processing';

-- 5. Etiquetas de llamada (call.tagged) con clave única natural (call_id, tag)
--    para comprobar que dos call.tagged en el mismo segundo persisten sin pérdida
CREATE TABLE IF NOT EXISTS call_tags (
    call_id UUID NOT NULL REFERENCES calls (id) ON DELETE CASCADE,
    tag TEXT NOT NULL CHECK (length(trim(tag)) > 0),
    tagged_at TIMESTAMPTZ NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (call_id, tag)
);
