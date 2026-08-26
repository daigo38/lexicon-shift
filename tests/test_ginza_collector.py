from __future__ import annotations

import sys
import unittest
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "worker"))

from analyzer import JapaneseMarkdownAnalyzer  # noqa: E402
from ginza_collector import (  # noqa: E402
    MAX_GINZA_BYTES,
    analysis_cache_path,
    ginza_chunks,
    normalize_display,
    packed_blocks,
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


if __name__ == "__main__":
    unittest.main()
