"""Pruebas de ``scripts/check_access_matrix.py``.

Sin base de datos: ``meta.access_matrix`` y el ``SELECT`` efectivo de
``bi_reader`` (``has_table_privilege``) se simulan con la función ``fetch`` de
``main`` o con una conexión falsa para ``fetch_database``, y la tabla de la sección 6 de ``docs/05`` es un
fixture escrito en ``tmp_path``. ``roles.yaml``, ``rls/carrier_external.yaml`` y
la semilla se leen del repo y nunca se modifican; las variantes alteradas se
escriben en ``tmp_path``.
"""

from __future__ import annotations

import csv
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from scripts import check_access_matrix as check

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "check_access_matrix.py"
CLAUSE = "carrier_key = '{{ user_carrier_keys.get(current_username(), '') }}'"
GRANTS = [
    ("core", "fact_shipments"),
    ("marts", "mart_commercial"),
    ("marts", "mart_data_quality"),
    ("marts", "mart_governance"),
    ("marts", "mart_operations"),
]

DOCS = f"""# Política de gobierno

## 5. Retención

Texto.

## 6. Matriz de accesos

Matriz efectiva por dataset publicada desde `meta.access_matrix`.

| Rol | `mart_operations` | `mart_commercial` | `mart_governance` | `mart_data_quality` | `fact_shipments` |
|---|---|---|---|---|---|
| Admin | read | read | read | read | read |
| Operaciones | read | none | read | read | none |
| Comercial | read | read | read | read | none |
| Finanzas | read | read | read | read | none |
| Gobierno | read | read | read | read | none |
| Carrier_Externo | none | none | none | none | read (RLS `{CLAUSE}`) |

## 7. Linaje

Texto.
"""


def seed_rows() -> list[check.Row]:
    return check.load_seed(check.SEED_PATH)


def write_seed(path: Path, rows: list[check.Row]) -> Path:
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=check.COLUMNS)
        writer.writeheader()
        writer.writerows(rows)
    return path


def set_cell(rows: list[check.Row], role: str, dataset: str, column: str, value: str) -> None:
    for row in rows:
        if (row["role_name"], row["dataset_name"]) == (role, dataset):
            row[column] = value
            return
    raise AssertionError(f"no existe {role} × {dataset}")


def sources(**overrides: object) -> check.Sources:
    values: dict[str, object] = {
        "seed": seed_rows(),
        "meta": seed_rows(),
        "roles": check.load_yaml(check.ROLES_PATH),
        "rls": check.load_rls(check.RLS_PATH),
        "grants": list(GRANTS),
        "docs": DOCS,
    }
    values.update(overrides)
    return check.Sources(**values)  # type: ignore[arg-type]


def run_main(tmp_path: Path, meta: list[check.Row] | None = None, **paths: Path) -> int:
    docs = paths.pop("docs", None) or tmp_path / "05_governance_policy.md"
    if not docs.exists():
        docs.write_text(DOCS, encoding="utf-8")
    argv = ["--docs", str(docs)]
    for name, path in paths.items():
        argv += [f"--{name}", str(path)]
    rows = seed_rows() if meta is None else meta
    return check.main(argv, fetch=lambda: (rows, list(GRANTS)))


# --- Parser YAML con la biblioteca estándar --------------------------------


def test_script_does_not_use_pyyaml() -> None:
    source = SCRIPT.read_text(encoding="utf-8")
    assert "import yaml" not in source
    assert "from yaml" not in source


def test_parser_reads_roles_yaml() -> None:
    data = check.load_yaml(check.ROLES_PATH)
    assert data["version"] == 1
    assert data["copy_permissions_from"] == "Gamma"
    assert [item["name"] for item in data["roles"]] == [
        "Operaciones",
        "Comercial",
        "Finanzas",
        "Gobierno",
        "Carrier_Externo",
    ]
    assert {"username": "bi_carrier_beta", "role": "Carrier_Externo"} in data["users"]
    assert len(data["users"]) == 6
    assert data["dashboard_roles"] == {
        "operations-overview": ["Operaciones", "Comercial", "Finanzas", "Gobierno"],
        "commercial-profitability": ["Comercial", "Finanzas", "Gobierno"],
        "data-quality": ["Operaciones", "Comercial", "Finanzas", "Gobierno"],
        "my-operations": ["Carrier_Externo"],
    }


