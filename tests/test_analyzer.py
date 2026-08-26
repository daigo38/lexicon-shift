from __future__ import annotations

import sys
import unittest
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "worker"))

from analyzer import JapaneseMarkdownAnalyzer  # noqa: E402


class JapaneseMarkdownAnalyzerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.analyzer = JapaneseMarkdownAnalyzer()

    def test_extracts_content_words_and_omits_particles(self) -> None:
        result = self.analyzer.analyze(
            "# 概要\n\nGitHub上の公開リポジトリに、日本語の文書を追加して下さい。",
            "README.md",
        )
        self.assertIsNotNone(result)
        assert result is not None
        keys = {term.key for term in result.terms}
        self.assertIn("github", keys)
        self.assertIn("公開", keys)
        # Sudachi normalizes the spelling to the dictionary form while the UI
        # retains the most frequent surface form (リポジトリ).
        self.assertIn("リポジトリー", keys)
        self.assertIn("日本語", keys)
        self.assertIn("文書", keys)
        self.assertIn("追加", keys)
        self.assertNotIn("に", keys)
        self.assertNotIn("の", keys)
        self.assertNotIn("下さる", keys)

    def test_normalizes_inflected_verbs(self) -> None:
        result = self.analyzer.analyze(
            "作った設定を確認します。別の設定も作られました。",
            "verbs.md",
        )
        self.assertIsNotNone(result)
        assert result is not None
        counts = {term.key: term.occurrences for term in result.terms}
        self.assertGreaterEqual(counts.get("作る", 0), 2)
        self.assertGreaterEqual(counts.get("設定", 0), 2)

    def test_ignores_code_blocks_and_english_only_documents(self) -> None:
        result = self.analyzer.analyze(
            "# Example\n\n```ts\nconst secretToken = 1\n```\n\nEnglish documentation only.",
            "README.md",
        )
        self.assertIsNone(result)

    def test_keeps_latin_technical_terms_in_japanese_blocks(self) -> None:
        result = self.analyzer.analyze(
            "GitHub Actionsを利用してTypeScriptのテストを自動的に実行します。",
            "ci.md",
        )
        self.assertIsNotNone(result)
        assert result is not None
        keys = {term.key for term in result.terms}
        self.assertIn("github", keys)
        self.assertIn("actions", keys)
        self.assertIn("typescript", keys)

    def test_splits_oversized_blocks_before_sudachi_tokenization(self) -> None:
        source = "# 長い文書\n\n" + ("設定を実行します。" * 3_000)
        result = self.analyzer.analyze(source, "long.md")
        self.assertIsNotNone(result)
        assert result is not None
        counts = {term.key: term.occurrences for term in result.terms}
        self.assertEqual(counts["設定"], 3_000)
        self.assertEqual(counts["実行"], 3_000)

    def test_omits_grammatical_content_word_lookalikes(self) -> None:
        result = self.analyzer.analyze(
            "設定による変更という説明はなし。別の方法も実際には同じです。",
            "grammar.md",
        )
        self.assertIsNotNone(result)
        assert result is not None
        keys = {term.key for term in result.terms}
        self.assertTrue({"設定", "変更", "説明"}.issubset(keys))
        self.assertTrue({"よる", "言う", "なし", "別", "実際"}.isdisjoint(keys))

    def test_extracts_contiguous_phrases_with_function_words(self) -> None:
        result, _ = self.analyzer.analyze_phrases(
            "これはGitHub上の公開リポジトリではない。そうではありません。"
        )
        phrases = {(phrase.display, phrase.token_count) for phrase in result}

        self.assertIn(("ではない", 3), phrases)
        self.assertIn(("GitHub上の公開リポジトリ", 5), phrases)
        self.assertIn(("ではありません", 5), phrases)

    def test_phrase_extraction_does_not_cross_punctuation_or_code(self) -> None:
        result, _ = self.analyzer.analyze_phrases(
            "公開リポジトリです。設定を変更します。\n\n```text\n秘密の定型表現ではない\n```"
        )
        displays = {phrase.display for phrase in result}

        self.assertNotIn("です設定", displays)
        self.assertNotIn("秘密の定型表現", displays)


if __name__ == "__main__":
    unittest.main()
