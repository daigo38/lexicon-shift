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

CREATE TABLE IF NOT EXISTS contexts (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  document_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
  term_key TEXT NOT NULL,
  snippet TEXT NOT NULL,
  line_number INTEGER NOT NULL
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
CREATE INDEX IF NOT EXISTS idx_contexts_key ON contexts(term_key);
CREATE INDEX IF NOT EXISTS idx_crawl_runs_started ON crawl_runs(started_at DESC);
CREATE INDEX IF NOT EXISTS idx_direct_candidates_status ON direct_candidates(since, status);
CREATE INDEX IF NOT EXISTS idx_direct_candidates_repository ON direct_candidates(repository, since);
