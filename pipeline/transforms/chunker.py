"""Split a resolution into chunks small enough for the embedding model.

The model (paraphrase-multilingual-MiniLM-L12-v2 as shipped by fastembed) truncates its
input at 128 tokens, special tokens included. This Spanish administrative text costs about
1.7 tokens per word, so one chunk holds roughly 65-75 words; anything beyond the window is
silently ignored by the model, which is why chunks are sized by an estimated token cost
and not by a round number of words.

Rules:
- chunk 0 is the resumen followed by the opening of the text (highest-signal chunk);
- boundaries fall on paragraphs and numbered clauses ("1º.-", "2º.)"), then on sentence
  ends, and only for a single oversized sentence on plain word boundaries. Never mid-word;
- each later chunk repeats the last few words of the previous one (overlap);
- a table (consecutive lines containing ' | ') is cut to about one chunk of rows, with a
  marker saying how many rows were left out;
- at most MAX_CHUNKS chunks per resolution. When there are more, the first
  MAX_CHUNKS - TAIL_CHUNKS and the last TAIL_CHUNKS are kept (the end holds the RESUELVE
  clauses) and the middle is dropped. The dropped text is still in resoluciones.texto,
  so keyword search covers it; only semantic search does not see it.
"""
import re

# Bump when chunking changes in a way that should trigger re-embedding.
CHUNKER_VERSION = "1"

TOKEN_WINDOW = 128        # model truncation, including 2 special tokens
TOKEN_BUDGET = 118        # estimated tokens per chunk; leaves room for estimate error
OVERLAP_TOKENS = 16       # about 10 words carried over from the previous chunk
MAX_CHUNKS = 40
TAIL_CHUNKS = 8
TABLE_TOKEN_BUDGET = 110

_TABLE_SEP = " | "
# Start of a numbered clause inside a paragraph: "1º.-", "2º.)", "3o.-", "4°)".
_CLAUSE_START = re.compile(r"\s+(?=\d{1,2}\s?[º°o]\s?\.?\s?[-\)])")
_SENTENCE_END = re.compile(r"(?<=[.;:])\s+")
_DIGIT = re.compile(r"\d")


def estimate_tokens(word: str) -> int:
    """Cheap estimate of the model's subword count for one whitespace-separated word.

    Calibrated on real resolutions against the model tokenizer: plain words cost about one
    token per five characters plus one; digits are split almost one by one.
    """
    digits = len(_DIGIT.findall(word))
    return 1 + (len(word) - digits) // 5 + (digits + 1) // 2


def _cost(words: list[str]) -> int:
    return sum(estimate_tokens(w) for w in words)


def _collapse_tables(lines: list[str]) -> list[str]:
    """Keep about one chunk worth of rows from each table run, drop the rest."""
    out: list[str] = []
    i = 0
    while i < len(lines):
        if _TABLE_SEP not in lines[i]:
            out.append(lines[i])
            i += 1
            continue
        j = i
        while j < len(lines) and _TABLE_SEP in lines[j]:
            j += 1
        used = 0
        kept = 0
        for row in lines[i:j]:
            cost = _cost(row.split())
            if kept and used + cost > TABLE_TOKEN_BUDGET:
                break
            out.append(row)
            used += cost
            kept += 1
        dropped = (j - i) - kept
        if dropped:
            out.append(f"(tabla: {dropped} filas más)")
        i = j
    return out


def _split_words(words: list[str], budget: int) -> list[list[str]]:
    pieces: list[list[str]] = []
    current: list[str] = []
    used = 0
    for word in words:
        cost = estimate_tokens(word)
        if current and used + cost > budget:
            pieces.append(current)
            current, used = [], 0
        current.append(word)
        used += cost
    if current:
        pieces.append(current)
    return pieces


def _units(texto: str, budget: int) -> list[list[str]]:
    """Text as a list of word lists, each within budget, cut at the best boundary available."""
    lines = [ln.strip() for ln in (texto or "").splitlines()]
    lines = _collapse_tables([ln for ln in lines if ln])
    units: list[list[str]] = []
    for line in lines:
        for clause in _CLAUSE_START.split(line):
            words = clause.split()
            if not words:
                continue
            if _cost(words) <= budget:
                units.append(words)
                continue
            for sentence in _SENTENCE_END.split(clause):
                sentence_words = sentence.split()
                if not sentence_words:
                    continue
                if _cost(sentence_words) <= budget:
                    units.append(sentence_words)
                else:
                    units.extend(_split_words(sentence_words, budget))
    return units


def _tail_overlap(words: list[str]) -> list[str]:
    """Last words of a chunk worth about OVERLAP_TOKENS, to repeat at the start of the next."""
    tail: list[str] = []
    used = 0
    for word in reversed(words):
        cost = estimate_tokens(word)
        if tail and used + cost > OVERLAP_TOKENS:
            break
        tail.append(word)
        used += cost
    return tail[::-1]


def chunk_resolucion(resumen: str | None, texto: str | None) -> list[str]:
    """Chunks to embed for one resolution, in order. Empty list when there is no text at all."""
    resumen_words = (resumen or "").split()
    body_budget = TOKEN_BUDGET - OVERLAP_TOKENS
    units = _units(texto or "", body_budget)

    chunks: list[list[str]] = []
    current: list[str] = list(resumen_words)   # chunk 0 is seeded with the resumen
    used = _cost(current)
    has_body = False                           # `current` holds text beyond its seed
    for unit in units:
        cost = _cost(unit)
        if current and used + cost > TOKEN_BUDGET and (has_body or not chunks):
            chunks.append(current)
            # A chunk 0 that is only a long resumen is not repeated into chunk 1.
            current = _tail_overlap(current) if has_body else []
            used = _cost(current)
            has_body = False
        current.extend(unit)
        used += cost
        has_body = True
    if current and (has_body or not chunks):
        chunks.append(current)

    if len(chunks) > MAX_CHUNKS:
        chunks = chunks[: MAX_CHUNKS - TAIL_CHUNKS] + chunks[-TAIL_CHUNKS:]
    return [" ".join(words) for words in chunks]
