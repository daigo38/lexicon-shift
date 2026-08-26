from __future__ import annotations

import sys
import sqlite3
import tempfile
import unittest
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "worker"))

from analyzer import JapaneseMarkdownAnalyzer  # noqa: E402
from ginza_collector import (  # noqa: E402
    MAX_GINZA_BYTES,
    aggregate_path,
    analysis_cache_path,
    ginza_chunks,
    normalize_display,
    packed_blocks,
    persist_results,
    rankable,
)


class GinzaCollectorTest(unittest.TestCase):
    def test_normalize_display_removes_only_edge_punctuation(self) -> None:
        self.assertEqual(normalize_display("「返します。」"), "返します")
        self.assertEqual(normalize_display("GitHub上の"), "GitHub上の")

    def test_rankable_keeps_japanese_and_latin_bunsetsu(self) -> None:
        self.assertTrue(rankable("公開リポジトリではない"))
        self.assertTrue(rankable("GitHub上の"))
        self.assertFalse(rankable("。"))

    def test_cache_path_includes_document_hash_and_format_version(self) -> None:
        path = analysis_cache_path({"document_id": 42, "content_hash": "a" * 64})
        self.assertEqual(path.name, "42-aaaaaaaaaaaaaaaa-v1.json")

    def test_aggregate_database_is_isolated_by_corpus(self) -> None:
        current = aggregate_path(PROJECT_ROOT / "data" / "lexicon.sqlite", "2025-01-01")
        old = aggregate_path(
            PROJECT_ROOT / "data" / "lexicon-2022-2023.sqlite",
            "2022-01-01",
        )

        self.assertNotEqual(current, old)
        self.assertIn("lexicon-2022-2023", old.name)

    def test_packed_blocks_preserve_boundaries_under_tokenizer_limit(self) -> None:
        analyzer = JapaneseMarkdownAnalyzer()
        source = "\n\n".join(f"段落{index}の公開リポジトリです。" for index in range(5_000))
        packed = packed_blocks(analyzer, source)

        self.assertGreater(len(packed), 1)
        self.assertTrue(all(len(text.encode("utf-8")) <= MAX_GINZA_BYTES for text, _ in packed))
        self.assertEqual(sum(len(mappings) for _, mappings in packed), 5_000)

    def test_ginza_chunks_split_oversized_continuous_text_safely(self) -> None:
        chunks = ginza_chunks("設定" * 10_000)

        self.assertGreater(len(chunks), 1)
        self.assertTrue(all(len(chunk.encode("utf-8")) <= MAX_GINZA_BYTES for chunk in chunks))
        self.assertEqual("".join(chunks), "設定" * 10_000)

    def test_persist_adds_total_occurrences_to_an_existing_database(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            connection = sqlite3.connect(Path(directory) / "old-schema.sqlite")
            connection.executescript(
                """
                CREATE TABLE ginza_phrases(
                  id INTEGER PRIMARY KEY AUTOINCREMENT,
                  phrase_key TEXT,
                  display TEXT,
                  token_count INTEGER,
                  occurrences INTEGER,
                  documents INTEGER,
                  repositories INTEGER,
                  analyzed_at TEXT
                );
                CREATE TABLE ginza_phrase_contexts(
                  phrase_id INTEGER,
                  document_id INTEGER,
                  snippet TEXT,
                  line_number INTEGER,
                  occurrences INTEGER
                );
                CREATE TABLE ginza_analysis_meta(
                  id INTEGER PRIMARY KEY,
                  since TEXT,
                  model TEXT,
                  documents_analyzed INTEGER,
                  candidate_phrases INTEGER,
                  stored_phrases INTEGER,
                  analyzed_at TEXT
                );
                """
            )

            persist_results(connection, "2022-01-01", 100, 500, 2_000, {}, {}, [])
            columns = {
                row[1] for row in connection.execute("PRAGMA table_info(ginza_analysis_meta)")
            }
            total = connection.execute(
                "SELECT total_occurrences FROM ginza_analysis_meta WHERE id = 1"
            ).fetchone()[0]
            connection.close()

        self.assertIn("total_occurrences", columns)
        self.assertEqual(total, 2_000)


if __name__ == "__main__":
    unittest.main()
