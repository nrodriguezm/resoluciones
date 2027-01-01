"""Worker processes for the tools that run SQL or expressions written by a remote caller.

The time limit of a query is checked by SQLite between two steps of its program. One long call inside a step
(instr() or trim() over two long strings, a scan of an index) cannot be stopped that way, and while a Python function
runs inside SQL it also stops every other thread. So the HTTP server runs these calls in a few separate processes:
at most `size` at a time, each with a memory limit, killed when a call does not come back.

The embedding model is big, so only the server has it: a worker that needs the vector of a text asks for it.
"""
from __future__ import annotations

import multiprocessing
import os
import queue
import resource
import sys
import threading
import time

from pipeline.tools import core

MEMORY_BYTES = 1 << 30        # what one worker may allocate on top of what it has when it starts
GRACE_SECONDS = 5.0           # after the time limit of the query: masking and JSON, then the process is killed
START_SECONDS = 60.0
_embedding = threading.Semaphore(2)     # texts embedded at the same time, in the server
QUEUE_SECONDS = 10.0          # how long a call waits for a free worker


class _RemoteEmbedder:
    """What a worker has in place of the model."""

    def __init__(self, pipe):
        from pipeline.config import settings

        self.pipe, self.model_name = pipe, settings.EMBEDDING_MODEL

    def embed(self, texts, batch_size=64):
        self.pipe.send(("embed", list(texts)))
        vectors = self.pipe.recv()
        if vectors is None:
            raise RuntimeError("the server could not embed the text")
        return vectors


def _embed(texts):
    from pipeline.transforms import embedder

    try:
        with _embedding:
            return embedder.get_embedder().embed(texts)
    except Exception as exc:
        print(f"reso mcp: embedding failed ({type(exc).__name__})", file=sys.stderr)
        return None


def _main(pipe, config) -> None:
    from pipeline.tools import mcp_server
    from pipeline.transforms import embedder

    embedder._default = _RemoteEmbedder(pipe)

    os.environ.pop("RESO_MCP_TOKEN", None)
    with open("/proc/self/statm") as f:
        used = int(f.read().split()[0]) * resource.getpagesize()
    resource.setrlimit(resource.RLIMIT_AS, (used + MEMORY_BYTES, used + MEMORY_BYTES))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    pipe.send("ready")
    while True:
        try:
            name, arguments = pipe.recv()
        except (EOFError, KeyboardInterrupt):
            return
        try:
            answer = mcp_server.render_result(name, arguments, config)
        except MemoryError:
            answer = mcp_server.render_error(core.ToolError(
                "result_too_large", "the call needs too much memory", core.TOO_LARGE_HINT))
        pipe.send(("answer", answer))


class _Worker:
    def __init__(self, config):
        context = multiprocessing.get_context("spawn")       # the server has threads: never fork it
        self.pipe, theirs = context.Pipe()
        self.process = context.Process(target=_main, args=(theirs, config), name="reso-sql", daemon=True)
        self.process.start()
        theirs.close()
        if not self.pipe.poll(START_SECONDS) or self.pipe.recv() != "ready":
            self.kill()
            raise RuntimeError("a worker did not start")

    def call(self, name, arguments, seconds):
        """The answer, or None when the process was killed or died."""
        try:
            self.pipe.send((name, arguments))
            deadline = time.monotonic() + seconds
            while self.pipe.poll(max(0.0, deadline - time.monotonic())):
                kind, value = self.pipe.recv()
                if kind == "answer":
                    return value
                started = time.monotonic()
                self.pipe.send(_embed(value))
                deadline += time.monotonic() - started          # not the worker's time
        except (EOFError, OSError):
            pass
        self.kill()
        return None

    def kill(self):
        self.process.kill()
        self.process.join()
        self.pipe.close()


class Pool:
    def __init__(self, config, size: int):
        self.config, self.size = config, size
        self._free: queue.LifoQueue = queue.LifoQueue()
        for _ in range(size):
            self._free.put(None)                 # started when first needed

    def warm(self) -> None:
        taken = [self._free.get() for _ in range(self.size)]
        for worker in taken:
            try:
                worker = worker or _Worker(self.config)
            except Exception as exc:
                print(f"reso mcp: a worker did not start ({type(exc).__name__})", file=sys.stderr)
            self._free.put(worker)               # None: the first call that needs it tries again

    def run(self, name: str, arguments: dict) -> tuple[str, bool]:
        from pipeline.tools import mcp_server

        try:
            worker = self._free.get(timeout=QUEUE_SECONDS)
        except queue.Empty:
            return mcp_server.render_error(core.ToolError(
                "busy", "too many queries at the same time", "wait a few seconds and send the same call again"))
        try:
            if worker is None or not worker.process.is_alive():
                if worker is not None:
                    worker.kill()
                    worker = None
                worker = _Worker(self.config)
            limit = core.SQL_TIMEOUT_SECONDS if name == "sql_query" else core.PUBLIC_TIMEOUT_SECONDS
            started = time.monotonic()
            answer = worker.call(name, arguments, limit + GRACE_SECONDS)
            if answer is None:
                worker = None
                print(f"reso mcp: a worker running {name} was stopped after {time.monotonic() - started:.0f} s",
                      file=sys.stderr)
                answer = mcp_server.render_error(core.ToolError(
                    "timeout", "the query was stopped: too much time or memory",
                    "make it cheaper: filter on fecha/departamento/tema, and do not build or compare very long texts"))
            return answer
        finally:
            self._free.put(worker)

    def close(self) -> None:
        for _ in range(self.size):
            try:
                worker = self._free.get_nowait()
            except queue.Empty:
                return
            if worker is not None:
                worker.kill()
