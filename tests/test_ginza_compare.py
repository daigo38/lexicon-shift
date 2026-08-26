from __future__ import annotations

import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "worker"))

from ginza_compare import build_differences, load_corpus, persist  # noqa: E402
from phrase_compare import PhraseStat  # noqa: E402


class GinzaCompareTest(unittest.TestCase):
    def test_build_differences_ranks_by_normalized_occurrence_share(self) -> None:
        new = {
            ("急増", 2): PhraseStat("急増", "急増", 2, 100, 5_000),
            ("微増", 2): PhraseStat("微増", "微増", 2, 100, 15_000),
        }
        old = {
            ("急増", 2): PhraseStat("急増", "急増", 2, 10, 100),
            ("微増", 2): PhraseStat("微増", "微増", 2, 90, 10_000),
        }

        increased, decreased = build_differences(
            10_000, 10_000, 1_000_000, 1_000_000, new, old, 10_000
        )

        self.assertEqual([item.display for item in increased], ["急増", "微増"])
        self.assertEqual(decreased, [])

    def test_persist_uses_independent_ginza_tables(self) -> None:
        stats = {
            ("GitHub上の", 2): PhraseStat("GitHub上の", "GitHub上の", 2, 20, 100)
        }
        increased, _ = build_differences(
            100, 100, 10_000, 10_000, stats, {}, 10_000
        )
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "comparison.sqlite"
            persist(database, 100, 100, 1, 0, 10_000, 10_000, increased, [])
            connection = sqlite3.connect(database)
            try:
                ginza_count = connection.execute(
                    "SELECT COUNT(*) FROM ginza_phrase_differences"
                ).fetchone()[0]
                sudachi_count = connection.execute(
                    "SELECT COUNT(*) FROM phrase_differences"
                ).fetchone()[0]
            finally:
                connection.close()

        self.assertEqual(ginza_count, 1)
        self.assertEqual(sudachi_count, 0)

    def test_load_corpus_requires_full_occurrence_metadata(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "corpus.sqlite"
            connection = sqlite3.connect(database)
            connection.executescript(
                """
                CREATE TABLE ginza_analysis_meta(
                  id INTEGER PRIMARY KEY,
                  documents_analyzed INTEGER NOT NULL,
                  total_occurrences INTEGER NOT NULL
                );
                CREATE TABLE ginza_phrases(
                  phrase_key TEXT,
                  display TEXT,
                  token_count INTEGER,
                  repositories INTEGER,
                  occurrences INTEGER
                );
                INSERT INTO ginza_analysis_meta VALUES(1, 100, 1000);
                INSERT INTO ginza_phrases VALUES('公開リポジトリ', '公開リポジトリ', 2, 10, 30);
                """
            )
            connection.commit()
            connection.close()

            documents, total, stats = load_corpus(database)

        self.assertEqual(documents, 100)
        self.assertEqual(total, 1000)
        self.assertEqual(stats[("公開リポジトリ", 2)].occurrences, 30)


if __name__ == "__main__":
    unittest.main()
