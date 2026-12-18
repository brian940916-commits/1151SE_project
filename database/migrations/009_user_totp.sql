CREATE TABLE IF NOT EXISTS user_totp (
    user_id bigint PRIMARY KEY REFERENCES users ON DELETE CASCADE,
    encrypted_secret text NOT NULL,
    setup_until timestamptz NOT NULL,
    enabled boolean NOT NULL DEFAULT false,
    last_step bigint NOT NULL DEFAULT -1,
    recovery_hash text,
    challenge_hash text UNIQUE,
    challenge_until timestamptz,
    failures integer NOT NULL DEFAULT 0,
    locked_until timestamptz
);
