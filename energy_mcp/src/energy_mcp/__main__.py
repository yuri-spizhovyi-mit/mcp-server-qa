"""Run the server: `python -m energy_mcp [--transport stdio|http] [--host H] [--port P] [--seed N] ...`.

`--surface v2` (stdio only) serves the changed surface that `mcpqa diff` is demonstrated on (CONT-08).

stdio is the default (what Claude Code and the desktop app launch). Its caller is read from
the environment (AUTH-D3): `ENERGY_MCP_SCOPES` (space-separated, default read-only) and
`ENERGY_MCP_OPERATOR`. On stdio, stdout belongs to the protocol: nothing else may print there
(the SDK logs to stderr).

HTTP binds to 127.0.0.1 unless told otherwise and serves Streamable HTTP at /mcp behind the
auth edge. It needs the token issuer's public key and name (AUTH-D6); there is no
unauthenticated HTTP mode.
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
import time

import uvicorn

from energy_mcp.access import identity_from_env
from energy_mcp.edge import build_http_app
from energy_mcp.server import build_server
from energy_mcp.stdio import run_stdio
from energy_mcp.tokens import TokenSettings
from energy_mcp.variants import VARIANTS
from energy_mcp.world import build_world


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="energy-mcp", description="The energy_mcp MCP server (synthetic data).")
    parser.add_argument("--transport", choices=("stdio", "http"), default="stdio")
    parser.add_argument("--host", default="127.0.0.1", help="HTTP only (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8000, help="HTTP only (default: 8000)")
    parser.add_argument("--seed", type=int, default=42, help="seed of the synthetic world (default: 42)")
    parser.add_argument("--public-key", help="HTTP only, required: PEM file with the token issuer's public key")
    parser.add_argument("--issuer", help="HTTP only, required: the token issuer (the tokens' iss)")
    parser.add_argument("--resource", help="HTTP only: this server's URL, also the tokens' audience "
                                           "(default: http://HOST:PORT/mcp)")
    parser.add_argument("--rate-limit", type=int, default=60, help="HTTP only: requests per window per caller")
    parser.add_argument("--rate-window", type=float, default=60.0, help="HTTP only: window in seconds")
    parser.add_argument("--surface", choices=("v1", "v2", "vague", "loose", "poisoned", "titled"), default="v1",
                        help="stdio only: v2 is a changed surface for comparing with `mcpqa diff`; vague, loose "
                             "and poisoned are v1 worded or typed differently for agent runs; titled adds tool "
                             "titles, a neutral change for the release gate (default: v1)")
    parser.add_argument("--variant", choices=sorted(VARIANTS), help=argparse.SUPPRESS)  # broken copies, tests only
    # check_meter's step length; tests shorten it so cancellation checks don't wait for 0.5 s steps
    parser.add_argument("--check-step-seconds", type=float, default=0.5, help=argparse.SUPPRESS)
    return parser


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = _parser()
    args = parser.parse_args(argv)
    if args.transport == "http" and not (args.public_key and args.issuer):
        parser.error("HTTP needs --public-key and --issuer (there is no unauthenticated HTTP mode)")
    if args.variant and VARIANTS[args.variant].transport != args.transport:  # its bug is planted on one transport only
        parser.error(f"--variant {args.variant} is a {VARIANTS[args.variant].transport} broken copy")
    if args.surface != "v1" and (args.transport != "stdio" or args.variant):
        parser.error("--surface other than v1 is served on stdio only, without --variant")
    if not 0 <= args.check_step_seconds <= 10:
        parser.error("--check-step-seconds must be between 0 and 10")
    if args.rate_limit < 1 or args.rate_window <= 0:
        parser.error("--rate-limit must be at least 1 and --rate-window above 0")
    return args


def _log_to_stderr() -> None:
    """energy_mcp's own INFO lines (a cancelled check_meter) go to stderr; on stdio, stdout is the protocol's."""
    logger = logging.getLogger("energy_mcp")
    if not logger.handlers:
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(logging.Formatter("energy_mcp: %(message)s"))
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
        logger.propagate = False


def main(argv: list[str] | None = None) -> None:
    args = parse_args(argv)
    _log_to_stderr()
    world = build_world(args.seed)
    variant = VARIANTS[args.variant] if args.variant else None
    if variant is not None:
        print(f"energy_mcp: running broken copy {args.variant}: {variant.description}", file=sys.stderr)
    if args.transport == "stdio":
        try:
            identity = identity_from_env(os.environ)
        except ValueError as error:
            _parser().error(str(error))
        if variant is None:
            run_stdio(build_server(world, identity=identity, check_step_seconds=args.check_step_seconds,
                                   surface=args.surface))
        else:
            if variant.startup_stdout is not None:  # before the stdio transport claims stdout
                print(variant.startup_stdout, flush=True)
            run_stdio(build_server(world, identity=identity, check_step_seconds=args.check_step_seconds,
                                   **variant.server_options()),
                      outgoing=variant.outgoing, inbound=variant.inbound, answer_malformed=variant.answer_malformed)
        return
    with open(args.public_key, "rb") as key:
        settings = TokenSettings(issuer=args.issuer, audience=args.resource or f"http://{args.host}:{args.port}/mcp",
                                 public_key_pem=key.read())
    app, _ = build_http_app(world, settings=settings, clock=time.time, rate_limit=args.rate_limit,
                            rate_window=args.rate_window, host=args.host,
                            check_step_seconds=args.check_step_seconds)
    if variant is not None and variant.asgi is not None:
        app = variant.asgi(app)
    uvicorn.run(app, host=args.host, port=args.port)


if __name__ == "__main__":
    main()
