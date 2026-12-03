-- migrate: foreign_keys=off
CREATE TABLE budget_notices_new (
  agent_id TEXT NOT NULL,
  day      TEXT NOT NULL CHECK (day = date(day)),
  level    TEXT NOT NULL CHECK (level IN ('warn80','fallback100','stop120','summary','alert')),
  sent_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')) CHECK (sent_at = strftime('%Y-%m-%dT%H:%M:%fZ', sent_at)),
  PRIMARY KEY (agent_id, day, level)
) STRICT;
INSERT INTO budget_notices_new (agent_id, day, level, sent_at) SELECT agent_id, day, level, sent_at FROM budget_notices;
DROP TABLE budget_notices;
ALTER TABLE budget_notices_new RENAME TO budget_notices;
CREATE INDEX usage_day_idx ON usage_events (day);