def test_parser_reads_rls_clause_literally() -> None:
    data = check.load_yaml(check.RLS_PATH)
    assert data["name"] == "Carrier externo: solo su carrier"
    assert data["dataset"] == {"schema": "core", "table_name": "fact_shipments"}
    assert data["clause"] == CLAUSE
    assert len(data["carrier_key_by_user"]) == 2
    rule = check.load_rls(check.RLS_PATH)
    assert rule == check.RlsRule("Carrier_Externo", "core", "fact_shipments", CLAUSE)


def test_parser_handles_subset_constructs() -> None:
    text = """# comentario
a: 1
b: 'it''s'  # comentario final
c: "x # no es comentario"
d:
- uno
- {k: v, n: [1, 2]}
e:
  - name: x
    extra: true
  -
    name: y
f: ~
g: []
"""
    assert check.parse_yaml(text) == {
        "a": 1,
        "b": "it's",
        "c": "x # no es comentario",
        "d": ["uno", {"k": "v", "n": [1, 2]}],
        "e": [{"name": "x", "extra": True}, {"name": "y"}],
        "f": None,
        "g": [],
    }


@pytest.mark.parametrize(
    "text",
    [
        "a: &ancla 1\n",
        "a: >\n  texto\n",
        "a: 1\na: 2\n",
        "a: [1, 2\n",
        "a:\n    b: 1\n  c: 2\n",
        'a: "sin cerrar\n',
    ],
)
def test_parser_rejects_unsupported_yaml(text: str) -> None:
    with pytest.raises(check.YamlError):
        check.parse_yaml(text)


# --- Matriz efectiva coherente ----------------------------------------------


def test_effective_matrix_matches_all_sources() -> None:
    assert check.run_checks(sources()) == []


def test_seed_has_six_roles_by_five_datasets() -> None:
    rows = seed_rows()
    assert len(rows) == 30
    assert {r["role_name"] for r in rows} == set(check.ROLES)
    assert {r["dataset_name"] for r in rows} == set(check.DATASETS)
    assert check.check_matrix(rows, "semilla") == []


def test_matrix_matches_roles_yaml_with_admin_exempt() -> None:
    rows = seed_rows()
    roles = check.load_yaml(check.ROLES_PATH)
    assert check.check_roles(rows, roles, "semilla") == []
    assert "Admin" not in [item["name"] for item in roles["roles"]]
    assert {r["dataset_name"] for r in rows if r["role_name"] == "Admin"} == set(check.DATASETS)
    assert all(r["permission"] == "read" for r in rows if r["role_name"] == "Admin")


def test_operations_has_no_commercial_access() -> None:
    rows = {(r["role_name"], r["dataset_name"]): r for r in seed_rows()}
    assert rows[("Operaciones", "mart_commercial")]["permission"] == "none"
    roles = check.load_yaml(check.ROLES_PATH)
    assert "Operaciones" not in roles["dashboard_roles"]["commercial-profitability"]


def test_matrix_matches_effective_privileges() -> None:
    assert check.check_grants(seed_rows(), GRANTS, "semilla") == []


def test_matrix_matches_rls_clause() -> None:
    rows = seed_rows()
    assert check.check_rls(rows, check.load_rls(check.RLS_PATH), "semilla") == []
    filtered = [r for r in rows if r["row_filter"]]
    assert [(r["role_name"], r["dataset_name"]) for r in filtered] == [
        ("Carrier_Externo", "fact_shipments")
    ]
    assert filtered[0]["row_filter"] == CLAUSE


# --- Divergencias -------------------------------------------------------------


def test_altered_meta_row_is_detected() -> None:
    meta = seed_rows()
    set_cell(meta, "Operaciones", "mart_commercial", "permission", "read")
    problems = check.run_checks(sources(meta=meta))
    assert any("meta.access_matrix vs access_matrix.csv" in p for p in problems)
    assert any("Operaciones × mart_commercial = read" in p for p in problems)
    assert any("05_governance_policy.md §6: Operaciones × mart_commercial" in p for p in problems)


