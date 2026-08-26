from __future__ import annotations

import sys
import sqlite3
import tempfile
import unittest
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "worker"))

from analyzer import JapaneseMarkdownAnalyzer  # noqa: E402
from phrase_compare import (  # noqa: E402
    DEFAULT_DIFFERENCE_LIMIT,
    Difference,
    PhraseStat,
    closed_phrases,
    difference,
    is_complete_expression,
    persist,
)


class PhraseCompareTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.analyzer = JapaneseMarkdownAnalyzer()

    def test_incomplete_conjugation_is_removed_but_negative_connector_remains(self) -> None:
        self.assertFalse(is_complete_expression("してい", self.analyzer))
        self.assertFalse(is_complete_expression("ありませ", self.analyzer))
        self.assertFalse(is_complete_expression("することが", self.analyzer))
        self.assertFalse(is_complete_expression("場合は", self.analyzer))
        self.assertTrue(is_complete_expression("しています", self.analyzer))
        self.assertTrue(is_complete_expression("ではなく", self.analyzer))
        self.assertTrue(is_complete_expression("として", self.analyzer))
        self.assertTrue(is_complete_expression("について", self.analyzer))

    def test_closed_phrase_removes_a_shorter_expression_with_same_coverage(self) -> None:
        stats = {
            ("ありませ", 2): PhraseStat("ありませ", "ありませ", 2, 100, 200),
            ("ありません", 3): PhraseStat("ありません", "ありません", 3, 100, 200),
        }
        closed = closed_phrases(stats, self.analyzer)

        self.assertNotIn(("ありませ", 2), closed)
        self.assertIn(("ありません", 3), closed)

    def test_difference_counts_every_occurrence(self) -> None:
        item = difference(
            ("ではない", 3),
            PhraseStat("ではない", "ではない", 3, 100, 300),
            PhraseStat("ではない", "ではない", 3, 50, 120),
            1_000,
            1_000,
            True,
            True,
        )

        self.assertEqual(item.old_occurrences, 120)
        self.assertEqual(item.new_occurrences, 300)
        self.assertEqual(item.delta_occurrences, 180)

    def test_persist_keeps_more_than_the_preview_limit(self) -> None:
        self.assertEqual(DEFAULT_DIFFERENCE_LIMIT, 10_000)
        rows = [
            Difference(
                display=f"表現{rank}",
                phrase_key=f"表現{rank}",
                token_count=2,
                new_repositories=100 + rank,
                old_repositories=rank,
                new_occurrences=500 + rank,
                old_occurrences=rank,
                delta_occurrences=500,
                new_rate=0.1,
                old_rate=0.01,
                delta_points=9.0,
                lift=10.0,
                z_score=5.0,
                complete=True,
                closed=True,
            )
            for rank in range(150)
        ]
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "comparison.sqlite"
            persist(database, 1_000, 1_000, 500, 500, rows, rows)
            connection = sqlite3.connect(database)
            try:
                counts = dict(connection.execute(
                    "SELECT direction, COUNT(*) FROM phrase_differences GROUP BY direction"
                ).fetchall())
            finally:
                connection.close()

        self.assertEqual(counts, {"decreased": 150, "increased": 150})


if __name__ == "__main__":
    unittest.main()
