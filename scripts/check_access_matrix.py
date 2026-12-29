#!/usr/bin/env python3
"""Contrasta la matriz de accesos con Superset, PostgreSQL y su publicación.

Uso:
    python scripts/check_access_matrix.py [--seed <csv>] [--roles <yaml>]
        [--rls <yaml>] [--docs <md>]

Fuentes:

- Política de entrada: la semilla ``dbt/seeds/access_matrix.csv`` (30 filas
  rol × dataset) y su carga en ``meta.access_matrix``; ambas deben coincidir
  fila a fila.
- Superset: ``dashboards/superset/roles.yaml`` (roles gestionados y
  ``dashboard_roles``, con los datasets de cada dashboard) y la cláusula RLS de
  ``dashboards/superset/rls/carrier_external.yaml``. Los dos archivos se
  parsean con la biblioteca estándar (sin PyYAML) y no se modifican. ``Admin``
  queda exento de ``roles.yaml``: Superset lo crea fuera de la matriz de
  dashboards, y la matriz le exige lectura en los cinco datasets.
- PostgreSQL: el privilegio ``SELECT`` efectivo de ``bi_reader`` (el usuario
  de la conexión de Superset) sobre cada relación de ``core`` y ``marts``,
  recorridas desde ``pg_class`` unido a ``pg_namespace`` (``relkind`` en
  ``r``, ``p``, ``v``, ``m``, ``f``) y evaluado con
  ``has_table_privilege('bi_reader', c.oid, 'SELECT')``, que incluye la
  herencia de roles. Diverge un dataset con ``read`` sin ``SELECT`` efectivo
  (falta) y un ``SELECT`` efectivo sobre una relación de ``core``/``marts``
  que no es un dataset con ``read`` en la matriz (sobra).
- Publicación: la tabla de la sección 6 de ``docs/05_governance_policy.md``
  debe reproducir ``meta.access_matrix`` (permiso por rol y dataset, y la
  cláusula RLS donde la haya) y citar ``meta.access_matrix``. El documento no
  se usa como fuente: solo se compara con lo cargado en ``meta``.

Conexión: como ``etl_writer``, con ``NEXORA_PG_DSN`` y ``ETL_WRITER_PASSWORD``
del entorno o de ``.env`` en la raíz del repo
(``nexora.common.config.Settings.etl_conninfo()``, las mismas credenciales que
``scripts/seed_db.sh`` y ``scripts/restore_from_archive.py``), en una sesión
de solo lectura (``default_transaction_read_only=on``). ``pg_class`` y
``pg_namespace`` no filtran por los privilegios del rol conectado, así que
``etl_writer`` ve todas las relaciones de ``core`` y ``marts`` sin
superusuario.

Mapeo dashboard → dataset fijo: ``operations-overview`` → ``mart_operations``,
``commercial-profitability`` → ``mart_commercial``, ``data-quality`` →
``mart_governance`` y ``my-operations`` → ``fact_shipments``. Un dashboard de
``roles.yaml`` fuera del mapeo es una divergencia.

Salida: 0 si todo coincide (imprime ``matriz de accesos ok: <n> filas``); 1 si
hay alguna divergencia, que se imprime una por línea; 2 ante un error de uso.
"""

from __future__ import annotations

import argparse
import csv
import re
import sys
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
SEED_PATH = REPO_ROOT / "dbt" / "seeds" / "access_matrix.csv"
ROLES_PATH = REPO_ROOT / "dashboards" / "superset" / "roles.yaml"
RLS_PATH = REPO_ROOT / "dashboards" / "superset" / "rls" / "carrier_external.yaml"
DOCS_PATH = REPO_ROOT / "docs" / "05_governance_policy.md"
ENV_PATH = REPO_ROOT / ".env"

if str(REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "src"))

META_TABLE = "meta.access_matrix"
GRANTEE = "bi_reader"
ADMIN_ROLE = "Admin"
DOCS_SECTION = "6"

