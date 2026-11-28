-- migrate:up
CREATE TABLE c08_allocation.outbox (
    seq bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    event_id uuid NOT NULL UNIQUE,
    envelope jsonb NOT NULL,
    published_at timestamptz
);
CREATE INDEX c08_outbox_pending ON c08_allocation.outbox (seq)
    WHERE published_at IS NULL;

-- migrate:down
DROP TABLE c08_allocation.outbox;
