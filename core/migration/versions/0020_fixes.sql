CREATE TABLE fix_groups (
  id          INTEGER PRIMARY KEY,
  system      TEXT NOT NULL CHECK (length(system) BETWEEN 1 AND 60 AND system NOT GLOB '*[^a-z0-9_.-]*'),
  event       TEXT NOT NULL CHECK (length(event) BETWEEN 1 AND 64 AND event NOT GLOB '*[^A-Za-z0-9_.]*'),
  token       TEXT NOT NULL CHECK (length(token) BETWEEN 1 AND 160 AND token NOT GLOB '*[^A-Za-z0-9_.:-]*'),
  level       TEXT NOT NULL CHECK (level IN ('WARNING','ERROR','CRITICAL')),
  status      TEXT NOT NULL DEFAULT 'new' CHECK (status IN ('new','settled','fault','cause','building','review','pr','merged','live','parked','dismissed')),
  verdict     TEXT CHECK (verdict IN ('fault','outside','setting','notice')),
  settled_by  TEXT CHECK (settled_by IN ('rule','triage')),
  reason      TEXT CHECK (reason IS NULL OR length(reason) <= 400),
  cause       TEXT CHECK (cause IS NULL OR length(cause) <= 400),
  park_reason TEXT CHECK (park_reason IS NULL OR (length(park_reason) BETWEEN 1 AND 40 AND park_reason NOT GLOB '*[^a-z_]*')),
  hits        INTEGER NOT NULL DEFAULT 1 CHECK (hits >= 1),
  attempts    INTEGER NOT NULL DEFAULT 0 CHECK (attempts BETWEEN 0 AND 2),
  code        TEXT CHECK (code IS NULL OR length(code) <= 24),
  site        TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(site) AND length(site) <= 2000),
  lines       TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(lines) AND length(lines) <= 8000),
  next_at     TEXT CHECK (next_at IS NULL OR next_at IS strftime('%Y-%m-%dT%H:%M:%fZ', next_at)),
  message_id  INTEGER,
  thread_id   INTEGER,
  first_at    TEXT NOT NULL CHECK (first_at IS strftime('%Y-%m-%dT%H:%M:%fZ', first_at)),
  last_at     TEXT NOT NULL CHECK (last_at IS strftime('%Y-%m-%dT%H:%M:%fZ', last_at)),
  updated_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')) CHECK (updated_at IS strftime('%Y-%m-%dT%H:%M:%fZ', updated_at)),
  UNIQUE (system, event, token),
  CHECK (status != 'settled' OR (verdict IS NOT NULL AND verdict != 'fault' AND settled_by IS NOT NULL)),
  CHECK ((status = 'parked') = (park_reason IS NOT NULL)),
  CHECK (status NOT IN ('building','review','pr','merged','live') OR code IS NOT NULL)
) STRICT;
CREATE INDEX fix_groups_status_idx ON fix_groups (status, first_at);

CREATE TABLE fix_tasks (
  code        TEXT NOT NULL PRIMARY KEY CHECK (code GLOB 'CT-*-[0-9][0-9][0-9][0-9]*' AND length(code) <= 24),
  group_id    INTEGER NOT NULL REFERENCES fix_groups (id) ON DELETE CASCADE,
  kind        TEXT NOT NULL CHECK (kind IN ('fix','revert')),
  attempt     INTEGER NOT NULL CHECK (attempt BETWEEN 1 AND 2),
  seq         INTEGER NOT NULL CHECK (seq BETWEEN 1 AND 99),
  day         TEXT NOT NULL CHECK (day IS date(day)),
  state       TEXT NOT NULL DEFAULT 'open' CHECK (state IN ('open','done','failed')),
  base_sha    TEXT CHECK (base_sha IS NULL OR (length(base_sha) = 40 AND base_sha NOT GLOB '*[^0-9a-f]*')),
  test_path   TEXT CHECK (test_path IS NULL OR test_path = 'tests/fixes/test_fg' || group_id || '_' || seq || '.py'),
  review_head TEXT CHECK (review_head IS NULL OR (length(review_head) = 40 AND review_head NOT GLOB '*[^0-9a-f]*')),
  qa          TEXT CHECK (qa IN ('accept','return')),
  sec         TEXT CHECK (sec IN ('accept','return')),
  qa_back     INTEGER NOT NULL DEFAULT 0 CHECK (qa_back IN (0,1)),
  sec_back    INTEGER NOT NULL DEFAULT 0 CHECK (sec_back IN (0,1)),
  ci_back     INTEGER NOT NULL DEFAULT 0 CHECK (ci_back IN (0,1)),
  findings    TEXT CHECK (findings IS NULL OR length(findings) <= 1000),
  founder     INTEGER NOT NULL DEFAULT 0 CHECK (founder IN (0,1)),
  reverts     TEXT CHECK (reverts IS NULL OR (length(reverts) = 40 AND reverts NOT GLOB '*[^0-9a-f]*')),
  deployed_at TEXT CHECK (deployed_at IS NULL OR deployed_at IS strftime('%Y-%m-%dT%H:%M:%fZ', deployed_at)),
  created_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')) CHECK (created_at IS strftime('%Y-%m-%dT%H:%M:%fZ', created_at)),
  UNIQUE (group_id, seq),
  CHECK ((kind = 'revert') = (reverts IS NOT NULL)),
  CHECK ((kind = 'fix') = (test_path IS NOT NULL))
) STRICT;
CREATE INDEX fix_tasks_group_idx ON fix_tasks (group_id, created_at);
CREATE INDEX fix_tasks_day_idx ON fix_tasks (kind, day);
CREATE UNIQUE INDEX fix_tasks_revert_idx ON fix_tasks (reverts) WHERE kind = 'revert' AND state != 'failed';

