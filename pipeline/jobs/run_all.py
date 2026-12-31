"""`reso run`: crawl -> parse -> entities -> aliases -> facts -> embed -> classify, in order. Each stage is idempotent."""


def register(subparsers):
    p = subparsers.add_parser("run", help="run the whole pipeline for a date range")
    p.add_argument("--from", dest="date_from", help="YYYY-MM-DD (default: 7 days ago)")
    p.add_argument("--to", dest="date_to", help="YYYY-MM-DD (default: yesterday)")
    p.add_argument("--limit", type=int, help="max documents fetched in the crawl stage")
    p.add_argument("--skip-embed", action="store_true", help="stop before the embedding stage")
    p.set_defaults(func=run)


def run(args) -> int:
    from pipeline.cli import main

    crawl = ["crawl"]
    if args.date_from:
        crawl += ["--from", args.date_from]
    if args.date_to:
        crawl += ["--to", args.date_to]
    if args.limit:
        crawl += ["--limit", str(args.limit)]
    stages = [crawl, ["parse"], ["entities"], ["aliases"], ["facts"]]
    if not args.skip_embed:
        stages += [["embed"], ["classify"]]   # classify confirms with embedding neighbours
    for argv in stages:
        print(f"== reso {' '.join(argv)}", flush=True)
        code = main(argv)
        if code:
            print(f"stage {argv[0]} failed with exit code {code}; stopping")
            return code
    return 0