def test_altered_seed_row_is_detected() -> None:
    seed = seed_rows()
    set_cell(seed, "Comercial", "mart_commercial", "permission", "none")
    problems = check.run_checks(sources(seed=seed))
    assert any("access_matrix.csv: Comercial × mart_commercial = none" in p for p in problems)


def test_altered_rls_clause_in_meta_is_detected() -> None:
    meta = seed_rows()
    set_cell(meta, "Carrier_Externo", "fact_shipments", "row_filter", "carrier_key = current()")
    problems = check.run_checks(sources(meta=meta))
    assert any("row_filter" in p and "carrier_external.yaml" in p for p in problems)


def test_altered_rls_file_is_detected(tmp_path: Path) -> None:
    text = check.RLS_PATH.read_text(encoding="utf-8").replace(
        "current_username()", "current_user_id()"
    )
    rls = tmp_path / "carrier_external.yaml"
    rls.write_text(text, encoding="utf-8")
    problems = check.run_checks(sources(rls=check.load_rls(rls)))
    assert any("carrier_external.yaml" in p for p in problems)


def test_row_filter_outside_rls_is_detected() -> None:
    meta = seed_rows()
    set_cell(meta, "Gobierno", "mart_governance", "row_filter", CLAUSE)
    problems = check.run_checks(sources(meta=meta))
    assert any("Gobierno × mart_governance: row_filter" in p for p in problems)


def test_roles_yaml_divergence_is_detected() -> None:
    roles = check.load_yaml(check.ROLES_PATH)
    roles["dashboard_roles"]["commercial-profitability"].append("Operaciones")
    problems = check.run_checks(sources(roles=roles))
    assert any("Operaciones × mart_commercial = none" in p for p in problems)


def test_dashboard_needs_read_on_both_datasets() -> None:
    for dataset in ("mart_data_quality", "mart_governance"):
        rows = seed_rows()
        set_cell(rows, "Finanzas", dataset, "permission", "none")
        problems = check.check_roles(rows, check.load_yaml(check.ROLES_PATH), "semilla")
        assert problems == [
            f"semilla: Finanzas × {dataset} = none, pero roles.yaml le asigna data-quality"
        ]


def test_external_carrier_cannot_read_the_quality_results() -> None:
    rows = seed_rows()
    readers = {
        r["role_name"]
        for r in rows
        if r["dataset_name"] == "mart_data_quality" and r["permission"] == "read"
    }
    assert readers == set(check.ROLES) - {"Carrier_Externo"}
    set_cell(rows, "Carrier_Externo", "mart_data_quality", "permission", "read")
    problems = check.check_roles(rows, check.load_yaml(check.ROLES_PATH), "semilla")
    assert problems == [
        "semilla: Carrier_Externo × mart_data_quality = read, "
        "pero roles.yaml no le asigna data-quality"
    ]


def test_missing_select_on_read_dataset_is_detected() -> None:
    grants = [g for g in GRANTS if g != ("marts", "mart_governance")]
    problems = check.run_checks(sources(grants=grants))
    assert problems
    assert all("marts.mart_governance" in p for p in problems)
    assert any("no tiene SELECT efectivo" in p for p in problems)


def test_extra_select_outside_matrix_is_detected() -> None:
    grants = [*GRANTS, ("core", "dim_driver")]
    problems = check.run_checks(sources(grants=grants))
    assert problems
    assert all("SELECT efectivo en core.dim_driver, fuera de la matriz" in p for p in problems)


def test_extra_select_on_dataset_without_readers_is_detected() -> None:
    rows = seed_rows()
    for row in rows:
        if row["dataset_name"] == "mart_governance":
            row["permission"] = "none"
    problems = check.check_grants(rows, GRANTS, "semilla")
    assert problems == [
        "has_table_privilege: bi_reader tiene SELECT efectivo en marts.mart_governance, "
        "sin rol con read (semilla)"
    ]


def test_dataset_in_wrong_schema_is_detected() -> None:
    meta = seed_rows()
    set_cell(meta, "Gobierno", "fact_shipments", "table_schema", "marts")
    problems = check.run_checks(sources(meta=meta))
    assert any("table_schema 'marts' distinto de 'core'" in p for p in problems)


