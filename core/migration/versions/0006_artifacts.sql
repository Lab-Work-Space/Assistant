-- migrate: foreign_keys=off
CREATE TABLE code_counters_new (
  kind TEXT NOT NULL CHECK (kind IN ('task','approval','lesson','artifact')),
  dept TEXT NOT NULL CHECK (length(dept) BETWEEN 2 AND 4 AND dept NOT GLOB '*[^A-Z]*'),
  last INTEGER NOT NULL CHECK (last >= 0),
  PRIMARY KEY (kind, dept)
) STRICT;
INSERT INTO code_counters_new (kind, dept, last) SELECT kind, dept, last FROM code_counters;
DROP TABLE code_counters;
ALTER TABLE code_counters_new RENAME TO code_counters;
CREATE TABLE audit_log_new (
  id        INTEGER PRIMARY KEY,
  scope     TEXT NOT NULL CHECK (scope IN ('setting','task','approval','lesson','overlay','persona','dept','mcp','artifact')),
  ref       TEXT NOT NULL CHECK (length(ref) BETWEEN 1 AND 64),
  action    TEXT NOT NULL CHECK (action IN ('set','reset','edit','cancel','escalate','override','ai_decide','decide','propose','delete','activate','rollback','hire','fire','move','add','call','refuse','request','replay','build','enable','disable','narrow')),
  field     TEXT CHECK (field IS NULL OR length(field) <= 64),
  old_value TEXT CHECK (old_value IS NULL OR length(old_value) <= 4000),
  new_value TEXT CHECK (new_value IS NULL OR length(new_value) <= 4000),
  actor     TEXT NOT NULL CHECK (actor GLOB 'discord:*' OR actor GLOB 'cli:*' OR actor GLOB 'agent:*'),
  at        TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')) CHECK (at = strftime('%Y-%m-%dT%H:%M:%fZ', at))
) STRICT;
INSERT INTO audit_log_new (id, scope, ref, action, field, old_value, new_value, actor, at)
SELECT id, scope, ref, action, field, old_value, new_value, actor, at FROM audit_log;
DROP TABLE audit_log;
ALTER TABLE audit_log_new RENAME TO audit_log;
CREATE INDEX audit_ref_idx ON audit_log (scope, ref, at);
CREATE INDEX audit_actor_idx ON audit_log (actor, action, at);
CREATE TABLE usage_events_new (
  id             INTEGER PRIMARY KEY,
  agent_id       TEXT NOT NULL,
  day            TEXT NOT NULL CHECK (day = date(day)),
  provider       TEXT NOT NULL,
  model          TEXT NOT NULL,
  purpose        TEXT NOT NULL CHECK (purpose IN ('chat','tier2','brainstorm','summary','image','tts','stt','note','artifact_build')),
  input_tokens   INTEGER NOT NULL DEFAULT 0 CHECK (input_tokens >= 0),
  output_tokens  INTEGER NOT NULL DEFAULT 0 CHECK (output_tokens >= 0),
  units          INTEGER NOT NULL DEFAULT 0 CHECK (units >= 0),
  cost_micro_usd INTEGER NOT NULL CHECK (cost_micro_usd >= 0),
  ref            TEXT,
  created_at     TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')) CHECK (created_at = strftime('%Y-%m-%dT%H:%M:%fZ', created_at))
) STRICT;
INSERT INTO usage_events_new (id, agent_id, day, provider, model, purpose, input_tokens, output_tokens, units, cost_micro_usd, ref, created_at)
SELECT id, agent_id, day, provider, model, purpose, input_tokens, output_tokens, units, cost_micro_usd, ref, created_at FROM usage_events;
DROP TABLE usage_events;
ALTER TABLE usage_events_new RENAME TO usage_events;
CREATE INDEX usage_agent_day_idx ON usage_events (agent_id, day);
CREATE TABLE artifacts (
  name            TEXT NOT NULL PRIMARY KEY CHECK (length(name) BETWEEN 2 AND 16 AND name GLOB '[a-z]*' AND name NOT GLOB '*[^a-z0-9]*'),
  type            TEXT NOT NULL CHECK (type IN ('skill','tool','mcp','plugin')),
  plugin          TEXT CHECK (plugin IS NULL OR (length(plugin) BETWEEN 2 AND 16 AND plugin GLOB '[a-z]*' AND plugin NOT GLOB '*[^a-z0-9]*')),
  dept            TEXT NOT NULL CHECK (length(dept) BETWEEN 2 AND 4 AND dept NOT GLOB '*[^A-Z]*'),
  status          TEXT NOT NULL DEFAULT 'new' CHECK (status IN ('new','enabled','disabled','changed','archived')),
  current_version INTEGER CHECK (current_version IS NULL OR current_version >= 1),
  created_by      TEXT NOT NULL CHECK (length(created_by) BETWEEN 2 AND 32 AND created_by NOT GLOB '*[^a-z0-9_-]*'),
  created_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')) CHECK (created_at = strftime('%Y-%m-%dT%H:%M:%fZ', created_at)),
  updated_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')) CHECK (updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', updated_at)),
  CHECK (status != 'enabled' OR current_version IS NOT NULL),
  CHECK (plugin IS NULL OR type != 'plugin')
) STRICT;
CREATE TABLE artifact_versions (
  id                TEXT NOT NULL PRIMARY KEY CHECK (length(id) = 36),
  code              TEXT NOT NULL UNIQUE CHECK (code GLOB 'ART-*-[0-9][0-9][0-9][0-9]*' AND length(code) <= 24),
  name              TEXT NOT NULL REFERENCES artifacts(name),
  version           INTEGER NOT NULL CHECK (version >= 1),
  status            TEXT NOT NULL DEFAULT 'building' CHECK (status IN ('building','build_failed','checks_failed','pending_approval','rejected','expired','enabling','enable_failed','approved')),
  dept              TEXT NOT NULL CHECK (length(dept) BETWEEN 2 AND 4 AND dept NOT GLOB '*[^A-Z]*'),
  requested_by      TEXT NOT NULL CHECK (length(requested_by) BETWEEN 2 AND 32 AND requested_by NOT GLOB '*[^a-z0-9_-]*'),
  purpose           TEXT NOT NULL CHECK (length(purpose) BETWEEN 10 AND 1000),
  needs             TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(needs) AND json_type(needs) = 'object' AND length(needs) <= 4000),
  origin            TEXT NOT NULL CHECK (origin IN ('discord','cli')),
  human_user_id     INTEGER,
  origin_channel_id INTEGER NOT NULL,
  origin_thread_id  INTEGER,
  job_id            TEXT CHECK (job_id IS NULL OR length(job_id) = 36),
  approval_id       TEXT CHECK (approval_id IS NULL OR length(approval_id) = 36),
  content_sha256    TEXT CHECK (content_sha256 IS NULL OR (length(content_sha256) = 64 AND content_sha256 NOT GLOB '*[^0-9a-f]*')),
  manifest          TEXT CHECK (manifest IS NULL OR (json_valid(manifest) AND json_type(manifest) = 'object')),
  granted           TEXT CHECK (granted IS NULL OR (json_valid(granted) AND json_type(granted) = 'object')),
  checks            TEXT CHECK (checks IS NULL OR json_valid(checks)),
  cost_micro_usd    INTEGER NOT NULL DEFAULT 0 CHECK (cost_micro_usd >= 0),
  error             TEXT CHECK (error IS NULL OR length(error) <= 200),
  created_at        TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')) CHECK (created_at = strftime('%Y-%m-%dT%H:%M:%fZ', created_at)),
  updated_at        TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')) CHECK (updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', updated_at)),
  UNIQUE (name, version)
) STRICT;
CREATE INDEX artifact_versions_dept_idx ON artifact_versions (dept, created_at);
CREATE INDEX artifact_versions_status_idx ON artifact_versions (status);
