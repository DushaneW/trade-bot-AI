"""Run with:  python -m quorum  [--host 127.0.0.1] [--port 8420]"""
from __future__ import annotations

import argparse
import logging
import os
import sys
import webbrowser
from pathlib import Path

import uvicorn

from . import __version__
from .api import create_app


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="quorum", description="Self-hosted multi-bot trading council")
    p.add_argument("--host", default="127.0.0.1",
                   help="Interface to bind. Keep 127.0.0.1 unless you secure the network yourself.")
    p.add_argument("--port", type=int, default=8420)
    p.add_argument("--no-browser", action="store_true", help="Do not open the dashboard on start")
    p.add_argument("--data", metavar="FOLDER", help="Where to keep the database and keys "
                                                   "(default: ./data in a checkout, ~/.quorum when installed)")
    p.add_argument("--version", action="version", version=f"Quorum {__version__}")
    return p


LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1")


def refuse_unprotected(host: str, password: str | None) -> str | None:
    """Why Quorum must not start on this host, or None when it may."""
    if host in LOCAL_HOSTS or password:
        return None
    return (f"Refusing to listen on {host} without a password: anyone who can reach this port could "
            "trade with your money. Set QUORUM_PASSWORD, or keep the default 127.0.0.1.")


def main() -> None:
    args = parser().parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)  # it logs full URLs, and Telegram's contain the bot token
    problem = refuse_unprotected(args.host, os.environ.get("QUORUM_PASSWORD"))
    if problem:
        sys.exit(problem)
    if not args.no_browser:
        webbrowser.open(f"http://{args.host}:{args.port}")
    uvicorn.run(create_app(Path(args.data) if args.data else None), host=args.host, port=args.port,
                log_level="warning")


if __name__ == "__main__":
    main()
