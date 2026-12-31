from pipeline.transforms import chunker
from pipeline.transforms.chunker import chunk_resolucion, estimate_tokens


def _cost(text: str) -> int:
    return sum(estimate_tokens(w) for w in text.split())


def _long_text(paragraphs: int = 30) -> str:
    lines = ["Montevideo, 3 de marzo de 2031.-", "VISTO: la gestión promovida por la Unidad Ficticia;"]
    for i in range(1, paragraphs + 1):
        lines.append(
            f"{i}º.) que la dependencia número {i} informa que corresponde atender lo solicitado "
            f"en el marco del procedimiento inventado para este ensayo, sin otras observaciones;"
        )
    lines.append("EL INTENDENTE DE MONTEVIDEO RESUELVE:")
    lines.append("1º.- Autorizar lo solicitado en las condiciones informadas.-")
    lines.append("2º.- Comuníquese y archívese.-")
    return "\n".join(lines)


def test_empty_input_gives_no_chunks():
    assert chunk_resolucion(None, None) == []
    assert chunk_resolucion("", "  \n ") == []


def test_short_resolution_is_one_chunk_starting_with_resumen():
    chunks = chunk_resolucion("Se autoriza el evento inventado.", "VISTO: la nota;\nRESUELVE:\n1º.- Autorizar.-")
    assert len(chunks) == 1
    assert chunks[0].startswith("Se autoriza el evento inventado.")
    assert "VISTO: la nota;" in chunks[0] and chunks[0].endswith("Autorizar.-")


def test_resumen_only():
    assert chunk_resolucion("Solo resumen.", "") == ["Solo resumen."]


def test_chunk_zero_holds_resumen_plus_opening():
    chunks = chunk_resolucion("Se aprueba el convenio de prueba.", _long_text())
    assert len(chunks) > 3
    assert chunks[0].startswith("Se aprueba el convenio de prueba. Montevideo, 3 de marzo de 2031.-")
    assert "VISTO:" in chunks[0]
    assert all("Se aprueba el convenio de prueba." not in c for c in chunks[2:])


def test_chunks_fit_the_token_budget():
    for chunk in chunk_resolucion("Resumen breve.", _long_text()):
        assert _cost(chunk) <= chunker.TOKEN_BUDGET
        assert len(chunk.split()) <= 100


def test_never_splits_a_word_and_loses_no_text():
    texto = _long_text()
    source_words = set(texto.split())
    chunks = chunk_resolucion("Resumen breve.", texto)
    for chunk in chunks:
        for word in chunk.split():
            assert word in source_words or word in {"Resumen", "breve."}
    covered = {w for c in chunks for w in c.split()}
    assert source_words <= covered


def test_consecutive_chunks_overlap_by_a_few_words():
    chunks = chunk_resolucion("Resumen breve.", _long_text())
    for previous, current in zip(chunks, chunks[1:]):
        head = current.split()[:3]
        tail = previous.split()[-12:]
        assert any(tail[i:i + 3] == head for i in range(len(tail) - 2)), (previous, current)


def test_boundaries_prefer_numbered_clauses():
    texto = " ".join(
        f"{i}º.- Disponer la medida inventada número {i} con sus fundamentos y alcances habituales "
        f"según lo informado por la oficina ficticia correspondiente."
        for i in range(1, 15)
    )   # one single line: only the clause markers offer good cut points
    chunks = chunk_resolucion("", texto)
    assert len(chunks) > 2
    for chunk in chunks:
        assert chunk.rstrip().endswith("correspondiente.")


def test_oversized_sentence_is_cut_on_word_boundaries():
    texto = " ".join(f"palabra{i}" for i in range(400))   # no punctuation at all
    chunks = chunk_resolucion("", texto)
    assert len(chunks) > 3
    assert all(_cost(c) <= chunker.TOKEN_BUDGET for c in chunks)
    assert {w for c in chunks for w in c.split()} == set(texto.split())


def test_long_resumen_is_its_own_chunk():
    resumen = " ".join(f"término{i}" for i in range(90))
    chunks = chunk_resolucion(resumen, "VISTO: la nota inventada;\nRESUELVE: archivar.-")
    assert chunks[0] == resumen
    assert chunks[1].startswith("VISTO:")


def test_table_is_collapsed_with_a_marker():
    rows = [f"Funcionario Inventado {i} | 9.999.{i:03d}-0 | Unidad {i} | 30 horas" for i in range(500)]
    texto = "VISTO: la nómina;\n" + "\n".join(rows) + "\nRESUELVE:\n1º.- Aprobar la nómina.-"
    chunks = chunk_resolucion("Se aprueba la nómina de prueba.", texto)
    assert len(chunks) <= 4
    joined = " ".join(chunks)
    assert "Funcionario Inventado 0 |" in joined
    assert "Funcionario Inventado 499" not in joined
    assert "filas más)" in joined
    assert "Aprobar la nómina" in joined


def test_cap_keeps_head_and_tail():
    texto = _long_text(paragraphs=400)
    chunks = chunk_resolucion("Resumen breve.", texto)
    assert len(chunks) == chunker.MAX_CHUNKS
    assert chunks[0].startswith("Resumen breve.")
    assert "Comuníquese y archívese" in chunks[-1]      # the RESUELVE end survives
    assert "número 200 " not in " ".join(chunks)        # the middle is what gets dropped