COLUMNS = (
    "role_name",
    "dataset_name",
    "table_schema",
    "table_name",
    "permission",
    "row_filter",
    "masking",
    "pii_access",
    "source_policy",
)
ROLES = ("Admin", "Operaciones", "Comercial", "Finanzas", "Gobierno", "Carrier_Externo")
DATASETS = (
    "mart_operations",
    "mart_commercial",
    "mart_governance",
    "mart_data_quality",
    "fact_shipments",
)
# Esquema de cada dataset: las únicas relaciones de core/marts que puede leer bi_reader.
DATASET_SCHEMA = {
    "mart_operations": "marts",
    "mart_commercial": "marts",
    "mart_governance": "marts",
    "mart_data_quality": "marts",
    "fact_shipments": "core",
}
PERMISSIONS = ("read", "none")
PII_ACCESS = ("total", "masked", "audited", "none")

# Datasets de la matriz que usa cada dashboard de `roles.yaml` (`docs/05` §6).
DASHBOARD_DATASET = {
    "operations-overview": ("mart_operations",),
    "commercial-profitability": ("mart_commercial",),
    "data-quality": ("mart_governance", "mart_data_quality"),
    "my-operations": ("fact_shipments",),
}

META_QUERY = (
    "select role_name, dataset_name, table_schema, table_name, permission, "
    "row_filter, masking, pii_access, source_policy from meta.access_matrix "
    "order by role_name, dataset_name"
)
# Todas las relaciones de core/marts con su SELECT efectivo para bi_reader.
PRIVILEGES_QUERY = (
    "select n.nspname, c.relname, has_table_privilege(%s, c.oid, 'SELECT') "
    "from pg_catalog.pg_class c "
    "join pg_catalog.pg_namespace n on n.oid = c.relnamespace "
    "where n.nspname in ('core', 'marts') and c.relkind in ('r', 'p', 'v', 'm', 'f') "
    "order by 1, 2"
)
READ_ONLY_OPTION = "-c default_transaction_read_only=on"

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_USAGE = 2

Row = dict[str, str]
Key = tuple[str, str]


class YamlError(ValueError):
    """The YAML file uses a construct outside the supported subset."""


# --------------------------------------------------------------------------
# Parser YAML mínimo (biblioteca estándar)
# --------------------------------------------------------------------------
#
# Cubre el subconjunto que usan `roles.yaml` y `rls/*.yaml`: mapas y listas en
# bloque por indentación, listas y mapas en línea (`[a, b]`, `{k: v}`),
# escalares planos, entre comillas simples o dobles, enteros, booleanos y nulos,
# y comentarios `#`. Rechaza anclas, alias, etiquetas y escalares multilínea.

_INT = re.compile(r"^[-+]?\d+$")


@dataclass(frozen=True)
class _Line:
    number: int
    indent: int
    text: str


def _strip_comment(text: str) -> str:
    quote: str | None = None
    for index, char in enumerate(text):
        if quote:
            if char == quote:
                quote = None
        elif char in "'\"":
            quote = char
        elif char == "#" and (index == 0 or text[index - 1] in " \t"):
            return text[:index].rstrip()
    return text.rstrip()


def _lines(source: str) -> list[_Line]:
    lines: list[_Line] = []
    for number, raw in enumerate(source.splitlines(), start=1):
        if "\t" in raw[: len(raw) - len(raw.lstrip())]:
            raise YamlError(f"línea {number}: tabulador en la indentación")
        text = _strip_comment(raw)
        if not text.strip() or text.strip() in ("---", "..."):
            continue
        lines.append(_Line(number, len(text) - len(text.lstrip(" ")), text.strip()))
    return lines


def _plain(token: str, number: int) -> Any:
    if token[:1] in ("&", "*", "!", "|", ">", "%", "@", "`"):
        raise YamlError(f"línea {number}: construcción YAML no soportada: {token!r}")
    if token in ("null", "Null", "NULL", "~", ""):
        return None
    if token in ("true", "True", "TRUE"):
        return True
    if token in ("false", "False", "FALSE"):
        return False
    if _INT.match(token):
        return int(token)
    return token


