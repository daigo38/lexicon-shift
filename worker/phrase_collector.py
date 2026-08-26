from __future__ import annotations

import argparse
import hashlib
import json
import math
import sqlite3
import subprocess
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import quote

from analyzer import JapaneseMarkdownAnalyzer
from collector import DEFAULT_DB, cleanup_logs, log, now_tokyo, open_database


PROJECT_ROOT = Path(__file__).resolve().parent.parent
CACHE_ROOT = PROJECT_ROOT / ".cache" / "phrases"
DOWNLOAD_WORKERS = 24
MAX_DOCUMENT_BYTES = 1_000_000
DISCOVERY_BATCH_SIZE = 1_000
STORED_PHRASES = 5_000
CONTEXTS_PER_PHRASE = 3


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Rank contiguous Sudachi token phrases in the direct Markdown corpus"
    )
    parser.add_argument("--since", default="2025-01-01")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--limit", type=int)
    parser.add_argument("--repository-limit", type=int)
    parser.add_argument("--code-limit", type=int)
    parser.add_argument("--stored-phrases", type=int, default=STORED_PHRASES)
    return parser.parse_args()


def corpus_rows(
    connection: sqlite3.Connection,
    since: str,
    limit: int | None,
    repository_limit: int | None = None,
    code_limit: int | None = None,
) -> list[dict[str, Any]]:
    sql = """
      WITH corpus AS (
        SELECT
          c.id AS candidate_id,
          d.id AS document_id,
          r.id AS repository_id,
          c.repository,
          c.path,
          c.ref,
          d.content_hash,
          d.html_url,
          CASE WHEN c.search_query LIKE '%in:readme%' THEN 'repository-readme' ELSE 'code' END AS source_kind,
          ROW_NUMBER() OVER (
            PARTITION BY CASE WHEN c.search_query LIKE '%in:readme%' THEN 1 ELSE 0 END
            ORDER BY c.id
          ) AS source_rank
        FROM direct_candidates c
        JOIN repositories r ON r.full_name = c.repository
        JOIN documents d ON d.repository_id = r.id AND d.path = c.path
        WHERE c.status = 'analyzed' AND c.since = ?
      )
      SELECT document_id, repository_id, repository, path, ref, content_hash, html_url
      FROM corpus
      WHERE (? IS NULL OR source_kind != 'repository-readme' OR source_rank <= ?)
        AND (? IS NULL OR source_kind != 'code' OR source_rank <= ?)
      ORDER BY candidate_id
    """
    params: list[Any] = [since, repository_limit, repository_limit, code_limit, code_limit]
    if limit is not None:
        sql += " LIMIT ?"
        params.append(limit)
    return [dict(row) for row in connection.execute(sql, params).fetchall()]


def cache_path(row: dict[str, Any]) -> Path:
    content_hash = str(row["content_hash"])
    return CACHE_ROOT / f"{int(row['document_id'])}-{content_hash[:16]}.md"


def download_document(row: dict[str, Any]) -> tuple[int, bytes]:
    document_id = int(row["document_id"])
    destination = cache_path(row)
    if destination.exists() and 0 < destination.stat().st_size <= MAX_DOCUMENT_BYTES:
        return document_id, destination.read_bytes()

    legacy = CACHE_ROOT / f"{document_id}.md"
    if legacy.exists() and 0 < legacy.stat().st_size <= MAX_DOCUMENT_BYTES:
        raw = legacy.read_bytes()
        decoded = raw.decode("utf-8", errors="replace")
        digest = hashlib.sha256(decoded.encode("utf-8")).hexdigest()
        if digest == str(row["content_hash"]):
            destination.write_bytes(raw)
            return document_id, raw

    repository = str(row["repository"])
    ref = quote(str(row["ref"]), safe="")
    path = quote(str(row["path"]), safe="/")
    url = f"https://raw.githubusercontent.com/{repository}/{ref}/{path}"
    result = subprocess.run(
        [
            "curl", "--fail", "--location", "--silent", "--show-error",
            "--max-time", "30", "--max-filesize", str(MAX_DOCUMENT_BYTES), url,
        ],
        check=False,
        capture_output=True,
        timeout=35,
    )
    if result.returncode != 0:
        detail = result.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"raw download failed ({result.returncode}): {detail[:500]}")
    if not result.stdout or len(result.stdout) > MAX_DOCUMENT_BYTES:
        raise RuntimeError("raw download returned an empty or oversized document")
    destination.write_bytes(result.stdout)
    return document_id, result.stdout


