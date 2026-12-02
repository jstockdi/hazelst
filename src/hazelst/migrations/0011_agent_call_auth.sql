-- Which credential each Claude call used (J51): `primary` (CLAUDE_CODE_OAUTH_TOKEN) or
-- `fallback` (HAZELST_CLAUDE_FALLBACK_TOKEN, tried once after a usage limit or an
-- authentication failure on the primary). NULL on rows written before J51 (all primary).
ALTER TABLE agent_call ADD COLUMN auth TEXT;
