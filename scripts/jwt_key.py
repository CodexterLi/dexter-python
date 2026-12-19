#!/usr/bin/env python3
"""Generate an Ed25519 key for signing tokens.

    uv run python scripts/jwt_key.py                 print a new private key (PEM) to stdout
    uv run python scripts/jwt_key.py --out jwt.pem   write it to a file (mode 0600), refusing to overwrite
    uv run python scripts/jwt_key.py --one-line      also print both keys on one line, for .env

The matching public key and key ID go to stderr, and with --one-line the public
key on one line (for JWT_PUBLIC_KEYS of the services that verify tokens) and the
private key on one line (for JWT_PRIVATE_KEY of services/auth), so stdout stays
a clean PEM.
"""

import os
import sys
from pathlib import Path
from typing import Annotated

import typer

from app.core.security.token_keys import (
    generate_private_key,
    key_id,
    private_key_one_line,
    private_key_pem,
    public_key_one_line,
    public_key_pem,
)


def main(
    out: Annotated[Path | None, typer.Option(help="File to write the private key to (default: stdout)")] = None,
    one_line: Annotated[
        bool, typer.Option("--one-line", help="Also print the single-line forms of both keys to stderr")
    ] = False,
) -> None:
    key = generate_private_key()
    pem = private_key_pem(key)

    if out is None:
        sys.stdout.write(pem)
    else:
        try:
            # O_EXCL: never overwrite a key that may be in use.
            fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            typer.echo(f"{out} already exists; refusing to overwrite it", err=True)
            raise typer.Exit(code=1) from None
        with os.fdopen(fd, "w", encoding="ascii") as file:
            file.write(pem)
        typer.echo(f"private key written to {out}", err=True)

    public = key.public_key()
    typer.echo(f"key ID: {key_id(public)}", err=True)
    typer.echo(f"public key (give this to services that only verify):\n{public_key_pem(public)}", err=True, nl=False)
    if one_line:
        typer.echo(f"public key on one line (for JWT_PUBLIC_KEYS):\n{public_key_one_line(public)}", err=True)
        typer.echo(f"private key on one line (for JWT_PRIVATE_KEY):\n{private_key_one_line(key)}", err=True)


if __name__ == "__main__":
    typer.run(main)
