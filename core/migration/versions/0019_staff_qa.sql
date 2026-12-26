ALTER TABLE project_tasks ADD COLUMN lens_returns INTEGER NOT NULL DEFAULT 0 CHECK (lens_returns BETWEEN 0 AND 2);
ALTER TABLE project_tasks ADD COLUMN lens_pass INTEGER NOT NULL DEFAULT 0 CHECK (lens_pass BETWEEN 0 AND 1000);
ALTER TABLE project_tasks ADD COLUMN lens_open INTEGER NOT NULL DEFAULT 0 CHECK (lens_open IN (0,1));
CREATE TABLE project_lenses (
  task_id    INTEGER NOT NULL REFERENCES project_tasks (id) ON DELETE CASCADE,
  pass       INTEGER NOT NULL CHECK (pass BETWEEN 1 AND 1000),
  lens       TEXT NOT NULL CHECK (lens IN ('facts','figures','security','user')),
  tries      INTEGER NOT NULL DEFAULT 0 CHECK (tries BETWEEN 0 AND 3),
  next_at    TEXT CHECK (next_at IS NULL OR next_at IS strftime('%Y-%m-%dT%H:%M:%fZ', next_at)),
  verdict    TEXT CHECK (verdict IS NULL OR verdict IN ('accept','return','unchecked','waived')),
  findings   TEXT NOT NULL DEFAULT '[]' CHECK (length(findings) <= 40000 AND json_valid(findings) AND json_type(findings) = 'array' AND json_array_length(findings) <= 8),
  decided_by TEXT CHECK (decided_by IS NULL OR decided_by GLOB 'discord:*'),
  updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')) CHECK (updated_at IS strftime('%Y-%m-%dT%H:%M:%fZ', updated_at)),
  PRIMARY KEY (task_id, pass, lens),
  CHECK ((coalesce(verdict, '') = 'waived') = (decided_by IS NOT NULL))
) STRICT;
CREATE TABLE project_runs_new (
  ref         TEXT NOT NULL PRIMARY KEY CHECK ((length(ref) = 32 AND ref NOT GLOB '*[^0-9a-f]*') OR (ref GLOB 'CT-*-[0-9][0-9][0-9][0-9]*' AND length(ref) <= 24)),
  project_id  INTEGER NOT NULL REFERENCES projects (id) ON DELETE CASCADE,
  task_id     INTEGER REFERENCES project_tasks (id) ON DELETE CASCADE,
  kind        TEXT NOT NULL CHECK (kind IN ('report','round','check','code','closing','lens','staff')),
  status      TEXT NOT NULL DEFAULT 'running' CHECK (status IN ('running','ok','failed','cut')),
  step        TEXT CHECK (step IS NULL OR (length(step) <= 60000 AND json_valid(step))),
  started_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')) CHECK (started_at = strftime('%Y-%m-%dT%H:%M:%fZ', started_at)),
  finished_at TEXT CHECK (finished_at IS NULL OR finished_at = strftime('%Y-%m-%dT%H:%M:%fZ', finished_at)),
  lens        TEXT CHECK (lens IS NULL OR lens IN ('facts','figures','security','user')),
  pass        INTEGER CHECK (pass IS NULL OR pass BETWEEN 1 AND 1000),
  CHECK ((kind = 'code') = (ref GLOB 'CT-*')),
  CHECK ((kind IN ('report','closing','staff')) = (task_id IS NULL)),
  CHECK ((kind = 'lens') = (lens IS NOT NULL) AND (lens IS NULL) = (pass IS NULL)),
  CHECK ((status = 'running') = (finished_at IS NULL))
) STRICT;
INSERT INTO project_runs_new (rowid, ref, project_id, task_id, kind, status, step, started_at, finished_at)
SELECT rowid, ref, project_id, task_id, kind, status, step, started_at, finished_at FROM project_runs;
DROP TABLE project_runs;
ALTER TABLE project_runs_new RENAME TO project_runs;
CREATE INDEX project_runs_project_idx ON project_runs (project_id, kind);
CREATE INDEX project_runs_task_idx ON project_runs (task_id);
CREATE TABLE project_cards_new (
  id          TEXT NOT NULL PRIMARY KEY DEFAULT (lower(hex(randomblob(4))) || '-' || lower(hex(randomblob(2))) || '-4' || substr(lower(hex(randomblob(2))), 2) || '-' || substr('89ab', 1 + (random() & 3), 1) || substr(lower(hex(randomblob(2))), 2) || '-' || lower(hex(randomblob(6)))) CHECK (length(id) = 36),
  project_id  INTEGER NOT NULL REFERENCES projects (id) ON DELETE CASCADE,
  version     INTEGER CHECK (version IS NULL OR version >= 1),
  task_id     INTEGER REFERENCES project_tasks (id) ON DELETE CASCADE,
  kind        TEXT NOT NULL CHECK (kind IN ('approve','report','budget','stuck','call','goal','owner','question','unchecked')),
  status      TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open','claimed','done','closed')),
  payload     TEXT NOT NULL DEFAULT '{}' CHECK (length(payload) <= 65536 AND json_valid(payload) AND json_type(payload) = 'object'),
  outcome     TEXT CHECK (outcome IS NULL OR length(outcome) <= 80),
  message_id  INTEGER CHECK (message_id IS NULL OR message_id >= 1),
  decided_by  TEXT CHECK (decided_by IS NULL OR decided_by GLOB 'discord:*'),
  decided_at  TEXT CHECK (decided_at IS NULL OR decided_at = strftime('%Y-%m-%dT%H:%M:%fZ', decided_at)),
  reminded_at TEXT CHECK (reminded_at IS NULL OR reminded_at = strftime('%Y-%m-%dT%H:%M:%fZ', reminded_at)),
  created_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')) CHECK (created_at = strftime('%Y-%m-%dT%H:%M:%fZ', created_at)),
  CHECK ((kind IN ('approve','report','budget')) = (task_id IS NULL)),
  CHECK (kind <> 'approve' OR version IS NOT NULL),
  CHECK (status <> 'claimed' OR kind = 'call'),
  CHECK (status NOT IN ('claimed','done') OR decided_by IS NOT NULL)
) STRICT;
INSERT INTO project_cards_new (rowid, id, project_id, version, task_id, kind, status, payload, outcome, message_id, decided_by, decided_at, reminded_at, created_at)
SELECT rowid, id, project_id, version, task_id, kind, status, payload, outcome, message_id, decided_by, decided_at, reminded_at, created_at FROM project_cards;
DROP TABLE project_cards;
ALTER TABLE project_cards_new RENAME TO project_cards;
CREATE UNIQUE INDEX project_cards_task_open ON project_cards (task_id) WHERE task_id IS NOT NULL AND status IN ('open','claimed');
CREATE UNIQUE INDEX project_cards_project_open ON project_cards (project_id, kind) WHERE task_id IS NULL AND status = 'open';
CREATE INDEX project_cards_status_idx ON project_cards (status, message_id);
CREATE TABLE staff_steps (
  project_id INTEGER NOT NULL,
  version    INTEGER NOT NULL,
  started_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')) CHECK (started_at IS strftime('%Y-%m-%dT%H:%M:%fZ', started_at)),
  ended_at   TEXT CHECK (ended_at IS NULL OR ended_at IS strftime('%Y-%m-%dT%H:%M:%fZ', ended_at)),
  end_reason TEXT CHECK (end_reason IS NULL OR end_reason IN ('complete','no_heads','timeout','gate','switch_off','cancelled')),
  PRIMARY KEY (project_id, version),
  FOREIGN KEY (project_id, version) REFERENCES project_versions (project_id, n) ON DELETE CASCADE,
  CHECK ((ended_at IS NULL) = (end_reason IS NULL))
) STRICT;
CREATE TABLE staff_requests (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  origin       TEXT NOT NULL CHECK (origin IN ('chat','project')),
  project_id   INTEGER REFERENCES projects (id) ON DELETE SET NULL,
  version      INTEGER CHECK (version IS NULL OR version >= 1),
  seat         INTEGER NOT NULL DEFAULT 1 CHECK (seat BETWEEN 1 AND 3),
  dept         TEXT NOT NULL CHECK (length(dept) BETWEEN 2 AND 32 AND dept GLOB '[a-z]*' AND dept NOT GLOB '*[^a-z0-9_-]*'),
  head         TEXT NOT NULL CHECK (length(head) BETWEEN 2 AND 32 AND head NOT GLOB '*[^a-z0-9_-]*'),
  asked_by     TEXT CHECK (asked_by IS NULL OR asked_by GLOB 'discord:*'),
  channel_id   INTEGER NOT NULL CHECK (channel_id >= 1),
  skill        TEXT CHECK (skill IS NULL OR length(skill) BETWEEN 3 AND 80),
  why          TEXT CHECK (why IS NULL OR length(why) BETWEEN 10 AND 300),
  first_job    TEXT CHECK (first_job IS NULL OR length(first_job) BETWEEN 10 AND 300),
  outside_text INTEGER NOT NULL DEFAULT 1 CHECK (outside_text IN (0,1)),
  status       TEXT NOT NULL CHECK (status IN ('asking','writing','none','hired','covered','refused','failed','dropped')),
  run_ref      TEXT CHECK (run_ref IS NULL OR (length(run_ref) = 32 AND run_ref NOT GLOB '*[^0-9a-f]*')),
  answer       TEXT CHECK (answer IS NULL OR (length(answer) <= 20000 AND json_valid(answer) AND json_type(answer) = 'object')),
  tries        INTEGER NOT NULL DEFAULT 0 CHECK (tries BETWEEN 0 AND 3),
  fails        INTEGER NOT NULL DEFAULT 0 CHECK (fails BETWEEN 0 AND 3),
  next_at      TEXT CHECK (next_at IS NULL OR next_at IS strftime('%Y-%m-%dT%H:%M:%fZ', next_at)),
  code         TEXT CHECK (code IS NULL OR (length(code) BETWEEN 1 AND 40 AND code NOT GLOB '*[^a-z_]*')),
  persona      TEXT CHECK (persona IS NULL OR length(persona) BETWEEN 2 AND 32),
  created_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')) CHECK (created_at IS strftime('%Y-%m-%dT%H:%M:%fZ', created_at)),
  ended_at     TEXT CHECK (ended_at IS NULL OR ended_at IS strftime('%Y-%m-%dT%H:%M:%fZ', ended_at)),
  CHECK (origin = 'chat' OR asked_by IS NULL),
  CHECK (origin = 'project' OR (project_id IS NULL AND version IS NULL AND asked_by IS NOT NULL)),
  CHECK ((status IN ('asking','writing')) = (ended_at IS NULL)),
  CHECK (status NOT IN ('writing','hired','covered','refused','failed') OR (skill IS NOT NULL AND why IS NOT NULL AND first_job IS NOT NULL)),
  CHECK (status NOT IN ('hired','covered') OR persona IS NOT NULL),
  CHECK (status NOT IN ('refused','failed','dropped') OR code IS NOT NULL)
) STRICT;
CREATE UNIQUE INDEX staff_requests_seat ON staff_requests (project_id, version, head, seat) WHERE project_id IS NOT NULL;
CREATE INDEX staff_requests_status_idx ON staff_requests (status, id);
CREATE TABLE staff_members (
  persona      TEXT NOT NULL PRIMARY KEY CHECK (length(persona) BETWEEN 2 AND 32 AND persona GLOB '[a-z]*' AND persona NOT GLOB '*[^a-z0-9_-]*'),
  request_id   INTEGER NOT NULL UNIQUE,
  dept         TEXT NOT NULL CHECK (length(dept) BETWEEN 2 AND 32 AND dept GLOB '[a-z]*' AND dept NOT GLOB '*[^a-z0-9_-]*'),
  head         TEXT NOT NULL CHECK (length(head) BETWEEN 2 AND 32 AND head NOT GLOB '*[^a-z0-9_-]*'),
  asked_by     TEXT CHECK (asked_by IS NULL OR asked_by GLOB 'discord:*'),
  source       TEXT NOT NULL CHECK (source = 'chat' OR source GLOB 'P-[0-9]*'),
  skill        TEXT NOT NULL CHECK (length(skill) BETWEEN 3 AND 80),
  why          TEXT NOT NULL CHECK (length(why) BETWEEN 10 AND 300),
  first_job    TEXT NOT NULL CHECK (length(first_job) BETWEEN 10 AND 300),
  outside_text INTEGER NOT NULL CHECK (outside_text IN (0,1)),
  profile      TEXT NOT NULL CHECK (length(profile) BETWEEN 100 AND 3000),
  day          TEXT NOT NULL CHECK (day IS date(day)),
  created_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')) CHECK (created_at IS strftime('%Y-%m-%dT%H:%M:%fZ', created_at))
) STRICT;
CREATE INDEX staff_members_day_idx ON staff_members (day);
CREATE TABLE staff_notices (
  id         TEXT NOT NULL PRIMARY KEY DEFAULT (lower(hex(randomblob(4))) || '-' || lower(hex(randomblob(2))) || '-4' || substr(lower(hex(randomblob(2))), 2) || '-' || substr('89ab', 1 + (random() & 3), 1) || substr(lower(hex(randomblob(2))), 2) || '-' || lower(hex(randomblob(6)))) CHECK (length(id) = 36),
  kind       TEXT NOT NULL CHECK (kind IN ('hired','idle','answer')),
  persona    TEXT REFERENCES staff_members (persona) ON DELETE CASCADE,
  month      TEXT CHECK (month IS NULL OR (length(month) = 7 AND month || '-01' IS date(month || '-01'))),
  channel_id INTEGER CHECK (channel_id IS NULL OR channel_id >= 1),
  text       TEXT CHECK (text IS NULL OR length(text) BETWEEN 1 AND 1900),
  status     TEXT NOT NULL DEFAULT 'unsent' CHECK (status IN ('unsent','sent','closed')),
  tries      INTEGER NOT NULL DEFAULT 0 CHECK (tries >= 0),
  next_at    TEXT CHECK (next_at IS NULL OR next_at IS strftime('%Y-%m-%dT%H:%M:%fZ', next_at)),
  message_id INTEGER CHECK (message_id IS NULL OR message_id >= 1),
  created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')) CHECK (created_at IS strftime('%Y-%m-%dT%H:%M:%fZ', created_at)),
  CHECK ((kind = 'answer') = (persona IS NULL)),
  CHECK ((kind = 'answer') = (text IS NOT NULL AND channel_id IS NOT NULL)),
  CHECK ((kind = 'idle') = (month IS NOT NULL)),
  CHECK (status <> 'sent' OR message_id IS NOT NULL)
) STRICT;
CREATE UNIQUE INDEX staff_notices_hired ON staff_notices (persona) WHERE kind = 'hired';
CREATE UNIQUE INDEX staff_notices_idle ON staff_notices (month, persona) WHERE kind = 'idle';
CREATE INDEX staff_notices_status_idx ON staff_notices (status, next_at);