def test_dashboard_outside_fixed_mapping_is_detected() -> None:
    roles = check.load_yaml(check.ROLES_PATH)
    roles["dashboard_roles"]["fleet-costs"] = ["Finanzas"]
    problems = check.run_checks(sources(roles=roles))
    assert any("dashboard fleet-costs sin dataset" in p for p in problems)


def test_empty_sources_are_reported() -> None:
    problems = check.run_checks(sources(meta=[], grants=[]))
    assert "meta.access_matrix: la tabla está vacía" in problems
    assert any(p.startswith("has_table_privilege: sin SELECT") for p in problems)


# --- Conexión etl_writer y lectura de pg_catalog ------------------------------


class FakeCursor:
    def __init__(self, results: list[list[tuple[Any, ...]]]) -> None:
        self.results = results
        self.queries: list[tuple[str, tuple[Any, ...] | None]] = []

    def __enter__(self) -> FakeCursor:
        return self

    def __exit__(self, *_: object) -> None:
        return None

    def execute(self, query: str, params: tuple[Any, ...] | None = None) -> None:
        self.queries.append((query, params))

    def fetchall(self) -> list[tuple[Any, ...]]:
        return self.results[len(self.queries) - 1]


class FakeConnection:
    def __init__(self, cursor: FakeCursor) -> None:
        self.fake = cursor

    def cursor(self) -> FakeCursor:
        return self.fake


def meta_records() -> list[tuple[str, ...]]:
    return [tuple(row[column] for column in check.COLUMNS) for row in seed_rows()]


def test_fetch_database_reads_effective_privileges_from_pg_class() -> None:
    relations = [
        ("core", "dim_driver", False),
        ("core", "fact_shipments", True),
        ("marts", "mart_commercial", True),
        ("marts", "mart_data_quality", True),
        ("marts", "mart_governance", True),
        ("marts", "mart_operations", True),
    ]
    cursor = FakeCursor([meta_records(), relations])
    meta, grants = check.fetch_database(FakeConnection(cursor))
    assert len(meta) == 30
    assert grants == GRANTS
    query, params = cursor.queries[1]
    assert params == ("bi_reader",)
    assert "has_table_privilege(%s, c.oid, 'SELECT')" in query
    assert "pg_catalog.pg_class" in query and "pg_catalog.pg_namespace" in query
    assert "c.relkind in ('r', 'p', 'v', 'm', 'f')" in query
    assert "n.nspname in ('core', 'marts')" in query


def test_fetch_database_fails_without_relations() -> None:
    cursor = FakeCursor([meta_records(), []])
    with pytest.raises(RuntimeError, match="pg_class"):
        check.fetch_database(FakeConnection(cursor))


def test_connect_uses_etl_writer_read_only(monkeypatch: pytest.MonkeyPatch) -> None:
    import psycopg

    calls: list[tuple[tuple[Any, ...], dict[str, Any]]] = []

    def fake_connect(*args: Any, **kwargs: Any) -> str:
        calls.append((args, kwargs))
        return "conn"

    class FakeSettings:
        def etl_conninfo(self) -> str:
            return "postgresql://etl_writer@localhost:5432/nexora"

    monkeypatch.setattr(psycopg, "connect", fake_connect)
    assert check.connect(FakeSettings()) == "conn"
    assert calls == [
        (
            ("postgresql://etl_writer@localhost:5432/nexora",),
            {"options": "-c default_transaction_read_only=on"},
        )
    ]


def test_script_avoids_superuser_and_filtered_views() -> None:
    source = SCRIPT.read_text(encoding="utf-8")
    for forbidden in (
        "POSTGRES_USER",
        "POSTGRES_PASSWORD",
        "role_table_grants",
        "information_schema.tables",
    ):
        assert forbidden not in source
    assert re.search(r"settings\.etl_conninfo\(\)", source)


def test_divergent_docs_table_is_detected() -> None:
    docs = DOCS.replace(
        "| Comercial | read | read | read | read | none |",
        "| Comercial | read | none | read | read | none |",
    )
    problems = check.run_checks(sources(docs=docs))
    assert problems == [
        "05_governance_policy.md §6: Comercial × mart_commercial: publica 'none', "
        "meta.access_matrix tiene 'read'"
    ]


