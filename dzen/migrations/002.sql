CREATE TABLE usage (
 id INTEGER PRIMARY KEY,
 provider TEXT NOT NULL,
 model TEXT NOT NULL,
 task TEXT NOT NULL,
 started INTEGER NOT NULL,
 outcome TEXT NOT NULL DEFAULT 'reserved',
 tokens INTEGER NOT NULL DEFAULT 0,
 cooldown INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX usage_limits ON usage(provider,started);