def batches(rows: list[dict[str, Any]], size: int) -> Iterable[list[dict[str, Any]]]:
    for start in range(0, len(rows), size):
        yield rows[start:start + size]


def aggregate_path(database: Path, since: str) -> Path:
    identity = hashlib.sha256(str(database.resolve()).encode("utf-8")).hexdigest()[:10]
    safe_since = since.replace("/", "-")
    return CACHE_ROOT / f"aggregate-{database.stem}-{safe_since}-{identity}.sqlite"


def aggregate_phrases(
    rows: list[dict[str, Any]],
    analyzer: JapaneseMarkdownAnalyzer,
    database: Path,
    since: str,
    stored_phrases: int,
    aggregate_db: Path | None = None,
) -> tuple[int, int, list[tuple[str, int, int, int, int]], int, int]:
    repository_ids = [int(row["repository_id"]) for row in rows]
    if len(repository_ids) != len(set(repository_ids)):
        raise RuntimeError("Phrase corpus must contain at most one document per repository")

    CACHE_ROOT.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(aggregate_db or aggregate_path(database, since))
    analyzed = 0
    failures = 0
    try:
        connection.execute("PRAGMA journal_mode = OFF")
        connection.execute("PRAGMA synchronous = OFF")
        connection.execute("DROP TABLE IF EXISTS stats")
        connection.execute(
            """
            CREATE TABLE stats (
              phrase_key TEXT NOT NULL,
              token_count INTEGER NOT NULL,
              occurrences INTEGER NOT NULL,
              documents INTEGER NOT NULL,
              repositories INTEGER NOT NULL,
              PRIMARY KEY(phrase_key, token_count)
            ) WITHOUT ROWID
            """
        )
        upsert = """
          INSERT INTO stats(
            phrase_key, token_count, occurrences, documents, repositories
          ) VALUES (?, ?, ?, 1, 1)
          ON CONFLICT(phrase_key, token_count) DO UPDATE SET
            occurrences=occurrences + excluded.occurrences,
            documents=documents + 1,
            repositories=repositories + 1
        """
        total_batches = math.ceil(len(rows) / DISCOVERY_BATCH_SIZE)
        for batch_number, batch in enumerate(batches(rows, DISCOVERY_BATCH_SIZE), start=1):
            contents, batch_failures = load_batch(batch)
            failures += batch_failures
            for row in batch:
                content = contents.get(int(row["document_id"]))
                if content is None:
                    continue
                phrases, _ = analyzer.analyze_phrases(content)
                connection.executemany(
                    upsert,
                    (
                        (phrase.key, phrase.token_count, phrase.occurrences)
                        for phrase in phrases
                    ),
                )
                analyzed += 1
            connection.commit()
            print(
                json.dumps(
                    {
                        "phase": "aggregate",
                        "batch": batch_number,
                        "batches": total_batches,
                        "documents": analyzed,
                        "failures": failures,
                    },
                    ensure_ascii=False,
                ),
                flush=True,
            )

        candidate_count, total_occurrences = connection.execute(
            "SELECT COUNT(*), COALESCE(SUM(occurrences), 0) FROM stats"
        ).fetchone()
        ranked = [
            (
                str(key), int(token_count), int(occurrences),
                int(documents), int(repositories),
            )
            for key, token_count, occurrences, documents, repositories
            in connection.execute(
                """
                SELECT phrase_key, token_count, occurrences, documents, repositories
                FROM stats
                ORDER BY occurrences DESC, documents DESC, repositories DESC,
                         phrase_key ASC, token_count ASC
                LIMIT ?
                """,
                (stored_phrases,),
            )
        ]
        return int(candidate_count), int(total_occurrences), ranked, analyzed, failures
    finally:
        connection.close()


