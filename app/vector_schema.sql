CREATE TABLE IF NOT EXISTS memory_embeddings (
    memory_id uuid PRIMARY KEY REFERENCES memories (id) ON DELETE CASCADE,
    memory_version integer NOT NULL,
    model_version text NOT NULL,
    embedding vector(384) NOT NULL
);
