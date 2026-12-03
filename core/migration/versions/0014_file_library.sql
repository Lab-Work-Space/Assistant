CREATE TABLE library_categories (
  id               INTEGER PRIMARY KEY AUTOINCREMENT,
  scope            TEXT NOT NULL CHECK (scope = 'public'
                     OR (scope GLOB 'cat-[1-9]*' AND length(scope) BETWEEN 21 AND 24 AND substr(scope, 5) NOT GLOB '*[^0-9]*')
                     OR (scope GLOB 'ch-[1-9]*' AND length(scope) BETWEEN 20 AND 23 AND substr(scope, 4) NOT GLOB '*[^0-9]*')),
  slug             TEXT NOT NULL CHECK (length(slug) BETWEEN 1 AND 40 AND slug GLOB '[a-z0-9]*' AND slug NOT GLOB '*[^a-z0-9-]*'),
  name             TEXT NOT NULL CHECK (length(name) BETWEEN 1 AND 60),
  name_key         TEXT NOT NULL CHECK (length(name_key) BETWEEN 1 AND 120),
  drive_root       TEXT CHECK (drive_root IS NULL OR (length(drive_root) BETWEEN 10 AND 128 AND drive_root NOT GLOB '*[^A-Za-z0-9_-]*')),
  drive_folder_id  TEXT CHECK (drive_folder_id IS NULL OR (length(drive_folder_id) BETWEEN 10 AND 128 AND drive_folder_id NOT GLOB '*[^A-Za-z0-9_-]*')),
  created_by_user  INTEGER NOT NULL CHECK (created_by_user > 0),
  created_at       TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')) CHECK (created_at IS strftime('%Y-%m-%dT%H:%M:%fZ', created_at)),
  CHECK ((drive_root IS NULL) = (drive_folder_id IS NULL)),
  UNIQUE (scope, slug),
  UNIQUE (scope, name_key)
) STRICT;
CREATE TABLE library_files (
  id               INTEGER PRIMARY KEY AUTOINCREMENT,
  category_id      INTEGER NOT NULL REFERENCES library_categories (id),
  scope            TEXT NOT NULL CHECK (scope = 'public'
                     OR (scope GLOB 'cat-[1-9]*' AND length(scope) BETWEEN 21 AND 24 AND substr(scope, 5) NOT GLOB '*[^0-9]*')
                     OR (scope GLOB 'ch-[1-9]*' AND length(scope) BETWEEN 20 AND 23 AND substr(scope, 4) NOT GLOB '*[^0-9]*')),
  ext              TEXT NOT NULL CHECK (length(ext) BETWEEN 1 AND 8 AND ext NOT GLOB '*[^a-z0-9]*'),
  orig_name        TEXT NOT NULL CHECK (length(orig_name) BETWEEN 1 AND 120),
  mime             TEXT NOT NULL CHECK (length(mime) BETWEEN 3 AND 100 AND mime GLOB '?*/?*' AND mime NOT GLOB '*[^a-z0-9.+/-]*'),
  title            TEXT NOT NULL CHECK (length(title) BETWEEN 1 AND 120),
  description      TEXT NOT NULL DEFAULT '' CHECK (length(description) <= 300),
  tags             TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(tags) AND json_type(tags) = 'array' AND json_array_length(tags) <= 8),
  fields           TEXT CHECK (fields IS NULL OR (json_valid(fields) AND json_type(fields) = 'array' AND json_array_length(fields) BETWEEN 1 AND 200)),
  size             INTEGER NOT NULL CHECK (size >= 0),
  sha256           TEXT NOT NULL CHECK (length(sha256) = 64 AND sha256 NOT GLOB '*[^0-9a-f]*'),
  source           TEXT NOT NULL CHECK (source IN ('attachment','recent','url','template_fill')),
  saved_by_user    INTEGER NOT NULL CHECK (saved_by_user > 0),
  saved_by_agent   TEXT NOT NULL CHECK (length(saved_by_agent) BETWEEN 2 AND 32 AND saved_by_agent NOT GLOB '*[^a-z0-9_-]*'),
  room_id          INTEGER NOT NULL CHECK (room_id > 0),
  run_id           TEXT NOT NULL CHECK (length(run_id) = 32 AND run_id NOT GLOB '*[^0-9a-f]*'),
  drive_status     TEXT NOT NULL DEFAULT 'pending' CHECK (drive_status IN ('pending','done','failed','not_configured','too_large')),
  drive_file_id    TEXT CHECK (drive_file_id IS NULL OR (length(drive_file_id) BETWEEN 10 AND 128 AND drive_file_id NOT GLOB '*[^A-Za-z0-9_-]*')),
  drive_link       TEXT CHECK (drive_link IS NULL OR (length(drive_link) BETWEEN 24 AND 400 AND (drive_link GLOB 'https://drive.google.com/*' OR drive_link GLOB 'https://docs.google.com/*'))),
  drive_attempts   INTEGER NOT NULL DEFAULT 0 CHECK (drive_attempts BETWEEN 0 AND 8),
  drive_next_at    TEXT CHECK (drive_next_at IS NULL OR drive_next_at IS strftime('%Y-%m-%dT%H:%M:%fZ', drive_next_at)),
  drive_error      TEXT CHECK (drive_error IS NULL OR (length(drive_error) BETWEEN 1 AND 40 AND drive_error NOT GLOB '*[^a-z0-9_:]*')),
  created_at       TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')) CHECK (created_at IS strftime('%Y-%m-%dT%H:%M:%fZ', created_at)),
  CHECK ((drive_status = 'done') = (drive_file_id IS NOT NULL)),
  CHECK (drive_link IS NULL OR drive_file_id IS NOT NULL)
) STRICT;
CREATE INDEX library_files_cat_idx ON library_files (category_id, id);
CREATE INDEX library_files_scope_idx ON library_files (scope, id);
CREATE INDEX library_files_drive_idx ON library_files (drive_next_at) WHERE drive_status = 'pending';
CREATE UNIQUE INDEX library_files_dup_idx ON library_files (category_id, sha256);