CREATE TABLE fix_runs (
  run_id     TEXT NOT NULL PRIMARY KEY CHECK (length(run_id) = 32 AND run_id NOT GLOB '*[^0-9a-f]*'),
  group_id   INTEGER NOT NULL REFERENCES fix_groups (id) ON DELETE CASCADE,
  code       TEXT CHECK (code IS NULL OR length(code) <= 24),
  role       TEXT NOT NULL CHECK (role IN ('triage','cause','qa','security')),
  head       TEXT CHECK (head IS NULL OR (length(head) = 40 AND head NOT GLOB '*[^0-9a-f]*')),
  status     TEXT NOT NULL DEFAULT 'running' CHECK (status IN ('running','ok','bad_reply','failed','cut')),
  error      TEXT CHECK (error IS NULL OR length(error) <= 60),
  started_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')) CHECK (started_at IS strftime('%Y-%m-%dT%H:%M:%fZ', started_at))
) STRICT;
CREATE INDEX fix_runs_group_idx ON fix_runs (group_id, role, started_at);

CREATE TABLE fix_state (
  id       INTEGER PRIMARY KEY CHECK (id = 1),
  stopped  INTEGER NOT NULL DEFAULT 0 CHECK (stopped IN (0,1)),
  reason   TEXT CHECK (reason IN ('recurred','new_error','rolled_back','ci_failed','not_live','founder')),
  group_id INTEGER,
  actor    TEXT NOT NULL CHECK (actor GLOB 'discord:*' OR actor = 'cli:system'),
  at       TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')) CHECK (at IS strftime('%Y-%m-%dT%H:%M:%fZ', at)),
  CHECK ((stopped = 1) = (reason IS NOT NULL))
) STRICT;
INSERT INTO fix_state (id, stopped, actor) VALUES (1, 0, 'cli:system');

CREATE TABLE fix_posts (
  key        TEXT NOT NULL PRIMARY KEY CHECK (length(key) BETWEEN 3 AND 80 AND key NOT GLOB '*[^A-Za-z0-9_:.-]*'),
  group_id   INTEGER REFERENCES fix_groups (id) ON DELETE CASCADE,
  place      TEXT NOT NULL CHECK (place IN ('open','thread','hq')),
  text       TEXT NOT NULL CHECK (length(text) BETWEEN 1 AND 1800),
  ping       INTEGER NOT NULL DEFAULT 0 CHECK (ping IN (0,1)),
  nonce      TEXT NOT NULL CHECK (length(nonce) = 24 AND nonce NOT GLOB '*[^0-9a-f]*'),
  status     TEXT NOT NULL DEFAULT 'unsent' CHECK (status IN ('unsent','sent','gone')),
  tries      INTEGER NOT NULL DEFAULT 0 CHECK (tries >= 0),
  next_at    TEXT CHECK (next_at IS NULL OR next_at IS strftime('%Y-%m-%dT%H:%M:%fZ', next_at)),
  created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')) CHECK (created_at IS strftime('%Y-%m-%dT%H:%M:%fZ', created_at))
) STRICT;
CREATE INDEX fix_posts_status_idx ON fix_posts (status, created_at);
