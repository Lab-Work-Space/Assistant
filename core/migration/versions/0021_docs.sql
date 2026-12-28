CREATE TABLE docs_sources (
  id          INTEGER PRIMARY KEY,
  kind        TEXT NOT NULL CHECK (kind IN ('page','file','owasp','claude')),
  address     TEXT CHECK (address IS NULL OR (length(address) BETWEEN 10 AND 500 AND address GLOB 'https://*')),
  host        TEXT CHECK (host IS NULL OR (length(host) BETWEEN 3 AND 253 AND host NOT GLOB '*[^a-z0-9.-]*')),
  title       TEXT NOT NULL CHECK (length(title) BETWEEN 1 AND 120),
  licence     TEXT CHECK (licence IS NULL OR length(licence) BETWEEN 1 AND 60),
  scope       TEXT NOT NULL CHECK (scope = 'public' OR scope GLOB 'cat-[0-9]*' OR scope GLOB 'ch-[0-9]*'),
  vectors     INTEGER NOT NULL DEFAULT 0 CHECK (vectors IN (0,1)),
  orig_sha256 TEXT CHECK (orig_sha256 IS NULL OR (length(orig_sha256) = 64 AND orig_sha256 NOT GLOB '*[^0-9a-f]*')),
  orig_bytes  INTEGER CHECK (orig_bytes IS NULL OR orig_bytes > 0),
  proposed_by TEXT NOT NULL CHECK (proposed_by GLOB 'discord:*'),
  agent_id    TEXT CHECK (agent_id IS NULL OR length(agent_id) BETWEEN 1 AND 64),
  room_id     INTEGER NOT NULL,
  checked_at  TEXT CHECK (checked_at IS NULL OR checked_at IS strftime('%Y-%m-%dT%H:%M:%fZ', checked_at)),
  next_check  TEXT CHECK (next_check IS NULL OR next_check IS strftime('%Y-%m-%dT%H:%M:%fZ', next_check)),
  fails       INTEGER NOT NULL DEFAULT 0 CHECK (fails >= 0),
  error       TEXT CHECK (error IS NULL OR length(error) <= 60),
  created_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')) CHECK (created_at IS strftime('%Y-%m-%dT%H:%M:%fZ', created_at)),
  CHECK ((kind = 'file') = (address IS NULL)),
  CHECK ((address IS NULL) = (host IS NULL)),
  CHECK ((kind = 'file') = (orig_sha256 IS NOT NULL)),
  CHECK ((orig_sha256 IS NULL) = (orig_bytes IS NULL)),
  CHECK (kind != 'file' OR next_check IS NULL)
) STRICT;
CREATE UNIQUE INDEX docs_sources_address_idx ON docs_sources (scope, address) WHERE address IS NOT NULL;
CREATE UNIQUE INDEX docs_sources_file_idx ON docs_sources (scope, orig_sha256) WHERE orig_sha256 IS NOT NULL;
CREATE INDEX docs_sources_check_idx ON docs_sources (next_check);

CREATE TABLE docs_versions (
  id          INTEGER PRIMARY KEY,
  source_id   INTEGER NOT NULL REFERENCES docs_sources (id) ON DELETE CASCADE,
  card_id     TEXT NOT NULL UNIQUE CHECK (length(card_id) = 36 AND card_id NOT GLOB '*[^0-9a-f-]*'),
  sha256      TEXT NOT NULL CHECK (length(sha256) = 64 AND sha256 NOT GLOB '*[^0-9a-f]*'),
  status      TEXT NOT NULL DEFAULT 'proposed' CHECK (status IN ('proposed','indexing','live','refused','failed')),
  pages       INTEGER NOT NULL CHECK (pages >= 1),
  parts       INTEGER NOT NULL CHECK (parts BETWEEN 1 AND 100000),
  bytes       INTEGER NOT NULL CHECK (bytes >= 1),
  est_tokens  INTEGER NOT NULL CHECK (est_tokens >= 0),
  changed_pct INTEGER CHECK (changed_pct IS NULL OR changed_pct BETWEEN 0 AND 100),
  auto        INTEGER NOT NULL DEFAULT 0 CHECK (auto IN (0,1)),
  run_off     INTEGER NOT NULL DEFAULT 0 CHECK (run_off IN (0,1)),
  spent_micro INTEGER NOT NULL DEFAULT 0 CHECK (spent_micro >= 0),
  attempts    INTEGER NOT NULL DEFAULT 0 CHECK (attempts BETWEEN 0 AND 5),
  next_at     TEXT CHECK (next_at IS NULL OR next_at IS strftime('%Y-%m-%dT%H:%M:%fZ', next_at)),
  error       TEXT CHECK (error IS NULL OR length(error) <= 60),
  message_id  INTEGER,
  decided_by  TEXT CHECK (decided_by IS NULL OR decided_by GLOB 'discord:*'),
  decided_at  TEXT CHECK (decided_at IS NULL OR decided_at IS strftime('%Y-%m-%dT%H:%M:%fZ', decided_at)),
  fetched_at  TEXT NOT NULL CHECK (fetched_at IS strftime('%Y-%m-%dT%H:%M:%fZ', fetched_at)),
  live_at     TEXT CHECK (live_at IS NULL OR live_at IS strftime('%Y-%m-%dT%H:%M:%fZ', live_at)),
  created_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')) CHECK (created_at IS strftime('%Y-%m-%dT%H:%M:%fZ', created_at)),
  CHECK ((status = 'proposed') = (decided_by IS NULL)),
  CHECK ((decided_by IS NULL) = (decided_at IS NULL)),
  CHECK ((status = 'live') = (live_at IS NOT NULL)),
  CHECK (status != 'failed' OR error IS NOT NULL)
) STRICT;
CREATE UNIQUE INDEX docs_versions_live_idx ON docs_versions (source_id) WHERE status = 'live';
CREATE UNIQUE INDEX docs_versions_open_idx ON docs_versions (source_id) WHERE status IN ('proposed','indexing','failed');
CREATE UNIQUE INDEX docs_versions_refused_idx ON docs_versions (source_id) WHERE status = 'refused';

CREATE TABLE docs_posts (
  key        TEXT NOT NULL PRIMARY KEY CHECK (length(key) BETWEEN 3 AND 80 AND key NOT GLOB '*[^A-Za-z0-9_:.-]*'),
  version_id INTEGER REFERENCES docs_versions (id) ON DELETE CASCADE,
  place      TEXT NOT NULL CHECK (place IN ('card','hq','room')),
  channel_id INTEGER NOT NULL,
  text       TEXT CHECK (text IS NULL OR length(text) BETWEEN 1 AND 1800),
  nonce      TEXT NOT NULL CHECK (length(nonce) = 24 AND nonce NOT GLOB '*[^0-9a-f]*'),
  status     TEXT NOT NULL DEFAULT 'unsent' CHECK (status IN ('unsent','sent','gone')),
  tries      INTEGER NOT NULL DEFAULT 0 CHECK (tries >= 0),
  next_at    TEXT CHECK (next_at IS NULL OR next_at IS strftime('%Y-%m-%dT%H:%M:%fZ', next_at)),
  created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')) CHECK (created_at IS strftime('%Y-%m-%dT%H:%M:%fZ', created_at)),
  CHECK ((place = 'card') = (text IS NULL)),
  CHECK (place != 'card' OR version_id IS NOT NULL)
) STRICT;
CREATE INDEX docs_posts_status_idx ON docs_posts (status, created_at);
