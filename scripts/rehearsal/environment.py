"""Crea el ``.env`` del ensayo con contraseñas de un solo uso.

Parte de ``.env.example`` y sustituye toda variable cuyo nombre contenga
``PASSWORD``, ``SECRET``, ``TOKEN`` o ``KEY``, salvo ``SMTP_PASSWORD``, que queda
vacía porque el ensayo no envía correo. Nunca reemplaza un archivo que ya exista.

Uso:
    python -m scripts.rehearsal.environment [--output .env] [--mask]

``--mask`` escribe una orden ``::add-mask::`` por valor, para que GitHub Actions los
oculte en sus registros. Es la única salida que contiene valores.
"""

from __future__ import annotations

import argparse
import base64
import os
import re
import secrets
import sys
from collections.abc import Sequence
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TEMPLATE = ROOT / ".env.example"
DEFAULT_ENV = ROOT / ".env"

FERNET_NAME = "AIRFLOW_FERNET_KEY"
UNUSED_NAMES = frozenset({"SMTP_PASSWORD"})
MONGO_DSN_NAME = "NEXORA_MONGO_APP_DSN"
MONGO_PASSWORD_NAME = "MONGO_APP_PASSWORD"

_ASSIGNMENT = re.compile(r"^([A-Z][A-Z0-9_]*)=(.*)$")
_SECRET_NAME = re.compile(r"PASSWORD|SECRET|TOKEN|KEY")
_DSN_PASSWORD = re.compile(r"(://[^:/@]+:)[^@]+(@)")


def is_secret(name: str) -> bool:
    """Indica si una variable del entorno guarda un secreto del ensayo."""
    return bool(_SECRET_NAME.search(name)) and name not in UNUSED_NAMES


def new_secret(name: str) -> str:
    """Valor aleatorio de 256 bits; la clave Fernet lleva su propio formato."""
    if name == FERNET_NAME:
        return base64.urlsafe_b64encode(secrets.token_bytes(32)).decode("ascii")
    return secrets.token_hex(32)


def parse(text: str) -> dict[str, str]:
    """Variables de un archivo ``.env``, sin comentarios."""
    matches = (_ASSIGNMENT.match(line) for line in text.splitlines())
    return {match[1]: match[2] for match in matches if match}


def secret_values(path: Path) -> dict[str, str]:
    """Secretos de un ``.env``, por nombre de variable."""
    variables = parse(path.read_text(encoding="utf-8"))
    return {name: value for name, value in variables.items() if is_secret(name)}


def render(template: str, uid: int) -> str:
    """Texto del ``.env``: la plantilla con secretos nuevos y el uid indicado."""
    values = {name: new_secret(name) for name in parse(template) if is_secret(name)}
    if MONGO_PASSWORD_NAME not in values:
        raise ValueError(f"la plantilla no define {MONGO_PASSWORD_NAME}")
    lines = []
    for line in template.splitlines():
        match = _ASSIGNMENT.match(line)
        if match is None:
            lines.append(line)
            continue
        name, value = match.groups()
        if name in values:
            value = values[name]
        elif name == "AIRFLOW_UID":
            value = str(uid)
        elif name == MONGO_DSN_NAME:
            password = values[MONGO_PASSWORD_NAME]
            value, replaced = _DSN_PASSWORD.subn(rf"\g<1>{password}\g<2>", value)
            if replaced != 1:
                raise ValueError(f"{MONGO_DSN_NAME} no tiene el formato esperado")
        lines.append(f"{name}={value}")
    return "\n".join(lines) + "\n"


def write_private(path: Path, text: str) -> None:
    """Crea el archivo con modo 0600; falla si ya existe, también si es un enlace."""
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        handle.write(text)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Crea el .env del ensayo")
    parser.add_argument("--output", type=Path, default=DEFAULT_ENV)
    parser.add_argument("--mask", action="store_true", help="emite las órdenes ::add-mask::")
    args = parser.parse_args(argv)

    text = render(TEMPLATE.read_text(encoding="utf-8"), os.getuid())
    try:
        write_private(args.output, text)
    except FileExistsError:
        print(f"environment: {args.output} ya existe; no se reemplaza", file=sys.stderr)
        return 1
    values = secret_values(args.output)
    if args.mask:
        for value in values.values():
            print(f"::add-mask::{value}")
    print(f"environment: {len(values)} secretos nuevos en {args.output.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
