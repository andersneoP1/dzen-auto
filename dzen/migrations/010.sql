ALTER TABLE usage ADD COLUMN scope TEXT NOT NULL DEFAULT '';
CREATE INDEX usage_scope ON usage(scope,provider,task);
CREATE TABLE trials (
 provider TEXT NOT NULL,
 prompt_sha256 TEXT NOT NULL,
 route TEXT NOT NULL,
 result TEXT NOT NULL CHECK(json_valid(result)),
 PRIMARY KEY(provider,prompt_sha256,route)
);
