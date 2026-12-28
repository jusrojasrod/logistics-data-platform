"""Busca los secretos del ensayo en archivos, sin imprimirlos nunca.

Uso:
    python -m scripts.rehearsal.secret_scan [--env .env] <archivo o carpeta>...

Compara bytes, así que también revisa imágenes. El texto dibujado dentro de una imagen
no se puede encontrar así. Sale con 1 si hay una coincidencia y también si la búsqueda
no probaría nada: una ruta sin archivos, ningún secreto o un valor demasiado corto.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path

from scripts.rehearsal.environment import DEFAULT_ENV, secret_values

MIN_LENGTH = 16


class ScanError(RuntimeError):
    """La búsqueda no se puede hacer o su resultado no sería fiable."""


def files_under(paths: Iterable[Path]) -> list[Path]:
    """Archivos de las rutas dadas, sin repetir; cada ruta tiene que aportar alguno."""
    found: set[Path] = set()
    for path in paths:
        files = [path] if path.is_file() else [item for item in path.rglob("*") if item.is_file()]
        if not files:
            raise ScanError(f"no hay archivos en {path}")
        found.update(files)
    if not found:
        raise ScanError("no se ha indicado ninguna ruta")
    return sorted(found)


def check_values(values: Mapping[str, str]) -> None:
    """Rechaza una lista vacía o con valores que coincidirían por casualidad."""
    if not values:
        raise ScanError("no hay secretos que buscar")
    short = sorted(name for name, value in values.items() if len(value) < MIN_LENGTH)
    if short:
        raise ScanError(f"valores de menos de {MIN_LENGTH} caracteres: {', '.join(short)}")


def scan(paths: Iterable[Path], values: Mapping[str, str]) -> dict[Path, int]:
    """Número de apariciones de los secretos en cada archivo."""
    check_values(values)
    needles = [value.encode("utf-8") for value in values.values()]
    result: dict[Path, int] = {}
    for path in files_under(paths):
        content = path.read_bytes()
        result[path] = sum(content.count(needle) for needle in needles)
    return result


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Busca los secretos del ensayo en archivos")
    parser.add_argument("--env", type=Path, default=DEFAULT_ENV)
    parser.add_argument("paths", type=Path, nargs="+")
    args = parser.parse_args(argv)

    try:
        values = secret_values(args.env)
        result = scan(args.paths, values)
    except (ScanError, OSError) as error:
        print(f"secret_scan: {error}", file=sys.stderr)
        return 1
    for path, count in result.items():
        if count:
            print(f"secret_scan: {count} en {path}", file=sys.stderr)
    total = sum(result.values())
    print(f"secret_scan: {total} coincidencias en {len(result)} archivos ({len(values)} valores)")
    return 1 if total else 0


if __name__ == "__main__":
    raise SystemExit(main())
