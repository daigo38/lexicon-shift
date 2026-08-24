import sys
import unittest
from pathlib import Path


WORKER_DIR = Path(__file__).resolve().parent.parent / "worker"
sys.path.insert(0, str(WORKER_DIR))

from direct_collector import (  # noqa: E402
    SIZE_BUCKETS,
    atom_updated_at,
    candidate_from_item,
    parse_search_ref,
    repository_search_plan,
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

    def test_search_plan_deepens_one_term_before_switching_terms(self) -> None:
        plan = list(search_plan(2))
        bucket_count = len(SIZE_BUCKETS)
        self.assertTrue(all(page == 1 for _, page in plan[:bucket_count]))
        self.assertTrue(all(page == 2 for _, page in plan[bucket_count:bucket_count * 2]))
        self.assertTrue(all('"の"' in query for query, _ in plan[:bucket_count * 2]))
        self.assertIn("size:1..511", plan[0][0])
        self.assertIn("extension:md", plan[0][0])

    def test_atom_updated_at_reads_feed_timestamp(self) -> None:
        feed = b'''<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom">
        <updated>2025-08-06T12:42:18Z</updated></feed>'''
        self.assertEqual(atom_updated_at(feed), "2025-08-06T12:42:18Z")

    def test_repository_search_plan_partitions_by_creation_month(self) -> None:
        plan = list(repository_search_plan("2025-01-01", 2))
        self.assertTrue(plan)
        self.assertIn("in:readme", plan[0][0])
        self.assertIn("created:", plan[0][0])
        self.assertEqual([page for _, page in plan[:2]], [1, 2])


if __name__ == "__main__":
    unittest.main()
