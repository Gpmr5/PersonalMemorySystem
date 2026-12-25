CREATE TABLE IF NOT EXISTS memories (
    id uuid PRIMARY KEY,
    kind text NOT NULL CHECK (kind IN ('profile', 'interest', 'goal', 'conversation')),
    title text NOT NULL CHECK (char_length(title) BETWEEN 1 AND 160),
    content text NOT NULL CHECK (char_length(content) BETWEEN 1 AND 4000),
    version integer NOT NULL DEFAULT 1 CHECK (version >= 1),
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS memories_recent_idx ON memories (updated_at DESC, id DESC);

CREATE TABLE IF NOT EXISTS memory_sessions (
    id uuid PRIMARY KEY,
    created_at timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz NOT NULL,
    closed_at timestamptz,
    CHECK (expires_at > created_at)
);

CREATE INDEX IF NOT EXISTS memory_sessions_expiry_idx ON memory_sessions (expires_at);

CREATE TABLE IF NOT EXISTS memory_turns (
    session_id uuid NOT NULL REFERENCES memory_sessions (id) ON DELETE CASCADE,
    id uuid NOT NULL,
    position bigint GENERATED ALWAYS AS IDENTITY UNIQUE,
    role text NOT NULL CHECK (role IN ('user', 'assistant')),
    content text NOT NULL CHECK (char_length(content) BETWEEN 1 AND 4000),
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (session_id, id)
);

CREATE INDEX IF NOT EXISTS memory_turns_recent_idx
    ON memory_turns (session_id, position DESC);

CREATE TABLE IF NOT EXISTS memory_proposals (
    id uuid PRIMARY KEY,
    session_id uuid NOT NULL,
    turn_id uuid NOT NULL,
    operation text NOT NULL CHECK (operation IN ('create', 'update', 'delete')),
    status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'applied', 'rejected')),
    memory_id uuid,
    expected_version integer,
    proposed_kind text,
    proposed_title text,
    proposed_content text,
    UNIQUE (session_id, turn_id),
    FOREIGN KEY (session_id, turn_id) REFERENCES memory_turns (session_id, id) ON DELETE CASCADE
);
