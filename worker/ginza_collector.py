from __future__ import annotations

import argparse
import bisect
import hashlib
import json
import re
import resource
import sqlite3
import sys
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

import spacy
from ginza import bunsetu_spans

from analyzer import JAPANESE_RE, LATIN_RE, JapaneseMarkdownAnalyzer
from collector import DEFAULT_DB, cleanup_logs, log, now_tokyo, open_database
from phrase_collector import cache_path, corpus_rows


PROJECT_ROOT = Path(__file__).resolve().parent.parent
CACHE_ROOT = PROJECT_ROOT / ".cache" / "ginza"
MODEL_NAME = "ja_ginza"
CACHE_VERSION = 1
DOCUMENT_BATCH_SIZE = 5
PIPE_BATCH_SIZE = 1
MAX_GINZA_BYTES = 4_000
DEFAULT_MAX_RSS_MB = 950
STORED_PHRASES = 50_000
CONTEXTS_PER_PHRASE = 3
EDGE_PUNCTUATION_RE = re.compile(r"^[\s\W_]+|[\s\W_]+$", re.UNICODE)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Rank GiNZA bunsetsu in the cached direct Markdown corpus"
    )
    parser.add_argument("--since", default="2025-01-01")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--limit", type=int)
    parser.add_argument("--repository-limit", type=int)
    parser.add_argument("--code-limit", type=int)
    parser.add_argument("--stored-phrases", type=int, default=STORED_PHRASES)
    parser.add_argument(
        "--processes",
        type=int,
        default=1,
        help="GiNZA worker processes; only 1 is allowed to protect system memory",
    )
    parser.add_argument(
        "--max-rss-mb",
        type=int,
        default=DEFAULT_MAX_RSS_MB,
        help="Stop between document batches after this peak RSS is exceeded",
    )
    return parser.parse_args()


def analysis_cache_path(row: dict[str, Any]) -> Path:
    content_hash = str(row["content_hash"])
    return CACHE_ROOT / f"{int(row['document_id'])}-{content_hash[:16]}-v{CACHE_VERSION}.json"


def aggregate_path(database: Path, since: str) -> Path:
    identity = hashlib.sha256(str(database.resolve()).encode("utf-8")).hexdigest()[:10]
    safe_since = since.replace("/", "-")
    return CACHE_ROOT / f"aggregate-{database.stem}-{safe_since}-{identity}.sqlite"


def normalize_display(value: str) -> str:
    normalized = unicodedata.normalize("NFKC", value).strip()
    return EDGE_PUNCTUATION_RE.sub("", normalized).strip()


def rankable(display: str) -> bool:
    if len(display) < 2 or len(display) > 120:
        return False
    return bool(JAPANESE_RE.search(display) or LATIN_RE.search(display))


def load_model():
    return spacy.load(
        MODEL_NAME,
        disable=["ner", "morphologizer"],
        config={"components": {"compound_splitter": {"split_mode": "C"}}},
    )


def peak_rss_mb() -> int:
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    divisor = 1024 * 1024 if sys.platform == "darwin" else 1024
    return round(rss / divisor)


def ginza_chunks(text: str) -> list[str]:
    if len(text.encode("utf-8")) <= MAX_GINZA_BYTES:
        return [text]
    chunks: list[str] = []
    pieces: list[str] = []
    byte_count = 0
    for segment in re.split(r"(?<=[\s。！？、,.;:])", text):
        segment_bytes = len(segment.encode("utf-8"))
        if segment_bytes > MAX_GINZA_BYTES:
            if pieces:
                chunks.append("".join(pieces))
                pieces = []
                byte_count = 0
            raw = segment.encode("utf-8")
            start = 0
            while start < len(raw):
                end = min(start + MAX_GINZA_BYTES, len(raw))
                while end > start and end < len(raw) and raw[end] & 0xC0 == 0x80:
                    end -= 1
                chunks.append(raw[start:end].decode("utf-8"))
                start = end
            continue
        if pieces and byte_count + segment_bytes > MAX_GINZA_BYTES:
            chunks.append("".join(pieces))
            pieces = []
            byte_count = 0
        pieces.append(segment)
        byte_count += segment_bytes
    if pieces:
        chunks.append("".join(pieces))
    return chunks


