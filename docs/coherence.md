# Shared conventions with the RUPE project

A sister project loads the public purchases and the national supplier register (RUPE) of Uruguay. The
two databases are separate; what lets a question cross them is the RUT and the rules below.

## The key

- A RUT is **text of 12 digits**, no dots or spaces, leading zeros kept. Never a number.
- The last digit is a check digit: module 11 over the first 11 with the weights 4 3 2 9 8 7 6 5 4 3 2. A
  RUT that fails it, or that has no office (`00`) or no sequence, is a typo of its source. It is flagged
  (`actores.rut_valido = 0`), not corrected and not deleted.
- Every RUT of the register has an office from `01` to `22` and `00` in positions 9 and 10. A RUT of the texts
  with another shape and a right check digit stays valid; it is listed in `rut_revision` (`rut_estructura`).
- C.I. numbers are never exchanged. Natural persons are out of scope, sole proprietors included.
- Two amounts of the two databases are never added: one purchase can be in both.

## The export file

`ruts.csv`, UTF-8, header `rut,nombre,estado,nombre_norm`, one row per valid RUT, companies and
organizations only. The sister project writes it; `reso aliases` reads it from `$RESO_DATA_DIR/ruts.csv`
(`RESO_RUT_REGISTER` overrides the path; empty counts as not set) into the table `rut_registro`. It is data:
never commit it.

- No file: the actors, their RUTs and their totals are those of the texts alone. `rut_fuente` (`texto`),
  `rut_valido` and the RUTs with a wrong check digit in `rut_revision` are still written. Removing the file and running `reso aliases` and
  `reso facts` undoes every assignment.
- A file with a bad header, or with less than half of the rows loaded before, is rejected and the
  previous rows stay (`registro_error` in `pipeline_runs.metrics`).
- Rows whose name does not say it is an organization are skipped on load, whatever the file promises. It
  must end in a legal form (or have one of the long foreign ones, such as `INC`) or start with a word such as
  `COOPERATIVA`, `ASOCIACION` or `CLUB`. `TALLER`, `ESTUDIO` or `TRANSPORTES` are not enough (the trade name of a
  person), nor `CAMARA`, `IGLESIA` or `URUGUAY` (also surnames and given names). A surname `Sá` is not `S.A.`, and
  no `sociedad de hecho` is loaded. Of the 38,393 rows of the export of 2027-01-01, 36,675 pass; the others are
  mostly real organizations (`CENTRO ...`, `SOCIEDAD ...`), left out on purpose. Limit: if the register itself
  writes that surname without its accent, nothing tells it from the legal form.
- The query tools cannot read `rut_registro`: `sql_query` refuses it and `describe_schema` does not list it. The
  answers use `rut_nombre` and `rut_estado` of `actores`, which only has parties named in a resolution.
- `nombre_norm` of the file is not used. Each project normalizes with its own code.

## Normalization of a name

`pipeline/transforms/registro_rut.py`. Uppercase, no accents; anything but letters, digits and `&`
separates words; a lone `&` is `Y`; `COMPANIA` is `CIA`. The legal form becomes a code at the end: `SA`
(S.A., SOCIEDAD ANONIMA), `SAS`, `SRL`, `LTDA`, `SAD`, `SC`. `EN FORMACION`, `EN LIQUIDACION` and `DISUELTA
LEY 19.288` are dropped. Spaces do not count (`R Y K INGENIEROS` = `RYK INGENIEROS`), except between
two digits.

## What is matched

An actor gets a RUT from the register when all of this holds:

1. no text prints a RUT for it (the text always wins);
2. it is a company or an organization: not a public body, not a natural person or possible one;
3. one of its names equals a register name, legal form included, and only one RUT has that name (`X SRL`
   and `X LTDA` count as the same name here, so a register with both gives no match);
4. the name is not too short: 3 letters with a legal form, two words and 8 letters without one. Without one, no
   other RUT may have the same name with a legal form: the text may have left it out;
5. the RUT starts with 21 (Montevideo) or 22 (the newest numbers). Same-named companies and
   clubs of other departamentos were the main cause of wrong matches.

If another actor already has that RUT from the texts, the two become one actor when every name of
that actor is compatible with the official name: equal, its acronym, or all the distinctive words of one are in
the other and one of them has five letters or more. `COOPERATIVA` or `CONSTRUCCIONES` are not distinctive, a number
is no evidence, and a saint is one word with its name (`SAN JOSE` is not `SAN MARCOS`). Joint names (`Y`,
`CONSORCIO`, `UNION TRANSITORIA`, `A - B`, `A / B`, two legal forms) must be equal. An actor that is a
public body or a possible natural person never takes part. If the names are not compatible, the actors
stay apart.

A joint name (`A Y B SA`, `CONSORCIO A - B`) has no special treatment because names are compared whole: it
matches only if the consortium itself is registered, never one of its members.

## What is not matched, on purpose

| Case | Why |
|---|---|
| a name without its legal form (`X` for `X SA`) | 47 of 50 right (94%) |
| another legal form (`X SA` for `X SRL`) | 20 of 24 right (83%); `SRL` for `LTDA`, 14 of 18 |
| names of other departamentos | 22 of 26 right (85%) |
| the start of a name (an acronym alone, a cut name) | 9 of 10 right: too few cases to rely on. Without a known RUT it also links stray words |
| an acronym followed by part of the name | 2 cases with a known RUT: it cannot be measured |
| typos, singular for plural | there is no fuzzy matching in this project |

`SRL` for `LTDA` and the names of other departamentos go to `rut_revision`, with the other disagreements,
for a person to decide.

## How it was measured

On a copy of the live database (2027-01-01, 24,837 actors, 1,808 companies and organizations with a RUT
in the texts), by hiding the known RUT and matching by name. With the rules above: 812 matches, 804
with the RUT of the text (99.0%). In 5 of the 8 others the RUT of the text has a wrong check digit. In the
remaining 3 the RUT of the text is not registered under that name.

The limits were chosen on the same data, so the figure is somewhat optimistic. It also describes
companies whose RUT was printed; there is no such check for the others. The known risk is a company
that is not in the register and has the same name as one that is.

After a large change of either database, look again at what disagrees:

```bash
uv run reso sql "select motivo, count(*) from rut_revision group by 1"
```
