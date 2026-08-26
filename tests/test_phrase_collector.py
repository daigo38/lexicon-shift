from __future__ import annotations

import sys
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "worker"))

from analyzer import JapaneseMarkdownAnalyzer  # noqa: E402
from phrase_collector import aggregate_phrases, cache_path, corpus_rows  # noqa: E402


class PhraseCollectorTest(unittest.TestCase):
    def test_cache_path_changes_with_document_content(self) -> None:
        first = cache_path({"document_id": 42, "content_hash": "a" * 64})
        second = cache_path({"document_id": 42, "content_hash": "b" * 64})

        self.assertNotEqual(first, second)
        self.assertEqual(first.name, "42-aaaaaaaaaaaaaaaa.md")

    def test_corpus_rows_applies_independent_source_limits(self) -> None:
        connection = sqlite3.connect(":memory:")
        connection.row_factory = sqlite3.Row
        connection.executescript(
            """
            CREATE TABLE direct_candidates(
              id INTEGER PRIMARY KEY, repository TEXT, path TEXT, ref TEXT,
              search_query TEXT, since TEXT, status TEXT
            );
            CREATE TABLE repositories(id INTEGER PRIMARY KEY, full_name TEXT);
            CREATE TABLE documents(
              id INTEGER PRIMARY KEY, repository_id INTEGER, path TEXT,
              content_hash TEXT, html_url TEXT
            );
            """
        )
        for index in range(1, 7):
            repository = f"example/repo-{index}"
            query = "日本語 in:readme" if index <= 3 else '"の" extension:md'
            connection.execute("INSERT INTO repositories VALUES (?, ?)", (index, repository))
            connection.execute(
                "INSERT INTO documents VALUES (?, ?, 'README.md', ?, ?)",
                (index, index, str(index) * 64, f"https://example.com/{index}"),
            )
            connection.execute(
                "INSERT INTO direct_candidates VALUES (?, ?, 'README.md', 'main', ?, '2025-01-01', 'analyzed')",
                (index, repository, query),
            )
        rows = corpus_rows(connection, "2025-01-01", None, 2, 1)
        self.assertEqual([row["repository"] for row in rows], [
            "example/repo-1", "example/repo-2", "example/repo-4",
        ])
        connection.close()

    def test_aggregate_ranks_every_occurrence_including_document_repetition(self) -> None:
        rows = [
            {"document_id": 1, "repository_id": 1},
            {"document_id": 2, "repository_id": 2},
        ]
        contents = {
            1: "公開リポジトリではない。公開リポジトリではない。",
            2: "別の説明です。",
        }
        with tempfile.TemporaryDirectory() as directory, patch(
            "phrase_collector.load_batch", return_value=(contents, 0)
        ):
            candidates, total_occurrences, ranked, analyzed, failures = aggregate_phrases(
                rows,
                JapaneseMarkdownAnalyzer(),
                Path(directory) / "corpus.sqlite",
                "2025-01-01",
                100,
                Path(directory) / "aggregate.sqlite",
            )

        repeated = next(item for item in ranked if item[0] == "公開リポジトリではない")
        self.assertGreater(candidates, 0)
        self.assertEqual(analyzed, 2)
        self.assertEqual(failures, 0)
        self.assertGreater(total_occurrences, 0)
        self.assertEqual(repeated[2], 2)
        self.assertEqual(repeated[3], 1)


if __name__ == "__main__":
    unittest.main()
