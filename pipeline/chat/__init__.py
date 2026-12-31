"""Chat layer: natural-language questions answered from the local DB through pipeline.tools.

engines.py  - ClaudeCliEngine (claude -p + this project's MCP server) and AnthropicEngine
prompt.py   - system prompt (docs/catalog/bot-instructions.md, with a built-in fallback)
telegram.py - long-polling Telegram bot on top of an engine
"""
import os
from pathlib import Path


def load_dotenv(path: str | Path = ".env") -> list[str]:
    """Read KEY=VALUE lines from .env into os.environ without overriding what is already
    set. Returns the names it set (never the values)."""
    path = Path(path)
    if not path.is_file():
        return []
    loaded = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.removeprefix("export ").strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        if key and key not in os.environ:
            os.environ[key] = value
            loaded.append(key)
    return loaded
