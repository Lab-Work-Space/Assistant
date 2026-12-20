-- migrate: foreign_keys=off
CREATE TABLE code_tasks_new (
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
  activity_at       TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')) CHECK (activity_at = strftime('%Y-%m-%dT%H:%M:%fZ', activity_at)),
  target            TEXT NOT NULL DEFAULT 'repo' CHECK (target IN ('repo','self')),
  fork_owner        TEXT CHECK (fork_owner IS NULL OR (length(fork_owner) BETWEEN 1 AND 39 AND fork_owner NOT GLOB '*[^A-Za-z0-9-]*')),
  tainted           INTEGER NOT NULL DEFAULT 0 CHECK (tainted IN (0,1)),
  tier              TEXT CHECK (tier IS NULL OR tier IN ('auto','founder')),
  merge_sha         TEXT CHECK (merge_sha IS NULL OR (length(merge_sha) = 40 AND merge_sha NOT GLOB '*[^0-9a-f]*')),
  merged_at         TEXT CHECK (merged_at IS NULL OR merged_at = strftime('%Y-%m-%dT%H:%M:%fZ', merged_at)),
  deploy            TEXT CHECK (deploy IS NULL OR deploy IN ('waiting','deployed','manual_required','ci_failed','not_live')),
  CHECK ((target = 'self') = (fork_owner IS NOT NULL)),
  CHECK (target = 'self' OR (tier IS NULL AND merge_sha IS NULL AND merged_at IS NULL AND deploy IS NULL)),
  CHECK ((merge_sha IS NULL) = (merged_at IS NULL)),
  CHECK (deploy IS NULL OR merge_sha IS NOT NULL)
) STRICT;
INSERT INTO code_tasks_new (code, dept, requested_by, last_requested_by, owner, repo, base, default_branch, branch, goal, status, error, runs, job_id, head_sha, pushed_sha, pr_number, pr_url, cost_micro_usd, origin, human_user_id, origin_channel_id, origin_thread_id, created_at, updated_at, activity_at)
SELECT code, dept, requested_by, last_requested_by, owner, repo, base, default_branch, branch, goal, status, error, runs, job_id, head_sha, pushed_sha, pr_number, pr_url, cost_micro_usd, origin, human_user_id, origin_channel_id, origin_thread_id, created_at, updated_at, activity_at FROM code_tasks;
DROP TABLE code_tasks;
ALTER TABLE code_tasks_new RENAME TO code_tasks;
CREATE INDEX code_tasks_dept_idx ON code_tasks (dept, created_at);
CREATE INDEX code_tasks_status_idx ON code_tasks (status);
CREATE INDEX code_tasks_target_idx ON code_tasks (target, status);