class _Flow:
    """Recursive-descent parser for one flow value or quoted scalar."""

    def __init__(self, text: str, number: int) -> None:
        self.text = text
        self.pos = 0
        self.number = number

    def error(self, message: str) -> YamlError:
        return YamlError(f"línea {self.number}: {message}")

    def skip(self) -> None:
        while self.pos < len(self.text) and self.text[self.pos] == " ":
            self.pos += 1

    def peek(self) -> str:
        self.skip()
        return self.text[self.pos] if self.pos < len(self.text) else ""

    def expect(self, char: str) -> None:
        if self.peek() != char:
            raise self.error(f"se esperaba {char!r} en {self.text!r}")
        self.pos += 1

    def value(self, in_flow: bool, is_key: bool = False) -> Any:
        char = self.peek()
        if char == "[":
            return self.sequence()
        if char == "{":
            return self.mapping()
        if char == '"':
            return self.double_quoted()
        if char == "'":
            return self.single_quoted()
        return self.plain(in_flow, is_key)

    def sequence(self) -> list[Any]:
        self.expect("[")
        items: list[Any] = []
        if self.peek() == "]":
            self.pos += 1
            return items
        while True:
            items.append(self.value(in_flow=True))
            char = self.peek()
            self.pos += 1
            if char == "]":
                return items
            if char != ",":
                raise self.error(f"lista en línea mal formada: {self.text!r}")

    def mapping(self) -> dict[str, Any]:
        self.expect("{")
        result: dict[str, Any] = {}
        if self.peek() == "}":
            self.pos += 1
            return result
        while True:
            key = self.value(in_flow=True, is_key=True)
            self.expect(":")
            result[str(key)] = self.value(in_flow=True)
            char = self.peek()
            self.pos += 1
            if char == "}":
                return result
            if char != ",":
                raise self.error(f"mapa en línea mal formado: {self.text!r}")

    def double_quoted(self) -> str:
        self.expect('"')
        escapes = {'"': '"', "\\": "\\", "/": "/", "n": "\n", "t": "\t"}
        out: list[str] = []
        while self.pos < len(self.text):
            char = self.text[self.pos]
            self.pos += 1
            if char == '"':
                return "".join(out)
            if char == "\\":
                if self.pos >= len(self.text) or self.text[self.pos] not in escapes:
                    raise self.error("secuencia de escape no soportada")
                out.append(escapes[self.text[self.pos]])
                self.pos += 1
            else:
                out.append(char)
        raise self.error("cadena entre comillas dobles sin cerrar")

    def single_quoted(self) -> str:
        self.expect("'")
        out: list[str] = []
        while self.pos < len(self.text):
            char = self.text[self.pos]
            self.pos += 1
            if char == "'":
                if self.text[self.pos : self.pos + 1] == "'":
                    out.append("'")
                    self.pos += 1
                    continue
                return "".join(out)
            out.append(char)
        raise self.error("cadena entre comillas simples sin cerrar")

    def plain(self, in_flow: bool, is_key: bool) -> Any:
        self.skip()
        start = self.pos
        while self.pos < len(self.text):
            char = self.text[self.pos]
            if in_flow and char in ",]}":
                break
            if is_key and char == ":":
                break
            self.pos += 1
        return _plain(self.text[start : self.pos].strip(), self.number)

    def finish(self) -> None:
        if self.peek():
            raise self.error(f"texto sobrante: {self.text[self.pos:]!r}")


def _scalar(text: str, number: int) -> Any:
    parser = _Flow(text, number)
    if text[:1] in "[{\"'":
        value = parser.value(in_flow=False)
        parser.finish()
        return value
    return _plain(text, number)


def _split_key(text: str, number: int) -> tuple[str, str] | None:
    """``key: value`` → (key, value) outside quotes and flow collections."""
    quote: str | None = None
    depth = 0
    for index, char in enumerate(text):
        if quote:
            if char == quote:
                quote = None
            continue
        if char in "'\"":
            quote = char
        elif char in "[{":
            depth += 1
        elif char in "]}":
            depth -= 1
        elif char == ":" and depth == 0 and text[index + 1 : index + 2] in ("", " "):
            key = text[:index].strip()
            if key[:1] in "'\"":
                key = str(_scalar(key, number))
            if not key:
                raise YamlError(f"línea {number}: clave vacía")
            return key, text[index + 1 :].strip()
    return None


