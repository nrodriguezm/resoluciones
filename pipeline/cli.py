"""`reso` command line. Each job module registers its own subcommand(s)."""
import argparse
import importlib

JOB_MODULES = [
    "pipeline.jobs.crawl",      # reso crawl
    "pipeline.jobs.parse",      # reso parse
    "pipeline.jobs.entities",   # reso entities
    "pipeline.jobs.aliases",    # reso aliases
    "pipeline.jobs.facts",      # reso facts
    "pipeline.jobs.embed",      # reso embed
    "pipeline.jobs.classify",   # reso classify
    "pipeline.jobs.publish",    # reso publish
    "pipeline.jobs.search",     # reso search / entity / related / topics
    "pipeline.jobs.status",     # reso status
    "pipeline.jobs.run_all",    # reso run
    "pipeline.jobs.sql",        # reso sql / tool
    "pipeline.jobs.mcp",        # reso mcp
    "pipeline.jobs.ask",        # reso ask
    "pipeline.jobs.telegram",   # reso telegram
    "pipeline.jobs.web",        # reso web
    "pipeline.jobs.watch",      # reso watch add / list / remove
    "pipeline.jobs.digest",     # reso digest
    "pipeline.jobs.eval",       # reso eval
]


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="reso", description="Resoluciones IMM pipeline")
    sub = parser.add_subparsers(dest="command", required=True)
    for name in JOB_MODULES:
        try:
            module = importlib.import_module(name)
        except ModuleNotFoundError as exc:
            if exc.name != name:
                raise
            continue
        module.register(sub)
    args = parser.parse_args(argv)
    return args.func(args) or 0


if __name__ == "__main__":
    raise SystemExit(main())