def packed_blocks(
    analyzer: JapaneseMarkdownAnalyzer,
    source: str,
) -> list[tuple[str, list[tuple[int, int, str, int]]]]:
    separator = "\n。\n"
    separator_bytes = len(separator.encode("utf-8"))
    packed: list[tuple[str, list[tuple[int, int, str, int]]]] = []
    pieces: list[str] = []
    mappings: list[tuple[int, int, str, int]] = []
    byte_count = 0
    character_count = 0

    def flush() -> None:
        nonlocal pieces, mappings, byte_count, character_count
        if pieces:
            packed.append(("".join(pieces), mappings))
        pieces = []
        mappings = []
        byte_count = 0
        character_count = 0

    for block in analyzer.extract_blocks(source):
        if not analyzer.is_japanese_block(block):
            continue
        snippet = block.text if len(block.text) <= 220 else f"{block.text[:217]}…"
        for chunk in ginza_chunks(block.text):
            chunk_bytes = len(chunk.encode("utf-8"))
            extra_bytes = separator_bytes if pieces else 0
            if pieces and byte_count + extra_bytes + chunk_bytes > MAX_GINZA_BYTES:
                flush()
                extra_bytes = 0
            if pieces:
                pieces.append(separator)
                character_count += len(separator)
                byte_count += separator_bytes
            start = character_count
            pieces.append(chunk)
            character_count += len(chunk)
            byte_count += chunk_bytes
            mappings.append((start, character_count, snippet, block.line_number))
    flush()
    return packed


def analyze_batch(
    rows: list[dict[str, Any]],
    analyzer: JapaneseMarkdownAnalyzer,
    nlp,
    processes: int,
) -> int:
    work: list[tuple[str, tuple[int, list[tuple[int, int, str, int]]]]] = []
    results: dict[int, dict[str, Any]] = {}
    for row in rows:
        document_id = int(row["document_id"])
        results[document_id] = {
            "counts": Counter(),
            "displays": defaultdict(Counter),
            "contexts": {},
        }
        source_path = cache_path(row)
        if not source_path.exists():
            raise FileNotFoundError(f"Cached Markdown is missing: {source_path}")
        source = source_path.read_text(encoding="utf-8", errors="replace")
        for text, mappings in packed_blocks(analyzer, source):
            work.append((text, (document_id, mappings)))

    for doc, context in nlp.pipe(
        work,
        as_tuples=True,
        batch_size=PIPE_BATCH_SIZE,
        n_process=processes,
    ):
        document_id, mappings = context
        mapping_starts = [mapping[0] for mapping in mappings]
        document = results[document_id]
        for span in bunsetu_spans(doc):
            start = span.start
            end = span.end
            while start < end and doc[start].is_punct:
                start += 1
            while start < end and doc[end - 1].is_punct:
                end -= 1
            if start >= end:
                continue
            display = normalize_display(doc[start:end].text)
            if not rankable(display):
                continue
            key = analyzer.normalize_key(display)
            token_count = sum(1 for token in doc[start:end] if not token.is_punct)
            identity = (key, token_count)
            mapping_index = max(0, bisect.bisect_right(mapping_starts, span.start_char) - 1)
            _, _, snippet, line_number = mappings[mapping_index]
            document["counts"][identity] += 1
            document["displays"][identity][display] += 1
            document["contexts"].setdefault(
                identity,
                {
                    "snippet": snippet,
                    "lineNumber": line_number,
                },
            )

    CACHE_ROOT.mkdir(parents=True, exist_ok=True)
    for row in rows:
        document_id = int(row["document_id"])
        document = results[document_id]
        phrases = []
        for (key, token_count), occurrences in document["counts"].items():
            context = document["contexts"][(key, token_count)]
            phrases.append({
                "key": key,
                "display": document["displays"][(key, token_count)].most_common(1)[0][0],
                "tokenCount": token_count,
                "occurrences": occurrences,
                "snippet": context["snippet"],
                "lineNumber": context["lineNumber"],
            })
        payload = {
            "version": CACHE_VERSION,
            "model": MODEL_NAME,
            "documentId": document_id,
            "phrases": phrases,
        }
        analysis_cache_path(row).write_text(
            json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
            encoding="utf-8",
        )
    return len(work)


