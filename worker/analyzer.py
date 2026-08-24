from __future__ import annotations

import argparse
import json
import re
import sys
import unicodedata
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass
from pathlib import Path

from markdown_it import MarkdownIt
from sudachipy import dictionary, tokenizer


JAPANESE_RE = re.compile(r"[\u3040-\u30ff\u3400-\u9fff]")
LATIN_RE = re.compile(r"[A-Za-z]")
ONLY_SYMBOLS_RE = re.compile(r"^[\W_]+$", re.UNICODE)
URL_RE = re.compile(r"https?://\S+|www\.\S+", re.IGNORECASE)
MAX_TOKENIZER_BYTES = 40_000

CONTENT_POS = {"名詞", "動詞", "形容詞", "副詞"}
STOP_TERMS = {
    "する", "為る", "ある", "有る", "いる", "居る", "なる", "成る",
    "れる", "られる", "できる", "出来る", "こと", "事", "もの", "物",
    "これ", "それ", "あれ", "ここ", "そこ", "ため", "よう", "場合",
    "ところ", "とき", "時", "ほう", "方", "すべて", "全て", "各",
    "及び", "また", "さらに", "そして", "ただし", "なお", "以下", "以上",
    "その他", "今回", "現在", "可能", "必要", "同様", "一つ", "二つ",
    "下さる", "くださる", "下さい", "ください", "頂く", "いただく",
    "お願い", "ござる", "無い", "ない", "見る", "行う", "行く", "来る",
    "前", "後", "次", "最初", "最後", "数", "側", "箇所", "方法",
    "よる", "因る", "依る", "言う", "いう", "つく", "付く", "なし", "無し",
    "上", "別", "他", "そのまま", "先", "自分", "実際",
}


@dataclass(frozen=True)
class TextBlock:
    text: str
    line_number: int
    kind: str


@dataclass(frozen=True)
class Term:
    key: str
    display: str
    pos: str
    occurrences: int


@dataclass(frozen=True)
class Context:
    key: str
    snippet: str
    line_number: int


@dataclass(frozen=True)
class AnalysisResult:
    title: str
    japanese_score: float
    japanese_chars: int
    analyzed_chars: int
    terms: list[Term]
    contexts: list[Context]


