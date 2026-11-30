CREATE TABLE reminders (
  id             INTEGER PRIMARY KEY AUTOINCREMENT,
  owner_user_id  INTEGER NOT NULL CHECK (owner_user_id > 0),
  persona_id     TEXT NOT NULL CHECK (length(persona_id) BETWEEN 2 AND 32 AND persona_id NOT GLOB '*[^a-z0-9_-]*'),
  target_kind    TEXT NOT NULL CHECK (target_kind IN ('channel','dm')),
  channel_id     INTEGER CHECK (channel_id IS NULL OR channel_id > 0),
  text           TEXT NOT NULL CHECK (length(text) BETWEEN 1 AND 500),
  mention_ids    TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(mention_ids) AND json_type(mention_ids) = 'array' AND json_array_length(mention_ids) <= 5 AND mention_ids NOT GLOB '*[^], 0-9[]*'),
  tz             TEXT NOT NULL DEFAULT 'Asia/Bangkok' CHECK (tz = 'Asia/Bangkok'),
  local_time     TEXT NOT NULL CHECK (length(local_time) = 5 AND local_time GLOB '[0-2][0-9]:[0-5][0-9]' AND substr(local_time, 1, 2) <= '23'),
  recurrence     TEXT NOT NULL DEFAULT 'none' CHECK (recurrence IN ('none','daily','weekdays')
                   OR (recurrence GLOB 'weekly:*' AND length(recurrence) BETWEEN 10 AND 34 AND substr(recurrence, 8) NOT GLOB '*[^a-z,]*')
                   OR (recurrence GLOB 'monthly:*' AND length(recurrence) BETWEEN 9 AND 10 AND substr(recurrence, 9) NOT GLOB '*[^0-9]*'
                       AND substr(recurrence, 9) NOT GLOB '0*' AND CAST(substr(recurrence, 9) AS INTEGER) BETWEEN 1 AND 31)),
  next_at        TEXT NOT NULL CHECK (next_at IS strftime('%Y-%m-%dT%H:%M:%fZ', next_at)),
  try_at         TEXT NOT NULL CHECK (try_at IS strftime('%Y-%m-%dT%H:%M:%fZ', try_at)),
  status         TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','sending','done','cancelled','missed','failed')),
  claim_token    TEXT CHECK (claim_token IS NULL OR (length(claim_token) = 32 AND claim_token NOT GLOB '*[^0-9a-f]*')),
  claimed_at     TEXT CHECK (claimed_at IS NULL OR claimed_at IS strftime('%Y-%m-%dT%H:%M:%fZ', claimed_at)),
  attempts       INTEGER NOT NULL DEFAULT 0 CHECK (attempts BETWEEN 0 AND 10),
  sent_count     INTEGER NOT NULL DEFAULT 0 CHECK (sent_count >= 0),
  last_sent_at   TEXT CHECK (last_sent_at IS NULL OR last_sent_at IS strftime('%Y-%m-%dT%H:%M:%fZ', last_sent_at)),
  last_error     TEXT CHECK (last_error IS NULL OR (length(last_error) BETWEEN 1 AND 40 AND last_error NOT GLOB '*[^a-z0-9_:]*')),
  cancelled_by   TEXT CHECK (cancelled_by IS NULL OR (cancelled_by GLOB 'discord:*' AND length(cancelled_by) BETWEEN 25 AND 28 AND substr(cancelled_by, 9) NOT GLOB '*[^0-9]*')),
  created_at     TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')) CHECK (created_at IS strftime('%Y-%m-%dT%H:%M:%fZ', created_at)),
  updated_at     TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')) CHECK (updated_at IS strftime('%Y-%m-%dT%H:%M:%fZ', updated_at)),
  CHECK ((target_kind = 'channel') = (channel_id IS NOT NULL)),
  CHECK (target_kind = 'channel' OR mention_ids = '[]'),
  CHECK ((status = 'sending') = (claim_token IS NOT NULL AND claimed_at IS NOT NULL)),
  CHECK ((status = 'cancelled') = (cancelled_by IS NOT NULL))
) STRICT;
CREATE INDEX reminders_due_idx ON reminders (try_at) WHERE status = 'active';
CREATE INDEX reminders_lease_idx ON reminders (claimed_at) WHERE status = 'sending';
CREATE INDEX reminders_owner_idx ON reminders (owner_user_id, status);
CREATE TABLE reminder_marks (
  kind  TEXT NOT NULL CHECK (kind IN ('task_due','digest')),
  ref   TEXT NOT NULL CHECK (length(ref) BETWEEN 1 AND 36),
  day   TEXT NOT NULL CHECK (day IS date(day)),
  PRIMARY KEY (kind, ref, day)
) STRICT, WITHOUT ROWID;
