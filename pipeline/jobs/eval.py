"""`reso eval`: replay the question catalog (docs/catalog/cases.json) against the live database.

`--recipes-only` runs every recipe and makes no model call: it flags recipes that error or that
return nothing where the catalog says there is evidence (exit code 1), so it can run as a check.
Without it each question also goes to the chat engine and the answer is graded automatically.
Reports go to data/eval/ and every case of every run is stored in the table eval_runs.
"""
import sys


def _cmd_eval(args) -> int:
    from pipeline import chat, db, eval as ev
    from pipeline.config import settings

    try:
        cases = ev.select_cases(ev.load_cases(args.cases), args.only, args.limit)
    except ev.CaseError as exc:
        print(f"reso eval: {exc}", file=sys.stderr)
        return 2
    if not cases:
        print("reso eval: no cases selected", file=sys.stderr)
        return 2
    engine = None
    mode = "recipes" if args.recipes_only else "chat"
    if not args.recipes_only:
        from pipeline.chat.engines import EngineError, get_engine

        chat.load_dotenv()
        try:
            engine = get_engine(args.engine, args.model, timeout=args.timeout, channel="terminal")
        except EngineError as exc:
            print(f"reso eval: {exc}", file=sys.stderr)
            return 2
        print(f"asking {len(cases)} question(s) to {engine.name} ({engine.model}); about 15-60 s each",
              file=sys.stderr)

    def progress(result) -> None:
        state = "pass" if result.passed else "FAIL"
        print(f"  {result.case['id']}: {state} ({result.seconds:.1f} s)", file=sys.stderr, flush=True)

    results, corpus = ev.run(cases, engine, on_case=progress if engine is not None else None)
    run_id = ev.new_run_id()
    conn = db.connect()
    try:
        with db.pipeline_run(conn, "eval") as metrics:
            ev.store(conn, run_id, mode, results, corpus, engine)
            metrics.update({"run_id": run_id, "mode": mode, "cases": len(results),
                            "passed": sum(1 for r in results if r.passed),
                            "model_calls": sum(1 for r in results if r.answer is not None or r.engine_error)})
    finally:
        conn.close()
    out_dir = settings.DATA_DIR / "eval"
    out_dir.mkdir(parents=True, exist_ok=True)
    report = out_dir / f"eval-{run_id}-{mode}.md"
    report.write_text(ev.report_markdown(run_id, mode, results, corpus, engine), encoding="utf-8")
    print(ev.summary_table(results, mode))
    print(f"report: {report}   (run {run_id}, stored in eval_runs)")
    return 0 if all(result.passed for result in results) else 1


def register(subparsers) -> None:
    p = subparsers.add_parser("eval", help="replay the question catalog: recipes against the DB, answers graded")
    p.add_argument("--recipes-only", action="store_true", help="run only the recipes; no model call")
    p.add_argument("--engine", choices=["claude-cli", "anthropic"], default=None,
                   help="chat engine (default: $RESO_CHAT_ENGINE or claude-cli)")
    p.add_argument("--model", default=None)
    p.add_argument("--timeout", type=float, default=None, help="seconds per question")
    p.add_argument("--only", help="comma-separated case ids or entry numbers, e.g. 01,22,21b-matricula")
    p.add_argument("--limit", type=int, default=None, help="at most N cases")
    p.add_argument("--cases", default=None, help="case file (default docs/catalog/cases.json)")
    p.set_defaults(func=_cmd_eval)