class JapaneseMarkdownAnalyzer:
    def __init__(self) -> None:
        self.markdown = MarkdownIt("commonmark")
        self.tokenizer = dictionary.Dictionary().create()
        self.mode = tokenizer.Tokenizer.SplitMode.B

    def extract_blocks(self, source: str) -> list[TextBlock]:
        blocks: list[TextBlock] = []
        for token in self.markdown.parse(source):
            if token.type != "inline" or not token.children:
                continue
            pieces: list[str] = []
            for child in token.children:
                if child.type == "text":
                    pieces.append(child.content)
                elif child.type in {"softbreak", "hardbreak"}:
                    pieces.append(" ")
            text = URL_RE.sub(" ", "".join(pieces))
            text = unicodedata.normalize("NFKC", re.sub(r"\s+", " ", text)).strip()
            if not text:
                continue
            line_number = token.map[0] + 1 if token.map else 1
            blocks.append(TextBlock(text=text, line_number=line_number, kind=token.type))
        return blocks

    @staticmethod
    def language_stats(text: str) -> tuple[float, int, int]:
        japanese = len(JAPANESE_RE.findall(text))
        latin = len(LATIN_RE.findall(text))
        denominator = japanese + latin
        return (japanese / denominator if denominator else 0.0, japanese, denominator)

    @staticmethod
    def is_japanese_block(block: TextBlock) -> bool:
        score, japanese, _ = JapaneseMarkdownAnalyzer.language_stats(block.text)
        return japanese >= 4 and score >= 0.10

    @staticmethod
    def title_from_blocks(blocks: list[TextBlock], fallback: str) -> str:
        if not blocks:
            return fallback
        first = blocks[0].text.strip()
        return first[:120] if first else fallback

    @staticmethod
    def normalize_key(value: str) -> str:
        value = unicodedata.normalize("NFKC", value).strip()
        if LATIN_RE.search(value):
            return value.casefold()
        return value

    @staticmethod
    def tokenizable_chunks(text: str) -> list[str]:
        if len(text.encode("utf-8")) <= MAX_TOKENIZER_BYTES:
            return [text]
        chunks: list[str] = []
        buffer: list[str] = []
        buffer_bytes = 0
        segments = re.split(r"(?<=[\s。！？、,.;:])", text)
        for segment in segments:
            segment_bytes = len(segment.encode("utf-8"))
            if segment_bytes > MAX_TOKENIZER_BYTES:
                if buffer:
                    chunks.append("".join(buffer))
                    buffer = []
                    buffer_bytes = 0
                raw = segment.encode("utf-8")
                start = 0
                while start < len(raw):
                    end = min(start + MAX_TOKENIZER_BYTES, len(raw))
                    while end > start and end < len(raw) and raw[end] & 0xC0 == 0x80:
                        end -= 1
                    chunks.append(raw[start:end].decode("utf-8"))
                    start = end
                continue
            if buffer and buffer_bytes + segment_bytes > MAX_TOKENIZER_BYTES:
                chunks.append("".join(buffer))
                buffer = []
                buffer_bytes = 0
            buffer.append(segment)
            buffer_bytes += segment_bytes
        if buffer:
            chunks.append("".join(buffer))
        return chunks

    @staticmethod
    def rankable(surface: str, normalized: str, pos: tuple[str, ...]) -> bool:
        if not surface or pos[0] not in CONTENT_POS:
            return False
        if pos[0] == "名詞" and len(pos) > 1 and pos[1] in {"数詞", "助動詞語幹"}:
            return False
        if normalized in STOP_TERMS or surface in STOP_TERMS:
            return False
        if ONLY_SYMBOLS_RE.match(surface):
            return False
        if surface.isdigit():
            return False
        if len(surface) == 1 and "ぁ" <= surface <= "ん":
            return False
        return True

    def analyze(self, source: str, fallback_title: str = "Untitled") -> AnalysisResult | None:
        blocks = self.extract_blocks(source)
        japanese_blocks = [block for block in blocks if self.is_japanese_block(block)]
        analyzed_text = "\n".join(block.text for block in japanese_blocks)
        score, japanese_chars, analyzed_letters = self.language_stats(analyzed_text)
        if japanese_chars < 12 or not japanese_blocks:
            return None

        term_counts: Counter[tuple[str, str]] = Counter()
        display_counts: dict[tuple[str, str], Counter[str]] = defaultdict(Counter)
        contexts: list[Context] = []
        context_seen: Counter[str] = Counter()

        for block in japanese_blocks:
            keys_in_block: set[str] = set()
            for chunk in self.tokenizable_chunks(block.text):
                for morpheme in self.tokenizer.tokenize(chunk, self.mode):
                    surface = morpheme.surface().strip()
                    normalized = morpheme.normalized_form().strip()
                    pos = morpheme.part_of_speech()
                    if not self.rankable(surface, normalized, pos):
                        continue
                    key = self.normalize_key(normalized or surface)
                    if not key:
                        continue
                    pos_group = pos[0]
                    display = surface if LATIN_RE.search(surface) else (normalized or surface)
                    term_counts[(key, pos_group)] += 1
                    display_counts[(key, pos_group)][display] += 1
                    keys_in_block.add(key)

            snippet = block.text if len(block.text) <= 220 else f"{block.text[:217]}…"
            for key in keys_in_block:
                if context_seen[key] >= 3:
                    continue
                contexts.append(Context(key=key, snippet=snippet, line_number=block.line_number))
                context_seen[key] += 1

        terms = [
            Term(
                key=key,
                display=display_counts[(key, pos)].most_common(1)[0][0],
                pos=pos,
                occurrences=count,
            )
            for (key, pos), count in term_counts.items()
        ]
        terms.sort(key=lambda term: (-term.occurrences, term.key, term.pos))
        return AnalysisResult(
            title=self.title_from_blocks(blocks, fallback_title),
            japanese_score=score,
            japanese_chars=japanese_chars,
            analyzed_chars=len(analyzed_text),
            terms=terms,
            contexts=contexts,
        )


def main() -> int:
    parser = argparse.ArgumentParser(description="Analyze one Japanese Markdown document")
    parser.add_argument("path", nargs="?", type=Path, help="Markdown file; stdin when omitted")
    args = parser.parse_args()
    source = args.path.read_text(encoding="utf-8") if args.path else sys.stdin.read()
    result = JapaneseMarkdownAnalyzer().analyze(source, args.path.name if args.path else "stdin")
    print(json.dumps(asdict(result) if result else None, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
