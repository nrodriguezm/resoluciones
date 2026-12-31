"""Text normalization shared by the jobs, the migrations and the search library."""
import unicodedata


def norm(text) -> str:
    """Uppercase without accents, whitespace collapsed. Same shape as entities.valor_norm."""
    if text is None:
        return ""
    decomposed = unicodedata.normalize("NFKD", str(text))
    stripped = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return " ".join(stripped.upper().split())