def _block(lines: list[_Line], start: int, indent: int) -> tuple[Any, int]:
    first = lines[start]
    if first.text == "-" or first.text.startswith("- "):
        return _sequence(lines, start, indent)
    return _mapping(lines, start, indent)


def _nested(
    lines: list[_Line], index: int, parent_indent: int, allow_same: bool
) -> tuple[Any, int]:
    """Value of a key or item with nothing after the colon or dash."""
    if index >= len(lines):
        return None, index
    following = lines[index]
    is_item = following.text == "-" or following.text.startswith("- ")
    if following.indent > parent_indent or (
        allow_same and following.indent == parent_indent and is_item
    ):
        return _block(lines, index, following.indent)
    return None, index


def _mapping(lines: list[_Line], start: int, indent: int) -> tuple[dict[str, Any], int]:
    result: dict[str, Any] = {}
    index = start
    while index < len(lines) and lines[index].indent == indent:
        line = lines[index]
        if line.text == "-" or line.text.startswith("- "):
            break
        pair = _split_key(line.text, line.number)
        if pair is None:
            raise YamlError(f"línea {line.number}: se esperaba 'clave: valor': {line.text!r}")
        key, rest = pair
        if key in result:
            raise YamlError(f"línea {line.number}: clave duplicada {key!r}")
        if rest:
            result[key] = _scalar(rest, line.number)
            index += 1
        else:
            result[key], index = _nested(lines, index + 1, indent, allow_same=True)
    if index < len(lines) and lines[index].indent > indent:
        line = lines[index]
        raise YamlError(f"línea {line.number}: indentación inesperada")
    return result, index


def _sequence(lines: list[_Line], start: int, indent: int) -> tuple[list[Any], int]:
    items: list[Any] = []
    index = start
    while index < len(lines) and lines[index].indent == indent:
        line = lines[index]
        if not (line.text == "-" or line.text.startswith("- ")):
            break
        rest = line.text[1:].strip()
        if not rest:
            value, index = _nested(lines, index + 1, indent, allow_same=False)
            items.append(value)
            continue
        if rest[:1] not in "[{\"'" and _split_key(rest, line.number) is not None:
            # `- clave: valor` abre un mapa cuyo contenido sigue alineado con la clave.
            item_indent = indent + (len(line.text) - len(rest))
            virtual = [_Line(line.number, item_indent, rest)]
            tail_end = index + 1
            while tail_end < len(lines) and lines[tail_end].indent > indent:
                tail_end += 1
            value, used = _mapping(virtual + lines[index + 1 : tail_end], 0, item_indent)
            if used != tail_end - index:
                bad = lines[index + used - 1] if used else line
                raise YamlError(f"línea {bad.number}: indentación inesperada")
            items.append(value)
            index = tail_end
            continue
        items.append(_scalar(rest, line.number))
        index += 1
    return items, index


def parse_yaml(source: str) -> Any:
    """Parse the YAML subset used by the Superset access files."""
    lines = _lines(source)
    if not lines:
        return None
    if lines[0].indent != 0:
        raise YamlError(f"línea {lines[0].number}: el documento debe empezar sin indentación")
    value, index = _block(lines, 0, 0)
    if index != len(lines):
        raise YamlError(f"línea {lines[index].number}: contenido inesperado")
    return value


