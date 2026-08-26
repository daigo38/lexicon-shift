PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS repositories (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  full_name TEXT NOT NULL UNIQUE,
  html_url TEXT NOT NULL,
  default_branch TEXT,
  description TEXT,
  stars INTEGER NOT NULL DEFAULT 0,
  pushed_at TEXT,
  collected_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS documents (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  repository_id INTEGER NOT NULL REFERENCES repositories(id) ON DELETE CASCADE,
  path TEXT NOT NULL,
  title TEXT NOT NULL,
  html_url TEXT NOT NULL,
  blob_oid TEXT NOT NULL,
  last_commit_at TEXT NOT NULL,
  content_hash TEXT NOT NULL,
  japanese_score REAL NOT NULL,
  japanese_chars INTEGER NOT NULL,
  analyzed_chars INTEGER NOT NULL,
  collected_at TEXT NOT NULL,
  UNIQUE(repository_id, path)
);

CREATE TABLE IF NOT EXISTS term_counts (
  document_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
  term_key TEXT NOT NULL,
  display TEXT NOT NULL,
  pos TEXT NOT NULL,
  occurrences INTEGER NOT NULL,
  PRIMARY KEY(document_id, term_key, pos)
);

CREATE TABLE IF NOT EXISTS term_rankings (
  term_key TEXT NOT NULL,
  display TEXT NOT NULL,
  pos TEXT NOT NULL,
  occurrences INTEGER NOT NULL,
  documents INTEGER NOT NULL,
  repositories INTEGER NOT NULL,
  PRIMARY KEY(term_key, pos)
);

CREATE TABLE IF NOT EXISTS term_ranking_meta (
  id INTEGER PRIMARY KEY CHECK (id = 1),
  source_rows INTEGER NOT NULL,
  refreshed_at TEXT NOT NULL
);

CREATE TRIGGER IF NOT EXISTS mark_term_rankings_dirty_after_insert
AFTER INSERT ON term_counts
BEGIN
  UPDATE term_ranking_meta SET source_rows = -1 WHERE id = 1;
END;

CREATE TRIGGER IF NOT EXISTS mark_term_rankings_dirty_after_update
AFTER UPDATE ON term_counts
BEGIN
  UPDATE term_ranking_meta SET source_rows = -1 WHERE id = 1;
END;

CREATE TRIGGER IF NOT EXISTS mark_term_rankings_dirty_after_delete
AFTER DELETE ON term_counts
BEGIN
  UPDATE term_ranking_meta SET source_rows = -1 WHERE id = 1;
END;

CREATE TABLE IF NOT EXISTS contexts (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  document_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
  term_key TEXT NOT NULL,
  snippet TEXT NOT NULL,
  line_number INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS phrases (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  phrase_key TEXT NOT NULL,
  display TEXT NOT NULL,
  token_count INTEGER NOT NULL,
  occurrences INTEGER NOT NULL,
  documents INTEGER NOT NULL,
  repositories INTEGER NOT NULL,
  analyzed_at TEXT NOT NULL,
  UNIQUE(phrase_key, token_count)
);

CREATE TABLE IF NOT EXISTS phrase_contexts (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  phrase_id INTEGER NOT NULL REFERENCES phrases(id) ON DELETE CASCADE,
  document_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
  snippet TEXT NOT NULL,
  line_number INTEGER NOT NULL,
  occurrences INTEGER NOT NULL,
  UNIQUE(phrase_id, document_id)
);

CREATE TABLE IF NOT EXISTS phrase_analysis_meta (
  id INTEGER PRIMARY KEY CHECK (id = 1),
  since TEXT NOT NULL,
  documents_analyzed INTEGER NOT NULL,
  candidate_phrases INTEGER NOT NULL,
  stored_phrases INTEGER NOT NULL,
  total_occurrences INTEGER NOT NULL DEFAULT 0,
  analyzed_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ginza_phrases (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  phrase_key TEXT NOT NULL,
  display TEXT NOT NULL,
  token_count INTEGER NOT NULL,
  occurrences INTEGER NOT NULL,
  documents INTEGER NOT NULL,
  repositories INTEGER NOT NULL,
  analyzed_at TEXT NOT NULL,
  UNIQUE(phrase_key, token_count)
);

CREATE TABLE IF NOT EXISTS ginza_phrase_contexts (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  phrase_id INTEGER NOT NULL REFERENCES ginza_phrases(id) ON DELETE CASCADE,
  document_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
  snippet TEXT NOT NULL,
  line_number INTEGER NOT NULL,
  occurrences INTEGER NOT NULL,
  UNIQUE(phrase_id, document_id)
);

CREATE TABLE IF NOT EXISTS ginza_analysis_meta (
  id INTEGER PRIMARY KEY CHECK (id = 1),
  since TEXT NOT NULL,
  model TEXT NOT NULL,
  documents_analyzed INTEGER NOT NULL,
  candidate_phrases INTEGER NOT NULL,
  stored_phrases INTEGER NOT NULL,
  total_occurrences INTEGER NOT NULL DEFAULT 0,
  analyzed_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ginza_phrase_differences (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  direction TEXT NOT NULL,
  rank INTEGER NOT NULL,
  phrase_key TEXT NOT NULL,
  display TEXT NOT NULL,
  token_count INTEGER NOT NULL,
  new_repositories INTEGER NOT NULL,
  old_repositories INTEGER NOT NULL,
  new_occurrences INTEGER NOT NULL DEFAULT 0,
  old_occurrences INTEGER NOT NULL DEFAULT 0,
  delta_occurrences INTEGER NOT NULL DEFAULT 0,
  new_share REAL NOT NULL DEFAULT 0,
  old_share REAL NOT NULL DEFAULT 0,
  share_ratio REAL,
  share_delta REAL NOT NULL DEFAULT 0,
  compared_at TEXT NOT NULL,
  UNIQUE(direction, rank)
);

CREATE TABLE IF NOT EXISTS ginza_phrase_comparison_meta (
  id INTEGER PRIMARY KEY CHECK (id = 1),
  new_documents INTEGER NOT NULL,
  old_documents INTEGER NOT NULL,
  new_phrases INTEGER NOT NULL,
  old_phrases INTEGER NOT NULL,
  new_total_occurrences INTEGER NOT NULL,
  old_total_occurrences INTEGER NOT NULL,
  compared_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS phrase_differences (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  direction TEXT NOT NULL,
  rank INTEGER NOT NULL,
  phrase_key TEXT NOT NULL,
  display TEXT NOT NULL,
  token_count INTEGER NOT NULL,
  new_repositories INTEGER NOT NULL,
  old_repositories INTEGER NOT NULL,
  new_occurrences INTEGER NOT NULL DEFAULT 0,
  old_occurrences INTEGER NOT NULL DEFAULT 0,
  delta_occurrences INTEGER NOT NULL DEFAULT 0,
  new_share REAL NOT NULL DEFAULT 0,
  old_share REAL NOT NULL DEFAULT 0,
  share_ratio REAL,
  share_delta REAL NOT NULL DEFAULT 0,
  new_rate REAL NOT NULL,
  old_rate REAL NOT NULL,
  delta_points REAL NOT NULL,
  lift REAL NOT NULL,
  z_score REAL NOT NULL,
  complete INTEGER NOT NULL,
  closed INTEGER NOT NULL,
  compared_at TEXT NOT NULL,
  UNIQUE(direction, rank)
);

CREATE TABLE IF NOT EXISTS phrase_comparison_meta (
  id INTEGER PRIMARY KEY CHECK (id = 1),
  new_documents INTEGER NOT NULL,
  old_documents INTEGER NOT NULL,
  new_phrases INTEGER NOT NULL,
  old_phrases INTEGER NOT NULL,
  new_total_occurrences INTEGER NOT NULL DEFAULT 0,
  old_total_occurrences INTEGER NOT NULL DEFAULT 0,
  compared_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS crawl_runs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  source TEXT NOT NULL,
  query TEXT,
  since TEXT NOT NULL,
  status TEXT NOT NULL,
  started_at TEXT NOT NULL,
  finished_at TEXT,
  repositories_seen INTEGER NOT NULL DEFAULT 0,
  repositories_collected INTEGER NOT NULL DEFAULT 0,
  documents_seen INTEGER NOT NULL DEFAULT 0,
  documents_analyzed INTEGER NOT NULL DEFAULT 0,
  documents_skipped INTEGER NOT NULL DEFAULT 0,
  error TEXT
);

CREATE TABLE IF NOT EXISTS direct_candidates (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  repository TEXT NOT NULL,
  path TEXT NOT NULL,
  blob_oid TEXT NOT NULL,
  ref TEXT NOT NULL,
  html_url TEXT NOT NULL,
  search_query TEXT NOT NULL,
  since TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'discovered',
  default_branch TEXT,
  repository_url TEXT,
  description TEXT,
  stars INTEGER,
  pushed_at TEXT,
  last_commit_at TEXT,
  error TEXT,
  discovered_at TEXT NOT NULL,
  verified_at TEXT,
  UNIQUE(repository, path, since)
);

CREATE TABLE IF NOT EXISTS direct_search_pages (
  search_query TEXT NOT NULL,
  page INTEGER NOT NULL,
  since TEXT NOT NULL,
  total_count INTEGER NOT NULL,
  result_count INTEGER NOT NULL,
  incomplete INTEGER NOT NULL DEFAULT 0,
  completed_at TEXT NOT NULL,
  PRIMARY KEY(search_query, page, since)
);

CREATE INDEX IF NOT EXISTS idx_documents_repository ON documents(repository_id);
CREATE INDEX IF NOT EXISTS idx_term_counts_key ON term_counts(term_key);
CREATE INDEX IF NOT EXISTS idx_term_rankings_repositories
  ON term_rankings(repositories DESC, documents DESC, occurrences DESC, term_key ASC);
CREATE INDEX IF NOT EXISTS idx_term_rankings_documents
  ON term_rankings(documents DESC, repositories DESC, occurrences DESC, term_key ASC);
CREATE INDEX IF NOT EXISTS idx_term_rankings_occurrences
  ON term_rankings(occurrences DESC, documents DESC, repositories DESC, term_key ASC);
CREATE INDEX IF NOT EXISTS idx_term_rankings_pos ON term_rankings(pos);
CREATE INDEX IF NOT EXISTS idx_contexts_key ON contexts(term_key);
CREATE INDEX IF NOT EXISTS idx_phrases_ranking ON phrases(repositories DESC, occurrences DESC);
CREATE INDEX IF NOT EXISTS idx_phrase_contexts_phrase ON phrase_contexts(phrase_id);
CREATE INDEX IF NOT EXISTS idx_ginza_phrases_ranking
  ON ginza_phrases(repositories DESC, occurrences DESC);
CREATE INDEX IF NOT EXISTS idx_ginza_phrase_contexts_phrase ON ginza_phrase_contexts(phrase_id);
CREATE INDEX IF NOT EXISTS idx_ginza_phrase_differences_direction
  ON ginza_phrase_differences(direction, rank);
CREATE INDEX IF NOT EXISTS idx_phrase_differences_direction ON phrase_differences(direction, rank);
CREATE INDEX IF NOT EXISTS idx_crawl_runs_started ON crawl_runs(started_at DESC);
CREATE INDEX IF NOT EXISTS idx_direct_candidates_status ON direct_candidates(since, status);
CREATE INDEX IF NOT EXISTS idx_direct_candidates_repository ON direct_candidates(repository, since);
