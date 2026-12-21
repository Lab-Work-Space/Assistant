CREATE TABLE gap_groups (
  id          INTEGER PRIMARY KEY,
  slug        TEXT NOT NULL UNIQUE CHECK (length(slug) BETWEEN 3 AND 40 AND slug GLOB '[a-z]*' AND slug NOT GLOB '*[^a-z0-9-]*'),
  kind        TEXT NOT NULL CHECK (kind IN ('tool','bug','access')),
  status      TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open','building','shipped','live','failed','parked','dismissed')),
  attempts    INTEGER NOT NULL DEFAULT 0 CHECK (attempts BETWEEN 0 AND 1000),
  code        TEXT CHECK (code IS NULL OR (code GLOB 'CT-*-[0-9][0-9][0-9][0-9]*' AND length(code) <= 24)),
  signal_key  TEXT UNIQUE CHECK (signal_key IS NULL OR (length(signal_key) BETWEEN 5 AND 160 AND signal_key NOT GLOB '*[^A-Za-z0-9_.:-]*')),
  note        TEXT CHECK (note IS NULL OR length(note) <= 200),
  created_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')) CHECK (created_at = strftime('%Y-%m-%dT%H:%M:%fZ', created_at)),
  updated_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')) CHECK (updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', updated_at)),
  CHECK (status NOT IN ('building','shipped','live') OR code IS NOT NULL),
  CHECK (signal_key IS NULL OR (kind = 'bug' AND slug GLOB 'sig-*')),
  CHECK (signal_key IS NOT NULL OR slug NOT GLOB 'sig-*')
) STRICT;
CREATE TABLE gaps (
  id           INTEGER PRIMARY KEY,
  group_id     INTEGER REFERENCES gap_groups (id),
  kind         TEXT NOT NULL CHECK (kind IN ('tool','bug','access')),
  source       TEXT NOT NULL CHECK (source IN ('agent','tool_fail','log_error')),
  need         TEXT NOT NULL CHECK (length(need) BETWEEN 1 AND 200),
  example      TEXT CHECK (example IS NULL OR length(example) BETWEEN 1 AND 1000),
  persona      TEXT CHECK (persona IS NULL OR (length(persona) BETWEEN 2 AND 32 AND persona NOT GLOB '*[^a-z0-9_-]*')),
  dept         TEXT CHECK (dept IS NULL OR (length(dept) BETWEEN 2 AND 4 AND dept NOT GLOB '*[^A-Z]*')),
  channel_id   INTEGER CHECK (channel_id IS NULL OR channel_id >= 1),
  thread_id    INTEGER CHECK (thread_id IS NULL OR thread_id >= 1),
  requester_id INTEGER CHECK (requester_id IS NULL OR requester_id >= 1),
  is_founder   INTEGER NOT NULL DEFAULT 0 CHECK (is_founder IN (0,1)),
  run_trigger  TEXT NOT NULL CHECK (length(run_trigger) BETWEEN 3 AND 32 AND run_trigger NOT GLOB '*[^a-z_]*'),
  tainted      INTEGER NOT NULL CHECK (tainted IN (0,1)),
  signal_key   TEXT CHECK (signal_key IS NULL OR (length(signal_key) BETWEEN 5 AND 160 AND signal_key NOT GLOB '*[^A-Za-z0-9_.:-]*')),
  notified     INTEGER NOT NULL DEFAULT 0 CHECK (notified IN (0,1)),
  created_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')) CHECK (created_at = strftime('%Y-%m-%dT%H:%M:%fZ', created_at)),
  CHECK ((source = 'agent') = (signal_key IS NULL)),
  CHECK (source = 'agent' OR (kind = 'bug' AND tainted = 0 AND is_founder = 0 AND requester_id IS NULL AND persona IS NULL AND example IS NULL AND channel_id IS NULL AND run_trigger = 'signal')),
  CHECK (source <> 'agent' OR (persona IS NOT NULL AND channel_id IS NOT NULL AND run_trigger <> 'signal')),
  CHECK (tainted = 1 OR source <> 'agent' OR run_trigger = 'human_message')
) STRICT;
CREATE INDEX gaps_group_idx ON gaps (group_id);
CREATE INDEX gaps_open_idx ON gaps (tainted, group_id, created_at);
CREATE INDEX gaps_signal_idx ON gaps (signal_key, created_at);
CREATE INDEX gaps_requester_idx ON gaps (requester_id, created_at);
CREATE TABLE gap_tasks (
  code       TEXT NOT NULL PRIMARY KEY CHECK (code GLOB 'CT-*-[0-9][0-9][0-9][0-9]*' AND length(code) <= 24),
  group_id   INTEGER NOT NULL REFERENCES gap_groups (id),
  origin     TEXT NOT NULL CHECK (origin IN ('self_grow','gap_build')),
  day        TEXT NOT NULL CHECK (length(day) = 10 AND day = date(day)),
  gap_ids    TEXT NOT NULL CHECK (json_valid(gap_ids) AND json_type(gap_ids) = 'array' AND json_array_length(gap_ids) BETWEEN 1 AND 50),
  notify_ids TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(notify_ids) AND json_type(notify_ids) = 'array' AND json_array_length(notify_ids) BETWEEN 0 AND 50),
  followups  INTEGER NOT NULL DEFAULT 0 CHECK (followups IN (0,1)),
  created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')) CHECK (created_at = strftime('%Y-%m-%dT%H:%M:%fZ', created_at)),
  CHECK (origin = 'self_grow' OR followups = 0)
) STRICT;
CREATE INDEX gap_tasks_day_idx ON gap_tasks (origin, day);
CREATE INDEX gap_tasks_group_idx ON gap_tasks (group_id);
CREATE TABLE grow_runs (
  day         TEXT NOT NULL PRIMARY KEY CHECK (length(day) = 10 AND day = date(day)),
  status      TEXT NOT NULL DEFAULT 'running' CHECK (status IN ('running','done','skipped','failed')),
  reason      TEXT CHECK (reason IS NULL OR (length(reason) BETWEEN 1 AND 40 AND reason NOT GLOB '*[^a-z_]*')),
  run_id      TEXT CHECK (run_id IS NULL OR (length(run_id) = 32 AND run_id NOT GLOB '*[^0-9a-f]*')),
  started_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')) CHECK (started_at = strftime('%Y-%m-%dT%H:%M:%fZ', started_at)),
  finished_at TEXT CHECK (finished_at IS NULL OR finished_at = strftime('%Y-%m-%dT%H:%M:%fZ', finished_at)),
  CHECK ((status = 'running') = (finished_at IS NULL))
) STRICT;
CREATE TABLE self_tool_trust (
  name       TEXT NOT NULL PRIMARY KEY CHECK (length(name) BETWEEN 2 AND 16 AND name GLOB '[a-z]*' AND name NOT GLOB '*[^a-z0-9]*'),
  code       TEXT NOT NULL CHECK (code GLOB 'CT-*-[0-9][0-9][0-9][0-9]*' AND length(code) <= 24),
  origin     TEXT NOT NULL CHECK (origin IN ('founder_task','gap_build')),
  created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')) CHECK (created_at = strftime('%Y-%m-%dT%H:%M:%fZ', created_at))
) STRICT;