def load_yaml(path: Path) -> dict[str, Any]:
    data = parse_yaml(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise YamlError(f"{path} no contiene un mapa YAML")
    return data


# --------------------------------------------------------------------------
# Fuentes
# --------------------------------------------------------------------------


def _clean(value: Any) -> str:
    return "" if value is None else str(value)


def load_seed(path: Path) -> list[Row]:
    with path.open(encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        if tuple(reader.fieldnames or ()) != COLUMNS:
            raise ValueError(f"{path}: columnas {reader.fieldnames} distintas de {list(COLUMNS)}")
        return [{column: _clean(row[column]) for column in COLUMNS} for row in reader]


def rows_from_records(records: Iterable[Sequence[Any]]) -> list[Row]:
    return [
        {column: _clean(value) for column, value in zip(COLUMNS, record, strict=True)}
        for record in records
    ]


@dataclass(frozen=True)
class RlsRule:
    """Role, dataset and literal clause of one Superset RLS file."""

    role: str
    table_schema: str
    table_name: str
    clause: str


def load_rls(path: Path) -> RlsRule:
    data = load_yaml(path)
    dataset = data.get("dataset")
    if not isinstance(dataset, dict):
        raise YamlError(f"{path}: falta el mapa 'dataset'")
    values = (data.get("role"), dataset.get("schema"), dataset.get("table_name"))
    clause = data.get("clause")
    if not all(isinstance(v, str) and v for v in (*values, clause)):
        raise YamlError(f"{path}: faltan role, dataset.schema, dataset.table_name o clause")
    return RlsRule(str(values[0]), str(values[1]), str(values[2]), str(clause))


@dataclass
class DocsTable:
    """Effective matrix published in section 6 of ``docs/05``."""

    cites_meta: bool
    cells: dict[Key, str] = field(default_factory=dict)
    roles: list[str] = field(default_factory=list)


def _normalize_role(label: str) -> str:
    return re.sub(r"\s+", "_", label.strip().strip("`*").strip()).casefold()


def _cells(line: str) -> list[str]:
    return [cell.strip() for cell in line.strip().strip("|").split("|")]


def docs_section(text: str, number: str = DOCS_SECTION) -> str | None:
    match = re.search(rf"^## {re.escape(number)}\.[^\n]*\n(.*?)(?=^## |\Z)", text, re.M | re.S)
    return match.group(1) if match else None


def parse_docs(text: str) -> DocsTable | None:
    """Locate the role × dataset table of section 6; ``None`` if absent."""
    section = docs_section(text)
    if section is None:
        return None
    table = DocsTable(cites_meta=META_TABLE in section)
    lines = section.splitlines()
    for index, line in enumerate(lines[:-1]):
        if not line.lstrip().startswith("|"):
            continue
        header = [cell.strip("` ") for cell in _cells(line)]
        if not set(DATASETS) <= set(header):
            continue
        if not re.match(r"^\s*\|?\s*:?-{3,}", lines[index + 1]):
            continue
        positions = {name: header.index(name) for name in DATASETS}
        for row_line in lines[index + 2 :]:
            if not row_line.lstrip().startswith("|"):
                break
            cells = _cells(row_line)
            role = _normalize_role(cells[0])
            table.roles.append(role)
            for dataset, position in positions.items():
                table.cells[(role, dataset)] = cells[position] if position < len(cells) else ""
        return table
    return table


# --------------------------------------------------------------------------
# Comprobaciones
# --------------------------------------------------------------------------


def check_matrix(rows: Sequence[Row], source: str) -> list[str]:
    """Shape of the matrix: six roles × five datasets, allowed values."""
    problems: list[str] = []
    keys = [(row["role_name"], row["dataset_name"]) for row in rows]
    expected = {(role, dataset) for role in ROLES for dataset in DATASETS}
    for key in sorted({k for k in keys if keys.count(k) > 1}):
        problems.append(f"{source}: fila duplicada {key[0]} × {key[1]}")
    for key in sorted(expected - set(keys)):
        problems.append(f"{source}: falta la fila {key[0]} × {key[1]}")
    for key in sorted(set(keys) - expected):
        problems.append(f"{source}: fila fuera de la matriz {key[0]} × {key[1]}")
    for row in rows:
        label = f"{source}: {row['role_name']} × {row['dataset_name']}"
        if row["permission"] not in PERMISSIONS:
            problems.append(f"{label}: permission {row['permission']!r} no es read/none")
        if row["pii_access"] not in PII_ACCESS:
            problems.append(f"{label}: pii_access {row['pii_access']!r} no permitido")
        if row["table_name"] != row["dataset_name"]:
            problems.append(f"{label}: table_name {row['table_name']!r} distinto del dataset")
        expected_schema = DATASET_SCHEMA.get(row["dataset_name"])
        if expected_schema and row["table_schema"] != expected_schema:
            problems.append(
                f"{label}: table_schema {row['table_schema']!r} distinto de {expected_schema!r}"
            )
    return problems


def compare_rows(seed: Sequence[Row], meta: Sequence[Row]) -> list[str]:
    """Seed and ``meta.access_matrix`` must be identical, column by column."""
    problems: list[str] = []
    seed_by_key = {(r["role_name"], r["dataset_name"]): r for r in seed}
    meta_by_key = {(r["role_name"], r["dataset_name"]): r for r in meta}
    for key in sorted(set(seed_by_key) | set(meta_by_key)):
        left, right = seed_by_key.get(key), meta_by_key.get(key)
        if left is None or right is None:
            where = "access_matrix.csv" if left is None else META_TABLE
            problems.append(
                f"{META_TABLE} vs access_matrix.csv: falta {key[0]} × {key[1]} en {where}"
            )
            continue
        for column in COLUMNS:
            if left[column] != right[column]:
                problems.append(
                    f"{META_TABLE} vs access_matrix.csv: {key[0]} × {key[1]} {column} "
                    f"{right[column]!r} en meta, {left[column]!r} en la semilla"
                )
    return problems


def _readers(rows: Sequence[Row], dataset: str) -> set[str]:
    return {
        r["role_name"] for r in rows if r["dataset_name"] == dataset and r["permission"] == "read"
    }


def check_roles(rows: Sequence[Row], roles_config: dict[str, Any], source: str) -> list[str]:
    """Managed roles and ``dashboard_roles`` of ``roles.yaml``; Admin exempt."""
    problems: list[str] = []
    declared = [
        item.get("name") for item in roles_config.get("roles") or [] if isinstance(item, dict)
    ]
    managed = set(ROLES) - {ADMIN_ROLE}
    if set(declared) != managed or len(declared) != len(managed):
        problems.append(
            f"roles.yaml: roles {sorted(map(str, declared))} distintos de {sorted(managed)}"
        )
    dashboards = roles_config.get("dashboard_roles") or {}
    if not isinstance(dashboards, dict):
        return [*problems, "roles.yaml: 'dashboard_roles' no es un mapa"]
    for slug in sorted(set(dashboards) - set(DASHBOARD_DATASET)):
        problems.append(f"roles.yaml: dashboard {slug} sin dataset en la matriz")
    for slug, datasets in DASHBOARD_DATASET.items():
        if slug not in dashboards:
            problems.append(f"roles.yaml: falta el dashboard {slug} ({', '.join(datasets)})")
            continue
        assigned = set(dashboards[slug] or [])
        for dataset in datasets:
            readers = _readers(rows, dataset) - {ADMIN_ROLE}
            for role in sorted(readers - assigned):
                problems.append(
                    f"{source}: {role} × {dataset} = read, pero roles.yaml no le asigna {slug}"
                )
            for role in sorted(assigned - readers):
                problems.append(
                    f"{source}: {role} × {dataset} = none, pero roles.yaml le asigna {slug}"
                )
    for dataset in DATASETS:
        if ADMIN_ROLE not in _readers(rows, dataset):
            problems.append(f"{source}: {ADMIN_ROLE} × {dataset} debe ser read (acceso total)")
    return problems


def check_grants(rows: Sequence[Row], grants: Iterable[Key], source: str) -> list[str]:
    """Effective ``SELECT`` of ``bi_reader`` in core/marts = datasets read by some role.

    Missing: a dataset with ``read`` and no effective ``SELECT``. Extra: an
    effective ``SELECT`` on a core/marts relation that is not one of the five
    datasets or whose dataset is ``none`` for every role.
    """
    problems: list[str] = []
    granted = set(grants)
    allowed = {(schema, dataset) for dataset, schema in DATASET_SCHEMA.items()}
    readable = {
        (r["table_schema"], r["table_name"]) for r in rows if r["permission"] == "read"
    } & allowed
    for schema, table in sorted(readable - granted):
        problems.append(
            f"{source}: {schema}.{table} tiene lectura en la matriz, pero {GRANTEE} no tiene "
            f"SELECT efectivo (has_table_privilege = f)"
        )
    for schema, table in sorted(granted - readable):
        reason = "fuera de la matriz" if (schema, table) not in allowed else "sin rol con read"
        problems.append(
            f"has_table_privilege: {GRANTEE} tiene SELECT efectivo en {schema}.{table}, "
            f"{reason} ({source})"
        )
    return problems


def check_rls(rows: Sequence[Row], rule: RlsRule, source: str) -> list[str]:
    """``row_filter`` only in the RLS role × dataset, equal to its clause."""
    problems: list[str] = []
    target = None
    for row in rows:
        is_target = (row["role_name"], row["table_schema"], row["table_name"]) == (
            rule.role,
            rule.table_schema,
            rule.table_name,
        )
        label = f"{source}: {row['role_name']} × {row['dataset_name']}"
        if is_target:
            target = row
            if row["row_filter"] != rule.clause:
                problems.append(
                    f"{label}: row_filter {row['row_filter']!r} distinto de la cláusula de "
                    f"carrier_external.yaml {rule.clause!r}"
                )
            if row["permission"] != "read":
                problems.append(f"{label}: tiene RLS y permission {row['permission']!r}")
        elif row["row_filter"]:
            problems.append(f"{label}: row_filter {row['row_filter']!r} sin regla RLS")
    if target is None:
        problems.append(
            f"{source}: falta la fila de la RLS {rule.role} × "
            f"{rule.table_schema}.{rule.table_name}"
        )
    return problems


def check_docs(meta: Sequence[Row], text: str) -> list[str]:
    """Section 6 of ``docs/05`` reproduces ``meta.access_matrix``."""
    where = "05_governance_policy.md §6"
    table = parse_docs(text)
    if table is None:
        return [f"{where}: no existe la sección 6"]
    problems: list[str] = []
    if not table.cites_meta:
        problems.append(f"{where}: no cita {META_TABLE} como origen de la tabla")
    if not table.cells:
        problems.append(
            f"{where}: no hay tabla rol × dataset con las columnas {', '.join(DATASETS)}"
        )
        return problems
    expected_roles = {_normalize_role(role) for role in ROLES}
    for role in sorted(set(table.roles) - expected_roles):
        problems.append(f"{where}: rol {role!r} fuera de {META_TABLE}")
    for row in meta:
        key = (_normalize_role(row["role_name"]), row["dataset_name"])
        label = f"{where}: {row['role_name']} × {row['dataset_name']}"
        if key not in table.cells:
            problems.append(f"{label}: falta en la tabla publicada")
            continue
        cell = table.cells[key]
        found = re.findall(r"\b(read|none)\b", cell.replace("`", ""))
        if found[:1] != [row["permission"]]:
            problems.append(f"{label}: publica {cell!r}, {META_TABLE} tiene {row['permission']!r}")
        if row["row_filter"] and row["row_filter"] not in cell:
            problems.append(f"{label}: no publica la cláusula RLS {row['row_filter']!r}")
    return problems


@dataclass(frozen=True)
class Sources:
    """Everything the check compares; built from files and the database."""

    seed: list[Row]
    meta: list[Row]
    roles: dict[str, Any]
    rls: RlsRule
    grants: list[Key]
    docs: str


def run_checks(sources: Sources) -> list[str]:
    problems: list[str] = []
    if not sources.seed:
        problems.append("access_matrix.csv: la semilla está vacía")
    if not sources.meta:
        problems.append(f"{META_TABLE}: la tabla está vacía")
    if not sources.grants:
        problems.append(f"has_table_privilege: sin SELECT de {GRANTEE} en core ni marts")
    problems += check_matrix(sources.seed, "access_matrix.csv")
    problems += check_matrix(sources.meta, META_TABLE)
    problems += compare_rows(sources.seed, sources.meta)
    for source, rows in (("access_matrix.csv", sources.seed), (META_TABLE, sources.meta)):
        problems += check_roles(rows, sources.roles, source)
        problems += check_grants(rows, sources.grants, source)
        problems += check_rls(rows, sources.rls, source)
    problems += check_docs(sources.meta, sources.docs)
    return list(dict.fromkeys(problems))


# --------------------------------------------------------------------------
# Base de datos y CLI
# --------------------------------------------------------------------------


def load_settings() -> Any:
    """Settings with ``.env`` of the repo root, as ``scripts/seed_db.sh``."""
    from nexora.common.config import Settings

    return Settings(_env_file=ENV_PATH)


def connect(settings: Any | None = None) -> Any:
    """Read-only session as ``etl_writer`` (``etl_conninfo()``, no superuser)."""
    import psycopg

    settings = load_settings() if settings is None else settings
    return psycopg.connect(settings.etl_conninfo(), options=READ_ONLY_OPTION)


def fetch_database(conn: Any) -> tuple[list[Row], list[Key]]:
    """``meta.access_matrix`` and the core/marts relations ``bi_reader`` can read."""
    with conn.cursor() as cur:
        cur.execute(META_QUERY)
        meta = rows_from_records(cur.fetchall())
        cur.execute(PRIVILEGES_QUERY, (GRANTEE,))
        relations = cur.fetchall()
    if not relations:
        raise RuntimeError("pg_class no muestra ninguna relación de core ni marts")
    grants = [(str(schema), str(table)) for schema, table, allowed in relations if allowed]
    return meta, grants


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="scripts/check_access_matrix.py",
        description=(
            "Contrasta access_matrix.csv y meta.access_matrix con roles.yaml, el "
            "SELECT efectivo de bi_reader (has_table_privilege sobre pg_class de core y "
            "marts, conexión etl_writer de solo lectura), la RLS de carrier_external.yaml "
            "y la tabla de la sección 6 de 05_governance_policy.md. Sale 0 si coinciden "
            "y 1 si no."
        ),
    )
    parser.add_argument("--seed", type=Path, default=SEED_PATH, help="Semilla access_matrix.csv.")
    parser.add_argument("--roles", type=Path, default=ROLES_PATH, help="roles.yaml de Superset.")
    parser.add_argument("--rls", type=Path, default=RLS_PATH, help="carrier_external.yaml.")
    parser.add_argument("--docs", type=Path, default=DOCS_PATH, help="05_governance_policy.md.")
    return parser


def main(
    argv: Sequence[str] | None = None,
    fetch: Callable[[], tuple[list[Row], list[Key]]] | None = None,
) -> int:
    args = build_parser().parse_args(argv)
    try:
        seed = load_seed(args.seed)
        roles = load_yaml(args.roles)
        rls = load_rls(args.rls)
        docs = args.docs.read_text(encoding="utf-8")
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_USAGE

    if fetch is None:

        def fetch() -> tuple[list[Row], list[Key]]:
            with connect() as conn:
                return fetch_database(conn)

    try:
        meta, grants = fetch()
    except Exception as exc:  # noqa: BLE001 - error de conexión o de consulta
        print(f"error de PostgreSQL: {str(exc).strip()}", file=sys.stderr)
        return EXIT_FAILED

    problems = run_checks(Sources(seed, meta, roles, rls, grants, docs))
    if problems:
        print(f"matriz de accesos con {len(problems)} divergencias:", file=sys.stderr)
        for problem in problems:
            print(f"  - {problem}", file=sys.stderr)
        return EXIT_FAILED
    print(
        f"matriz de accesos ok: {len(meta)} filas ({len(ROLES)} roles × {len(DATASETS)} "
        f"datasets; roles.yaml, has_table_privilege, RLS y docs coinciden)"
    )
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
