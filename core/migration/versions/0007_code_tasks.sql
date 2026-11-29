-- migrate: foreign_keys=off
CREATE TABLE code_counters_new (
  kind TEXT NOT NULL CHECK (kind IN ('task','approval','lesson','artifact','code')),
  dept TEXT NOT NULL CHECK (length(dept) BETWEEN 2 AND 4 AND dept NOT GLOB '*[^A-Z]*'),
  last INTEGER NOT NULL CHECK (last >= 0),
  PRIMARY KEY (kind, dept)
) STRICT;
INSERT INTO code_counters_new (kind, dept, last) SELECT kind, dept, last FROM code_counters;
DROP TABLE code_counters;
ALTER TABLE code_counters_new RENAME TO code_counters;
CREATE TABLE audit_log_new (
  id        INTEGER PRIMARY KEY,
  scope     TEXT NOT NULL CHECK (scope IN ('setting','task','approval','lesson','overlay','persona','dept','mcp','artifact','code')),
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
  purpose        TEXT NOT NULL CHECK (purpose IN ('chat','tier2','brainstorm','summary','image','tts','stt','note','artifact_build','code_task')),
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
CREATE TABLE code_tasks (
  code              TEXT NOT NULL PRIMARY KEY CHECK (code GLOB 'CT-*-[0-9][0-9][0-9][0-9]*' AND length(code) <= 24),
  dept              TEXT NOT NULL CHECK (length(dept) BETWEEN 2 AND 4 AND dept NOT GLOB '*[^A-Z]*'),
  requested_by      TEXT NOT NULL CHECK (length(requested_by) BETWEEN 2 AND 32 AND requested_by NOT GLOB '*[^a-z0-9_-]*'),
  last_requested_by TEXT NOT NULL CHECK (length(last_requested_by) BETWEEN 2 AND 32 AND last_requested_by NOT GLOB '*[^a-z0-9_-]*'),
  owner             TEXT NOT NULL CHECK (length(owner) BETWEEN 1 AND 39),
  repo              TEXT NOT NULL CHECK (length(repo) BETWEEN 1 AND 100),
  base              TEXT NOT NULL CHECK (length(base) BETWEEN 1 AND 100),
  default_branch    TEXT CHECK (default_branch IS NULL OR length(default_branch) BETWEEN 1 AND 255),
  branch            TEXT NOT NULL UNIQUE CHECK (branch GLOB 'ai/ct-*' AND length(branch) <= 80),
  goal              TEXT NOT NULL CHECK (length(goal) BETWEEN 10 AND 4000),
  status            TEXT NOT NULL DEFAULT 'cloning' CHECK (status IN ('cloning','running','shipping','open','failed','cancelled','closed','swept')),
  error             TEXT CHECK (error IS NULL OR length(error) <= 200),
  runs              INTEGER NOT NULL DEFAULT 1 CHECK (runs >= 1),
  job_id            TEXT CHECK (job_id IS NULL OR length(job_id) = 36),
  head_sha          TEXT CHECK (head_sha IS NULL OR (length(head_sha) = 40 AND head_sha NOT GLOB '*[^0-9a-f]*')),
  pushed_sha        TEXT CHECK (pushed_sha IS NULL OR (length(pushed_sha) = 40 AND pushed_sha NOT GLOB '*[^0-9a-f]*')),
  pr_number         INTEGER CHECK (pr_number IS NULL OR pr_number >= 1),
  pr_url            TEXT CHECK (pr_url IS NULL OR (pr_url GLOB 'https://github.com/*' AND length(pr_url) <= 300)),
  cost_micro_usd    INTEGER NOT NULL DEFAULT 0 CHECK (cost_micro_usd >= 0),
  origin            TEXT NOT NULL CHECK (origin IN ('discord','cli')),
  human_user_id     INTEGER,
  origin_channel_id INTEGER NOT NULL,
  origin_thread_id  INTEGER,
  created_at        TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')) CHECK (created_at = strftime('%Y-%m-%dT%H:%M:%fZ', created_at)),
  updated_at        TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')) CHECK (updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', updated_at)),
  activity_at       TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')) CHECK (activity_at = strftime('%Y-%m-%dT%H:%M:%fZ', activity_at))
) STRICT;
CREATE INDEX code_tasks_dept_idx ON code_tasks (dept, created_at);
CREATE INDEX code_tasks_status_idx ON code_tasks (status);