def ensure_analysis_cache(
    rows: list[dict[str, Any]],
    analyzer: JapaneseMarkdownAnalyzer,
    processes: int,
    max_rss_mb: int,
) -> None:
    missing = [row for row in rows if not analysis_cache_path(row).exists()]
    if not missing:
        return
    nlp = load_model()
    total_batches = (len(missing) + DOCUMENT_BATCH_SIZE - 1) // DOCUMENT_BATCH_SIZE
    for start in range(0, len(missing), DOCUMENT_BATCH_SIZE):
        batch = missing[start:start + DOCUMENT_BATCH_SIZE]
        blocks = analyze_batch(batch, analyzer, nlp, processes)
        batch_number = start // DOCUMENT_BATCH_SIZE + 1
        completed = min(start + len(batch), len(missing))
        progress = {
            "phase": "ginza",
            "batch": batch_number,
            "batches": total_batches,
            "documents": completed,
            "totalDocuments": len(missing),
            "blocks": blocks,
            "peakRssMb": peak_rss_mb(),
        }
        if batch_number == 1 or completed == len(missing) or completed % 25 == 0:
            log("info", "GiNZA batch analyzed", **progress)
            print(json.dumps(progress, ensure_ascii=False), flush=True)
        if progress["peakRssMb"] > max_rss_mb:
            raise MemoryError(
                f"GiNZA peak RSS {progress['peakRssMb']}MB exceeded limit {max_rss_mb}MB"
            )


def aggregate(
    rows: list[dict[str, Any]],
    stored_phrases: int,
    aggregate_db: Path,
) -> tuple[int, int, list[tuple[str, int, int, int]]]:
    repository_ids = [int(row["repository_id"]) for row in rows]
    if len(repository_ids) != len(set(repository_ids)):
        raise RuntimeError("GiNZA corpus must contain at most one document per repository")
    CACHE_ROOT.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(aggregate_db)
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
              repositories INTEGER NOT NULL,
              PRIMARY KEY(phrase_key, token_count)
            ) WITHOUT ROWID
            """
        )
        upsert = """
          INSERT INTO stats(phrase_key, token_count, occurrences, repositories)
          VALUES (?, ?, ?, 1)
          ON CONFLICT(phrase_key, token_count) DO UPDATE SET
            occurrences=occurrences + excluded.occurrences,
            repositories=repositories + 1
        """
        for index, row in enumerate(rows, start=1):
            payload = json.loads(analysis_cache_path(row).read_text(encoding="utf-8"))
            connection.executemany(
                upsert,
                (
                    (str(phrase["key"]), int(phrase["tokenCount"]), int(phrase["occurrences"]))
                    for phrase in payload["phrases"]
                ),
            )
            if index % 25 == 0:
                connection.commit()
        connection.commit()
        candidate_count = int(connection.execute("SELECT COUNT(*) FROM stats").fetchone()[0])
        total_occurrences = int(
            connection.execute("SELECT COALESCE(SUM(occurrences), 0) FROM stats").fetchone()[0]
        )
        ranked = [
            (str(key), int(token_count), int(occurrences), int(repositories))
            for key, token_count, occurrences, repositories in connection.execute(
                """
                SELECT phrase_key, token_count, occurrences, repositories
                FROM stats
                ORDER BY occurrences DESC, repositories DESC, phrase_key ASC, token_count ASC
                LIMIT ?
                """,
                (stored_phrases,),
            )
        ]
        return candidate_count, total_occurrences, ranked
    finally:
        connection.close()


def collect_contexts(
    rows: list[dict[str, Any]],
    selected: set[tuple[str, int]],
) -> tuple[
    dict[tuple[str, int], list[tuple[int, str, int, int]]],
    dict[tuple[str, int], Counter[str]],
]:
    contexts: dict[tuple[str, int], list[tuple[int, str, int, int]]] = defaultdict(list)
    displays: dict[tuple[str, int], Counter[str]] = defaultdict(Counter)
    for row in rows:
        document_id = int(row["document_id"])
        payload = json.loads(analysis_cache_path(row).read_text(encoding="utf-8"))
        for phrase in payload["phrases"]:
            identity = (str(phrase["key"]), int(phrase["tokenCount"]))
            if identity not in selected:
                continue
            count = int(phrase["occurrences"])
            displays[identity][str(phrase["display"])] += count
            if len(contexts[identity]) < CONTEXTS_PER_PHRASE:
                contexts[identity].append((
                    document_id,
                    str(phrase["snippet"]),
                    int(phrase["lineNumber"]),
                    count,
                ))
    return contexts, displays


def persist_results(
    connection: sqlite3.Connection,
    since: str,
    analyzed_documents: int,
    candidate_count: int,
    total_occurrences: int,
    displays: dict[tuple[str, int], Counter[str]],
    contexts: dict[tuple[str, int], list[tuple[int, str, int, int]]],
    ranked: list[tuple[str, int, int, int]],
) -> None:
    analyzed_at = now_tokyo()
    meta_columns = {
        str(row[1]) for row in connection.execute("PRAGMA table_info(ginza_analysis_meta)")
    }
    if "total_occurrences" not in meta_columns:
        connection.execute(
            "ALTER TABLE ginza_analysis_meta "
            "ADD COLUMN total_occurrences INTEGER NOT NULL DEFAULT 0"
        )
        connection.commit()
    connection.execute("BEGIN IMMEDIATE")
    try:
        connection.execute("DELETE FROM ginza_phrase_contexts")
        connection.execute("DELETE FROM ginza_phrases")
        phrase_ids: dict[tuple[str, int], int] = {}
        for key, token_count, occurrences, repositories in ranked:
            identity = (key, token_count)
            cursor = connection.execute(
                """
                INSERT INTO ginza_phrases(
                  phrase_key, display, token_count, occurrences, documents,
                  repositories, analyzed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    key,
                    displays[identity].most_common(1)[0][0],
                    token_count,
                    occurrences,
                    repositories,
                    repositories,
                    analyzed_at,
                ),
            )
            phrase_ids[identity] = int(cursor.lastrowid)
        for identity, phrase_id in phrase_ids.items():
            for document_id, snippet, line_number, count in contexts.get(identity, []):
                connection.execute(
                    """
                    INSERT INTO ginza_phrase_contexts(
                      phrase_id, document_id, snippet, line_number, occurrences
                    ) VALUES (?, ?, ?, ?, ?)
                    """,
                    (phrase_id, document_id, snippet, line_number, count),
                )
        connection.execute(
            """
            INSERT INTO ginza_analysis_meta(
              id, since, model, documents_analyzed, candidate_phrases,
              stored_phrases, total_occurrences, analyzed_at
            ) VALUES (1, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
              since=excluded.since,
              model=excluded.model,
              documents_analyzed=excluded.documents_analyzed,
              candidate_phrases=excluded.candidate_phrases,
              stored_phrases=excluded.stored_phrases,
              total_occurrences=excluded.total_occurrences,
              analyzed_at=excluded.analyzed_at
            """,
            (
                since,
                MODEL_NAME,
                analyzed_documents,
                candidate_count,
                len(ranked),
                total_occurrences,
                analyzed_at,
            ),
        )
        connection.commit()
    except BaseException:
        connection.rollback()
        raise


