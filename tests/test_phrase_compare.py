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
    increased_rank_key,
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
            10_000,
            10_000,
            True,
            True,
        )

        self.assertEqual(item.old_occurrences, 120)
        self.assertEqual(item.new_occurrences, 300)
        self.assertEqual(item.delta_occurrences, 180)
        self.assertAlmostEqual(item.share_ratio or 0, 2.5)

    def test_share_ratio_normalizes_by_the_whole_corpus(self) -> None:
        unchanged = difference(
            ("同じ割合", 2),
            PhraseStat("同じ割合", "同じ割合", 2, 10, 200),
            PhraseStat("同じ割合", "同じ割合", 2, 10, 100),
            1_000,
            1_000,
            2_000_000,
            1_000_000,
            True,
            True,
        )

        self.assertAlmostEqual(unchanged.new_share, unchanged.old_share)
        self.assertAlmostEqual(unchanged.share_ratio or 0, 1.0)

    def test_relative_growth_beats_a_larger_raw_increase(self) -> None:
        small_base = difference(
            ("小さい母数", 2),
            PhraseStat("小さい母数", "小さい母数", 2, 10, 5_000),
            PhraseStat("小さい母数", "小さい母数", 2, 10, 100),
            1_000,
            1_000,
            1_000_000,
            1_000_000,
            True,
            True,
        )
        large_base = difference(
            ("大きい母数", 2),
            PhraseStat("大きい母数", "大きい母数", 2, 10, 15_000),
            PhraseStat("大きい母数", "大きい母数", 2, 10, 10_000),
            1_000,
            1_000,
            1_000_000,
            1_000_000,
            True,
            True,
        )

        ranked = sorted([large_base, small_base], key=increased_rank_key)
        self.assertEqual(ranked[0].display, "小さい母数")
        self.assertAlmostEqual(small_base.share_ratio or 0, 50.0)
        self.assertAlmostEqual(large_base.share_ratio or 0, 1.5)

    def test_zero_occurrence_is_treated_as_one_for_the_ratio(self) -> None:
        appeared = difference(
            ("新出表現", 2),
            PhraseStat("新出表現", "新出表現", 2, 10, 100),
            None,
            1_000,
            1_000,
            1_000_000,
            1_000_000,
            True,
            True,
        )
        disappeared = difference(
            ("消えた表現", 2),
            None,
            PhraseStat("消えた表現", "消えた表現", 2, 10, 100),
            1_000,
            1_000,
            1_000_000,
            1_000_000,
            True,
            True,
        )

        self.assertEqual(appeared.old_occurrences, 0)
        self.assertAlmostEqual(appeared.share_ratio or 0, 100.0)
        self.assertEqual(disappeared.new_occurrences, 0)
        self.assertAlmostEqual(disappeared.share_ratio or 0, 0.01)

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
                new_share=0.01,
                old_share=0.001,
                share_ratio=10.0,
                share_delta=0.009,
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
            persist(
                database, 1_000, 1_000, 500, 500,
                50_000, 40_000, rows, rows,
            )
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