def load_batch(rows: list[dict[str, Any]]) -> tuple[dict[int, str], int]:
    CACHE_ROOT.mkdir(parents=True, exist_ok=True)
    contents: dict[int, str] = {}
    failures = 0
    with ThreadPoolExecutor(max_workers=DOWNLOAD_WORKERS) as executor:
        futures = {executor.submit(download_document, row): row for row in rows}
        for future in as_completed(futures):
            row = futures[future]
            try:
                document_id, raw = future.result()
                contents[document_id] = raw.decode("utf-8", errors="replace")
            except Exception as error:
                failures += 1
                log(
                    "error",
                    "phrase source download failed",
                    documentId=row["document_id"],
                    repository=row["repository"],
                    path=row["path"],
                    error=str(error),
                )
    return contents, failures


def collect_contexts(
    rows: list[dict[str, Any]],
    analyzer: JapaneseMarkdownAnalyzer,
    selected: set[tuple[str, int]],
) -> tuple[
    dict[tuple[str, int], list[tuple[int, str, int, int]]],
    dict[tuple[str, int], Counter[str]],
]:
    contexts: dict[tuple[str, int], list[tuple[int, str, int, int]]] = defaultdict(list)
    displays: dict[tuple[str, int], Counter[str]] = defaultdict(Counter)
    total_batches = math.ceil(len(rows) / DISCOVERY_BATCH_SIZE)
    for batch_number, batch in enumerate(batches(rows, DISCOVERY_BATCH_SIZE), start=1):
        for row in batch:
            path = cache_path(row)
            if not path.exists():
                continue
            content = path.read_text(encoding="utf-8", errors="replace")
            phrases, phrase_contexts = analyzer.analyze_phrases(
                content,
                selected=selected,
                include_contexts=True,
            )
            by_identity = {(phrase.key, phrase.token_count): phrase for phrase in phrases}
            for identity, phrase in by_identity.items():
                displays[identity][phrase.display] += phrase.occurrences
            for context in phrase_contexts:
                identity = (context.key, context.token_count)
                if len(contexts[identity]) >= CONTEXTS_PER_PHRASE:
                    continue
                phrase = by_identity.get(identity)
                if phrase is None:
                    continue
                contexts[identity].append(
                    (int(row["document_id"]), context.snippet, context.line_number, phrase.occurrences)
                )
        print(
            json.dumps(
                {
                    "phase": "contexts",
                    "batch": batch_number,
                    "batches": total_batches,
                    "phrasesWithContexts": len(contexts),
                },
                ensure_ascii=False,
            ),
            flush=True,
        )
    return contexts, displays