def main() -> int:
    args = parse_args()
    if args.limit is not None and args.limit < 1:
        raise SystemExit("--limit must be positive")
    if args.stored_phrases < 100:
        raise SystemExit("--stored-phrases must be at least 100")
    if args.processes != 1:
        raise SystemExit("--processes must be 1; GiNZA multiprocessing can exhaust system memory")
    if args.max_rss_mb < 256:
        raise SystemExit("--max-rss-mb must be at least 256")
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
        unavailable = [row for row in rows if not cache_path(row).exists()]
        if unavailable:
            log(
                "info",
                "GiNZA skipped documents without cached Markdown",
                documents=len(unavailable),
            )
            rows = [row for row in rows if cache_path(row).exists()]
        analyzer = JapaneseMarkdownAnalyzer()
        ensure_analysis_cache(rows, analyzer, args.processes, args.max_rss_mb)
        candidate_count, total_occurrences, ranked = aggregate(
            rows,
            args.stored_phrases,
            aggregate_path(args.db, args.since),
        )
        if peak_rss_mb() > args.max_rss_mb:
            raise MemoryError(
                f"GiNZA peak RSS {peak_rss_mb()}MB exceeded limit {args.max_rss_mb}MB"
            )
        selected = {(key, token_count) for key, token_count, _, _ in ranked}
        contexts, displays = collect_contexts(rows, selected)
        persist_results(
            connection,
            args.since,
            len(rows),
            candidate_count,
            total_occurrences,
            displays,
            contexts,
            ranked,
        )
        summary = {
            "status": "completed",
            "model": MODEL_NAME,
            "documentsAnalyzed": len(rows),
            "documentsSkipped": len(unavailable),
            "candidatePhrases": candidate_count,
            "storedPhrases": len(ranked),
            "totalOccurrences": total_occurrences,
            "peakRssMb": peak_rss_mb(),
        }
        log("info", "GiNZA analysis completed", **summary)
        print(json.dumps(summary, ensure_ascii=False), flush=True)
        return 0
    except BaseException as error:
        log("error", "GiNZA analysis failed", error=str(error))
        raise
    finally:
        connection.close()


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except MemoryError as error:
        print(
            json.dumps(
                {"status": "restart-required", "reason": str(error)},
                ensure_ascii=False,
            ),
            flush=True,
        )
        raise SystemExit(75) from error
