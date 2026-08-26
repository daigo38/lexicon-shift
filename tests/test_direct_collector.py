import sys
import sqlite3
import unittest
from pathlib import Path


WORKER_DIR = Path(__file__).resolve().parent.parent / "worker"
sys.path.insert(0, str(WORKER_DIR))

from direct_collector import (  # noqa: E402
    SIZE_BUCKETS,
    atom_updated_at,
    build_commit_dates_query,
    candidate_from_item,
    date_range_status,
    candidate_source_filter,
    is_repository_search_query,
    parse_search_ref,
    repository_search_plan,
    reset_retryable_candidates,
    retryable_http_status,
    search_plan,
)


class DirectCollectorTest(unittest.TestCase):
    def test_parse_search_ref_keeps_full_commit_sha(self) -> None:
        url = "https://github.com/example/repo/blob/abc123/docs/%E6%A6%82%E8%A6%81.md"
        self.assertEqual(parse_search_ref(url, "docs/概要.md"), "abc123")

    def test_candidate_rejects_forks(self) -> None:
        item = {
            "path": "README.md",
            "sha": "blob123",
            "html_url": "https://github.com/example/repo/blob/commit123/README.md",
            "repository": {"full_name": "example/repo", "fork": True, "private": False},
        }
        self.assertIsNone(candidate_from_item(item, '"の" extension:md'))

    def test_search_plan_rotates_terms_before_deepening_pages(self) -> None:
        plan = list(search_plan(2))
        bucket_count = len(SIZE_BUCKETS)
        self.assertTrue(all(page == 1 for _, page in plan[:bucket_count]))
        self.assertTrue(all(page == 1 for _, page in plan[bucket_count:bucket_count * 2]))
        self.assertTrue(all('"の"' in query for query, _ in plan[:bucket_count]))
        self.assertTrue(all('"に"' in query for query, _ in plan[bucket_count:bucket_count * 2]))
        self.assertIn("size:1..511", plan[0][0])
        self.assertIn("extension:md", plan[0][0])

    def test_transient_github_server_errors_are_retryable(self) -> None:
        self.assertTrue(retryable_http_status(502))
        self.assertTrue(retryable_http_status(503))
        self.assertFalse(retryable_http_status(404))

    def test_atom_updated_at_reads_feed_timestamp(self) -> None:
        feed = b'''<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom">
        <updated>2025-08-06T12:42:18Z</updated></feed>'''
        self.assertEqual(atom_updated_at(feed), "2025-08-06T12:42:18Z")

    def test_date_range_status_includes_only_requested_period(self) -> None:
        self.assertEqual(
            date_range_status("2022-01-01T00:00:00Z", "2022-01-01", "2023-12-31"),
            "eligible",
        )
        self.assertEqual(
            date_range_status("2023-12-31T23:59:59Z", "2022-01-01", "2023-12-31"),
            "eligible",
        )
        self.assertEqual(
            date_range_status("2021-12-31T23:59:59Z", "2022-01-01", "2023-12-31"),
            "stale",
        )
        self.assertEqual(
            date_range_status("2024-01-01T00:00:00Z", "2022-01-01", "2023-12-31"),
            "too_new",
        )

    def test_repository_search_plan_partitions_by_creation_month(self) -> None:
        plan = list(repository_search_plan("2022-01-01", 2, "2023-12-31"))
        self.assertTrue(plan)
        self.assertIn("created:2023-12-01..2023-12-31", plan[0][0])
        self.assertIn("created:2022-01-01..2022-01-31", plan[-1][0])
        self.assertIn("in:readme", plan[0][0])
        self.assertIn("created:", plan[0][0])
        self.assertEqual([page for _, page in plan[:2]], [1, 2])

    def test_repository_source_detection_and_sql_filter(self) -> None:
        self.assertTrue(is_repository_search_query("日本語 in:readme created:2023-01-01..2023-01-31"))
        self.assertFalse(is_repository_search_query('"の" extension:md size:1..511'))
        self.assertEqual(
            candidate_source_filter("repository-readme", "c"),
            "AND c.search_query LIKE '%in:readme%'",
        )
        self.assertEqual(
            candidate_source_filter("code", "c"),
            "AND c.search_query NOT LIKE '%in:readme%'",
        )

    def test_commit_date_query_includes_ref_and_path(self) -> None:
        row = {
            "repository": "example/repo",
            "ref": "abc123",
            "path": "docs/概要.md",
        }
        query, variables = build_commit_dates_query([row])  # type: ignore[arg-type]
        self.assertIn("history(first: 1, path: $path0)", query)
        self.assertEqual(variables["expression0"], "abc123")
        self.assertEqual(variables["path0"], "docs/概要.md")

    def test_retry_reset_keeps_permanent_404_errors_quarantined(self) -> None:
        connection = sqlite3.connect(":memory:")
        connection.execute(
            "CREATE TABLE direct_candidates(since TEXT, status TEXT, error TEXT)"
        )
        connection.executemany(
            "INSERT INTO direct_candidates VALUES ('2022-01-01', 'verification_error', ?)",
            [("commit feed failed: 429",), ("commit feed failed: 404",)],
        )
        reset_retryable_candidates(connection, "2022-01-01")
        rows = connection.execute(
            "SELECT status, error FROM direct_candidates ORDER BY rowid"
        ).fetchall()
        self.assertEqual(rows[0], ("discovered", None))
        self.assertEqual(rows[1], ("verification_error", "commit feed failed: 404"))
        connection.close()


if __name__ == "__main__":
    unittest.main()
