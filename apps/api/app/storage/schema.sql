CREATE SCHEMA IF NOT EXISTS support_chat;

CREATE TABLE IF NOT EXISTS support_chat.conversations (
    conversation_id text PRIMARY KEY,
    messages jsonb NOT NULL DEFAULT '[]',
    requirements jsonb NOT NULL DEFAULT '{}',
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS support_chat.turns (
    request_id text PRIMARY KEY,
    original_input jsonb NOT NULL,
    conversation_id text NOT NULL REFERENCES support_chat.conversations,
    message_id text NOT NULL UNIQUE,
    response jsonb NOT NULL,
    trace jsonb NOT NULL,
    usage jsonb NOT NULL,
    latency_ms integer NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS support_chat.manager_requests (
    manager_request_id text PRIMARY KEY,
    request_id text NOT NULL UNIQUE,
    original_input jsonb NOT NULL,
    conversation_id text NOT NULL REFERENCES support_chat.conversations,
    snapshot jsonb NOT NULL,
    status text NOT NULL DEFAULT 'saved' CHECK (status = 'saved'),
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS support_chat.turn_failures (
    failure_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    request_id text NOT NULL,
    error_code text NOT NULL,
    trace jsonb NOT NULL,
    usage jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);

ALTER TABLE support_chat.conversations ADD COLUMN IF NOT EXISTS mode text NOT NULL
    DEFAULT 'bot' CHECK (mode IN ('bot', 'operator'));

UPDATE support_chat.conversations AS c SET mode = 'operator'
WHERE mode = 'bot' AND EXISTS (
    SELECT 1 FROM support_chat.manager_requests AS r WHERE r.conversation_id = c.conversation_id
);

CREATE INDEX IF NOT EXISTS conversations_mode_updated_idx
    ON support_chat.conversations (mode, updated_at DESC, conversation_id);

CREATE TABLE IF NOT EXISTS support_chat.operator_replies (
    request_id text PRIMARY KEY,
    conversation_id text NOT NULL REFERENCES support_chat.conversations,
    original_input jsonb NOT NULL,
    message_id text NOT NULL UNIQUE,
    response jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);
