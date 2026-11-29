-- migrate: foreign_keys=off
CREATE TABLE audit_log_new (
  id        INTEGER PRIMARY KEY,
  scope     TEXT NOT NULL CHECK (scope IN ('setting','task','approval','lesson','overlay','persona','dept','mcp','artifact','code','tool')),
  ref       TEXT NOT NULL CHECK (length(ref) BETWEEN 1 AND 64),
  action    TEXT NOT NULL CHECK (action IN ('set','reset','edit','cancel','escalate','override','ai_decide','decide','propose','delete','activate','rollback','hire','fire','move','add','call','refuse','request','replay','build','enable','disable','narrow','push')),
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
  purpose        TEXT NOT NULL CHECK (purpose IN ('chat','tier2','brainstorm','summary','image','tts','stt','note','artifact_build','code_task','vision')),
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