def persist_results(
    connection: sqlite3.Connection,
    since: str,
    analyzed_documents: int,
    candidate_count: int,
    total_occurrences: int,
    displays: dict[tuple[str, int], Counter[str]],
    contexts: dict[tuple[str, int], list[tuple[int, str, int, int]]],
    ranked: list[tuple[str, int, int, int, int]],
) -> list[dict[str, Any]]:
    analyzed_at = now_tokyo()
    meta_columns = {
        str(row[1]) for row in connection.execute("PRAGMA table_info(phrase_analysis_meta)")
    }
    if "total_occurrences" not in meta_columns:
        connection.execute(
            "ALTER TABLE phrase_analysis_meta "
            "ADD COLUMN total_occurrences INTEGER NOT NULL DEFAULT 0"
        )
    connection.execute("BEGIN IMMEDIATE")
    try:
        connection.execute("DELETE FROM phrase_contexts")
        connection.execute("DELETE FROM phrases")
        phrase_ids: dict[tuple[str, int], int] = {}
        for key, token_count, occurrences, documents, repositories in ranked:
            identity = (key, token_count)
            display = displays[identity].most_common(1)[0][0]
            cursor = connection.execute(
                """
                INSERT INTO phrases(
                  phrase_key, display, token_count, occurrences, documents, repositories, analyzed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    key,
                    display,
                    token_count,
                    occurrences,
                    documents,
                    repositories,
                    analyzed_at,
                ),
            )
            phrase_ids[identity] = int(cursor.lastrowid)
        for key, token_count, _, _, _ in ranked:
            identity = (key, token_count)
            phrase_id = phrase_ids[identity]
            for document_id, snippet, line_number, document_occurrences in contexts.get(identity, []):
                connection.execute(
                    """
                    INSERT INTO phrase_contexts(
                      phrase_id, document_id, snippet, line_number, occurrences
                    ) VALUES (?, ?, ?, ?, ?)
                    """,
                    (phrase_id, document_id, snippet, line_number, document_occurrences),
                )
        connection.execute(
            """
            INSERT INTO phrase_analysis_meta(
              id, since, documents_analyzed, candidate_phrases, stored_phrases,
              total_occurrences, analyzed_at
            ) VALUES (1, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
              since=excluded.since,
              documents_analyzed=excluded.documents_analyzed,
              candidate_phrases=excluded.candidate_phrases,
              stored_phrases=excluded.stored_phrases,
              total_occurrences=excluded.total_occurrences,
              analyzed_at=excluded.analyzed_at
            """,
            (
                since, analyzed_documents, candidate_count, len(ranked),
                total_occurrences, analyzed_at,
            ),
        )
        connection.commit()
    except BaseException:
        connection.rollback()
        raise

    return [
        {
            "rank": index,
            "display": displays[(key, token_count)].most_common(1)[0][0],
            "tokenCount": token_count,
            "repositories": repositories,
            "occurrences": occurrences,
        }
        for index, (key, token_count, occurrences, _, repositories)
        in enumerate(ranked[:100], start=1)
    ]


def main() -> int:
    args = parse_args()
    if args.limit is not None and args.limit < 1:
        raise SystemExit("--limit must be positive")
    if args.stored_phrases < 100:
        raise SystemExit("--stored-phrases must be at least 100")
    if args.repository_limit is not None and args.repository_limit < 1:
        raise SystemExit("--repository-limit must be positive")
    if args.code_limit is not None and args.code_limit < 1:
        raise SystemExit("--code-limit must be positive")
    cleanup_logs()
    connection = open_database(args.db)
    try:
        rows = corpus_rows(
            connection,
            args.since,
            args.limit,
            args.repository_limit,
            args.code_limit,
        )
        if not rows:
            raise SystemExit("No analyzed direct-corpus documents found")
        analyzer = JapaneseMarkdownAnalyzer()
        candidate_count, total_occurrences, ranked, analyzed, failures = aggregate_phrases(
            rows,
            analyzer,
            args.db,
            args.since,
            args.stored_phrases,
        )
        selected = {(key, token_count) for key, token_count, _, _, _ in ranked}
        contexts, displays = collect_contexts(rows, analyzer, selected)
        top = persist_results(
            connection,
            args.since,
            analyzed,
            candidate_count,
            total_occurrences,
            displays,
            contexts,
            ranked,
        )
        summary = {
            "status": "completed",
            "documentsAnalyzed": analyzed,
            "downloadFailures": failures,
            "candidatePhrases": candidate_count,
            "totalOccurrences": total_occurrences,
            "storedPhrases": len(ranked),
            "top100": top,
        }
        log("info", "phrase analysis completed", **{key: value for key, value in summary.items() if key != "top100"})
        print(json.dumps(summary, ensure_ascii=False), flush=True)
        return 0
    except BaseException as error:
        log("error", "phrase analysis failed", error=str(error))
        raise
    finally:
        connection.close()


if __name__ == "__main__":
    raise SystemExit(main())
