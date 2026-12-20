-- migrate: foreign_keys=off
CREATE TABLE personas_runtime_new (
  id         TEXT NOT NULL PRIMARY KEY CHECK (length(id) BETWEEN 2 AND 32 AND id GLOB '[a-z]*' AND id NOT GLOB '*[^a-z0-9_-]*'),
  kind       TEXT NOT NULL CHECK (kind IN ('hired','override')),
  name       TEXT CHECK (name IS NULL OR length(name) BETWEEN 1 AND 80),
  aliases    TEXT CHECK (aliases IS NULL OR (json_valid(aliases) AND json_type(aliases) = 'array' AND json_array_length(aliases) BETWEEN 1 AND 10)),
  role       TEXT CHECK (role IS NULL OR length(role) BETWEEN 1 AND 300),
  model      TEXT CHECK (model IS NULL OR length(model) BETWEEN 3 AND 80),
  dept       TEXT CHECK (dept IS NULL OR (length(dept) BETWEEN 2 AND 32 AND dept GLOB '[a-z]*' AND dept NOT GLOB '*[^a-z0-9_-]*')),
  status     TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','fired')),
  updated_by TEXT NOT NULL CHECK (updated_by GLOB 'discord:*' OR updated_by GLOB 'cli:*'),
  created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')) CHECK (created_at = strftime('%Y-%m-%dT%H:%M:%fZ', created_at)),
  updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')) CHECK (updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', updated_at)),
  ov_name    TEXT CHECK (ov_name IS NULL OR (length(ov_name) BETWEEN 1 AND 80 AND ov_name = trim(ov_name))),
  ov_aliases TEXT CHECK (ov_aliases IS NULL OR (json_valid(ov_aliases) AND json_type(ov_aliases) = 'array' AND json_array_length(ov_aliases) BETWEEN 1 AND 10 AND length(ov_aliases) <= 1000)),
  ov_model   TEXT CHECK (ov_model IS NULL OR (length(ov_model) BETWEEN 3 AND 80 AND ov_model GLOB '?*/?*' AND ov_model NOT GLOB '*[^A-Za-z0-9._/-]*')),
  ov_effort  TEXT CHECK (ov_effort IS NULL OR ov_effort IN ('low','medium','high')),
  ov_tools   TEXT CHECK (ov_tools IS NULL OR (json_valid(ov_tools) AND json_type(ov_tools) = 'array' AND json_array_length(ov_tools) <= 64 AND length(ov_tools) <= 4000 AND instr(ov_tools, '*') = 0)),
  ov_deny    TEXT CHECK (ov_deny IS NULL OR (json_valid(ov_deny) AND json_type(ov_deny) = 'array' AND json_array_length(ov_deny) <= 128 AND length(ov_deny) <= 6000 AND instr(ov_deny, '*') = 0)),
  CHECK (kind = 'override' OR (name IS NOT NULL AND aliases IS NOT NULL AND role IS NOT NULL AND model IS NOT NULL AND dept IS NOT NULL)),
  CHECK (kind = 'hired' OR (name IS NULL AND aliases IS NULL AND role IS NULL AND model IS NULL)),
  CHECK (ov_aliases IS NULL OR ov_name IS NOT NULL),
  CHECK (kind = 'override' OR id NOT IN ('system','praw','admin','hq','everyone','here'))
) STRICT;
INSERT INTO personas_runtime_new (id, kind, name, aliases, role, model, dept, status, updated_by, created_at, updated_at)
SELECT id, kind, name, aliases, role, model, dept, status, updated_by, created_at, updated_at FROM personas_runtime;
DROP TABLE personas_runtime;
ALTER TABLE personas_runtime_new RENAME TO personas_runtime;