def test_docs_without_meta_reference_or_table_is_detected() -> None:
    docs = DOCS.replace("`meta.access_matrix`", "la política")
    assert any("no cita meta.access_matrix" in p for p in check.run_checks(sources(docs=docs)))
    legacy = "## 6. Matriz de accesos\n\n| Rol | Operación | Comercial |\n|---|---|---|\n"
    problems = check.run_checks(sources(docs=legacy))
    assert any("no hay tabla rol × dataset" in p for p in problems)


def test_docs_without_rls_clause_is_detected() -> None:
    docs = DOCS.replace(f"read (RLS `{CLAUSE}`)", "read")
    problems = check.run_checks(sources(docs=docs))
    assert any("no publica la cláusula RLS" in p for p in problems)


def test_docs_table_outside_section_six_is_ignored() -> None:
    table = DOCS.split("## 6. Matriz de accesos")[1].split("## 7.")[0]
    docs = "## 6. Matriz de accesos\n\nVer `meta.access_matrix`.\n\n## 7. Linaje\n" + table
    problems = check.run_checks(sources(docs=docs))
    assert any("no hay tabla rol × dataset" in p for p in problems)


# --- CLI ----------------------------------------------------------------------


def test_main_exits_zero_and_prints_summary(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run_main(tmp_path) == check.EXIT_OK
    assert "matriz de accesos ok: 30 filas" in capsys.readouterr().out


def test_main_exits_one_on_altered_row(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    meta = seed_rows()
    set_cell(meta, "Operaciones", "mart_commercial", "permission", "read")
    assert run_main(tmp_path, meta=meta) == check.EXIT_FAILED
    err = capsys.readouterr().err
    assert "divergencias" in err
    assert "Operaciones × mart_commercial" in err


@pytest.mark.parametrize(
    ("grants", "expected"),
    [
        ([g for g in GRANTS if g != ("core", "fact_shipments")], "core.fact_shipments"),
        ([*GRANTS, ("marts", "mart_finance")], "marts.mart_finance"),
    ],
    ids=["select-falta", "select-sobra"],
)
def test_main_exits_one_on_missing_or_extra_select(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    grants: list[check.Key],
    expected: str,
) -> None:
    docs = tmp_path / "docs.md"
    docs.write_text(DOCS, encoding="utf-8")
    code = check.main(["--docs", str(docs)], fetch=lambda: (seed_rows(), grants))
    assert code == check.EXIT_FAILED
    assert expected in capsys.readouterr().err


def test_main_exits_one_on_altered_seed_file(tmp_path: Path) -> None:
    rows = seed_rows()
    set_cell(rows, "Finanzas", "mart_operations", "permission", "none")
    seed = write_seed(tmp_path / "access_matrix.csv", rows)
    assert run_main(tmp_path, seed=seed) == check.EXIT_FAILED


def test_main_exits_one_on_divergent_docs(tmp_path: Path) -> None:
    docs = tmp_path / "docs.md"
    docs.write_text(
        DOCS.replace(
            "| Gobierno | read | read | read | read | none |",
            "| Gobierno | read | read | none | read | none |",
        ),
        encoding="utf-8",
    )
    assert run_main(tmp_path, docs=docs) == check.EXIT_FAILED


def test_main_exits_one_on_database_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    docs = tmp_path / "docs.md"
    docs.write_text(DOCS, encoding="utf-8")

    def broken() -> tuple[list[check.Row], list[check.Key]]:
        raise RuntimeError("conexión rechazada")

    assert check.main(["--docs", str(docs)], fetch=broken) == check.EXIT_FAILED
    assert "error de PostgreSQL: conexión rechazada" in capsys.readouterr().err


def test_main_exits_two_on_missing_file(tmp_path: Path) -> None:
    assert run_main(tmp_path, roles=tmp_path / "missing.yaml") == check.EXIT_USAGE


def test_help_exits_zero() -> None:
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--help"], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0
    assert "meta.access_matrix" in result.stdout
