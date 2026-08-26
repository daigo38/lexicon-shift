from __future__ import annotations

import sqlite3
import sys
import unittest
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "worker"))

from collector import refresh_term_rankings  # noqa: E402


class CollectorTest(unittest.TestCase):
    def test_refresh_term_rankings_materializes_aggregate_and_preferred_display(self) -> None:
        connection = sqlite3.connect(":memory:")
        connection.row_factory = sqlite3.Row
        connection.executescript((PROJECT_ROOT / "db" / "schema.sql").read_text(encoding="utf-8"))
        connection.executemany(
            """
            INSERT INTO repositories(id, full_name, html_url, collected_at)
            VALUES (?, ?, ?, '2026-08-25T00:00:00+09:00')
            """,
            [
                (1, "example/one", "https://example.com/one"),
                (2, "example/two", "https://example.com/two"),
            ],
        )
        connection.executemany(
            """
            INSERT INTO documents(
              id, repository_id, path, title, html_url, blob_oid, last_commit_at,
              content_hash, japanese_score, japanese_chars, analyzed_chars, collected_at
            ) VALUES (?, ?, ?, 'README', ?, ?, '2026-08-25T00:00:00Z', ?, 1, 10, 10,
                      '2026-08-25T00:00:00+09:00')
            """,
            [
                (1, 1, "one.md", "https://example.com/one.md", "one", "1" * 64),
                (2, 1, "two.md", "https://example.com/two.md", "two", "2" * 64),
                (3, 2, "three.md", "https://example.com/three.md", "three", "3" * 64),
            ],
        )
        connection.executemany(
            "INSERT INTO term_counts VALUES (?, 'github', ?, '名詞', ?)",
            [(1, "GitHub", 3), (2, "github", 2), (3, "GitHub", 1)],
        )

        refresh_term_rankings(connection)

        row = connection.execute("SELECT * FROM term_rankings").fetchone()
        self.assertIsNotNone(row)
        self.assertEqual(dict(row), {
            "term_key": "github",
            "display": "GitHub",
            "pos": "名詞",
            "occurrences": 6,
            "documents": 3,
            "repositories": 2,
        })
        meta = connection.execute("SELECT source_rows FROM term_ranking_meta WHERE id = 1").fetchone()
        self.assertEqual(meta[0], 3)

        connection.execute(
            "INSERT INTO term_counts VALUES (1, '解析', '解析', '名詞', 1)"
        )
        dirty_meta = connection.execute(
            "SELECT source_rows FROM term_ranking_meta WHERE id = 1"
        ).fetchone()
        self.assertEqual(dirty_meta[0], -1)
        connection.close()


if __name__ == "__main__":
    unittest.main()
