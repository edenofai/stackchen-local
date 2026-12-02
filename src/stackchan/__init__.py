"""StackChan voice agent: a XiaoZhi server backed by OpenAI Realtime or a fully local pipeline."""

import argparse
import logging
import os
from pathlib import Path

from aiohttp import web

from .server import make_app
from .tools import INSTRUCTIONS


def backend_for(args, parser):
    if args.local:
        try:
            from . import agent
            from .local import Local
            from .speech import Speech
        except ImportError as exc:
            parser.error(f"Local mode needs its extra dependencies ({exc.name}). Run: uv sync --extra local")
        speech = Speech(args.models_dir, voice=args.voice)
        return Local(speech, args.instructions, args.model or agent.MODEL, args.lmstudio_url, args.memory)

    from .realtime import MODEL, Realtime
    key = os.environ.get("OPENAI_API_KEY")
    if not key:
        parser.error("Set OPENAI_API_KEY, or pass --local to run on this Mac. See README.md.")
    return Realtime(key, args.model or MODEL, args.instructions)


def main():
    parser = argparse.ArgumentParser(description="Run the StackChan voice agent server.")
    parser.add_argument("--local", action="store_true",
                        help="run speech on this Mac (Qwen3-ASR + Kokoro) with an LM Studio model")
    parser.add_argument("--host", default="0.0.0.0", help="listen address (default: all LAN interfaces)")
    parser.add_argument("--port", type=int, default=12800)
    parser.add_argument("--model", help="Realtime model, or with --local the LM Studio model (default: qwen3.6-35b-a3b)")
    parser.add_argument("--instructions-file", type=Path, help="UTF-8 personality and behavior prompt")
    local = parser.add_argument_group("local mode")
    local.add_argument("--lmstudio-url", default="http://127.0.0.1:1234")
    local.add_argument("--voice", help="Kokoro voice, such as af_bella or zf_xiaobei")
    local.add_argument("--models-dir", type=Path, default=Path("models"), help="speech model folder")
    local.add_argument("--memory", type=Path, default=Path("memory.sqlite"),
                       help="SQLite file where StackChan remembers conversations (default: memory.sqlite)")
    args = parser.parse_args()

    token = os.environ.get("STACKCHAN_TOKEN")
    if not token:
        parser.error("Set STACKCHAN_TOKEN. See README.md for setup.")
    if not all(c.isascii() and (c.isalnum() or c in "-_") for c in token):
        parser.error("Use a URL-safe STACKCHAN_TOKEN (letters, digits, _ or -).")
    args.instructions = (args.instructions_file.read_text(encoding="utf-8")
                         if args.instructions_file else INSTRUCTIONS)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)  # one line per LM Studio request otherwise
    backend = backend_for(args, parser)
    web.run_app(make_app(token, backend), host=args.host, port=args.port, access_log=None)
