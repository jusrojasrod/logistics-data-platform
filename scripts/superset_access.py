#!/usr/bin/env python3
"""Aplica y comprueba los accesos de BI en Apache Superset 6.0.0.

El script se ejecuta dentro del contenedor de Superset y no instala paquetes:
solo usa la biblioteca estandar, PyYAML y SQLAlchemy, que ya forman parte de
Superset. Con `--apply` crea o actualiza roles, usuarios, la matriz
dashboard-rol y las reglas RLS; con `--check` verifica lo mismo sin escribir.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import yaml
from flask import current_app, g
from sqlalchemy import text
from superset.app import create_app
from superset.extensions import db, security_manager

# Los modelos de Superset exigen la app inicializada: se importan en `load_models`.
SqlaTable: Any = None
Dashboard: Any = None
RowLevelSecurityFilter: Any = None
Slice: Any = None

DATASETS = (
    "mart_operations",
    "mart_commercial",
    "mart_governance",
    "mart_data_quality",
    "fact_shipments",
)
ALLOWED_TABLES = {
    ("marts", "mart_operations"),
    ("marts", "mart_commercial"),
    ("marts", "mart_governance"),
    ("marts", "mart_data_quality"),
    ("core", "fact_shipments"),
}
EXPECTED_ROLES = 5
EXPECTED_USERS = 6
EXPECTED_ASSOCIATIONS = 12


class AccessError(RuntimeError):
    """Error de configuracion o de estado que impide aplicar los accesos."""


class HttpStatusError(AccessError):
    """La API respondio con un codigo de error."""

    def __init__(self, url: str, code: int, detail: str) -> None:
        super().__init__(f"{url} devolvio HTTP {code}: {detail}")
        self.code = code


def load_models() -> None:
    """Importa los modelos de Superset una vez creada la app."""
    global SqlaTable, Dashboard, RowLevelSecurityFilter, Slice
    from superset.connectors.sqla.models import RowLevelSecurityFilter, SqlaTable
    from superset.models.dashboard import Dashboard
    from superset.models.slice import Slice


def load_yaml(path: Path) -> dict[str, Any]:
    with path.open(encoding="utf-8") as handle:
        data = yaml.safe_load(handle)
    if not isinstance(data, dict):
        raise AccessError(f"{path} no contiene un mapa YAML")
    return data


def load_rls(directory: Path) -> list[dict[str, Any]]:
    paths = sorted(directory.glob("*.yaml"))
    if not paths:
        raise AccessError(f"no hay reglas RLS en {directory}")
    return [load_yaml(path) for path in paths]


def render_clause(config: dict[str, Any]) -> str:
    """Sustituye el mapeo por un diccionario Jinja ordenado y determinista."""
    mapping = json.dumps(config["carrier_key_by_user"], sort_keys=True)
    return config["clause"].replace("user_carrier_keys", mapping)


def get_table_or_none(dataset: dict[str, Any]) -> SqlaTable | None:
    return (
        db.session.query(SqlaTable)
        .filter_by(schema=dataset["schema"], table_name=dataset["table_name"])
        .one_or_none()
    )


def apply_roles(config: dict[str, Any]) -> dict[str, Any]:
    gamma = security_manager.find_role(config["copy_permissions_from"])
    if gamma is None:
        raise AccessError(f"no existe el rol de origen {config['copy_permissions_from']}")
    permissions = list(gamma.permissions)
    roles: dict[str, Any] = {}
    for item in config["roles"]:
        name = item["name"]
        role = security_manager.find_role(name)
        if role is None:
            role = security_manager.add_role(name)
        role.permissions = permissions
        roles[name] = role
    return roles


def user_email(username: str) -> str:
    """Correo sintetico y unico: `ab_user.email` no admite duplicados."""
    return f"{username}@example.invalid"


def apply_users(config: dict[str, Any], roles: dict[str, Any]) -> None:
    password = os.environ.get("SUPERSET_BI_TEST_PASSWORD")
    if not password:
        raise AccessError("falta la variable SUPERSET_BI_TEST_PASSWORD")
    for entry in config["users"]:
        role = roles[entry["role"]]
        user = security_manager.find_user(username=entry["username"])
        if user is None:
            security_manager.add_user(
                username=entry["username"],
                first_name=entry["username"],
                last_name="BI",
                email=user_email(entry["username"]),
                role=role,
                password=password,
            )
        else:
            user.active = True
            user.roles = [role]
            user.email = user_email(entry["username"])


def apply_dashboards(config: dict[str, Any], roles: dict[str, Any]) -> None:
    for slug, role_names in config["dashboard_roles"].items():
        dashboard = db.session.query(Dashboard).filter_by(slug=slug).one_or_none()
        if dashboard is None:
            raise AccessError(f"no existe el dashboard {slug}")
        dashboard.roles = [roles[name] for name in role_names]


def apply_rls(configs: list[dict[str, Any]], roles: dict[str, Any]) -> None:
    for config in configs:
        table = get_table_or_none(config["dataset"])
        if table is None:
            dataset = config["dataset"]
            raise AccessError(f"no existe el dataset {dataset['schema']}.{dataset['table_name']}")
        matches = db.session.query(RowLevelSecurityFilter).filter_by(name=config["name"]).all()
        if len(matches) > 1:
            raise AccessError(f"hay {len(matches)} reglas RLS llamadas {config['name']}")
        rule = matches[0] if matches else RowLevelSecurityFilter(name=config["name"])
        if not matches:
            db.session.add(rule)
        rule.filter_type = config["filter_type"]
        rule.group_key = config["group_key"]
        rule.clause = render_clause(config)
        rule.roles = [roles[config["role"]]]
        rule.tables = [table]


def check_roles(config: dict[str, Any], errors: list[str]) -> None:
    names = [item["name"] for item in config["roles"]]
    if len(names) != EXPECTED_ROLES or len(set(names)) != EXPECTED_ROLES:
        errors.append(f"roles.yaml declara {len(names)} roles y deben ser 5 unicos")
    gamma = security_manager.find_role(config["copy_permissions_from"])
    if gamma is None:
        errors.append(f"no existe el rol de origen {config['copy_permissions_from']}")
        return
    expected = {permission.id for permission in gamma.permissions}
    for name in names:
        role = security_manager.find_role(name)
        if role is None:
            errors.append(f"falta el rol {name}")
            continue
        actual = {permission.id for permission in role.permissions}
        if actual != expected:
            errors.append(
                f"el rol {name} no tiene los permisos de {config['copy_permissions_from']}"
            )


def check_users(config: dict[str, Any], errors: list[str]) -> None:
    declared = {item["name"] for item in config["roles"]}
    usernames = [entry["username"] for entry in config["users"]]
    if len(usernames) != EXPECTED_USERS or len(set(usernames)) != EXPECTED_USERS:
        errors.append(f"roles.yaml declara {len(usernames)} usuarios y deben ser 6 unicos")
    for entry in config["users"]:
        if entry["role"] not in declared:
            errors.append(f"el usuario {entry['username']} apunta a un rol inexistente")
            continue
        user = security_manager.find_user(username=entry["username"])
        if user is None:
            errors.append(f"falta el usuario {entry['username']}")
            continue
        if not user.active:
            errors.append(f"el usuario {entry['username']} no esta activo")
        if user.email != user_email(entry["username"]):
            errors.append(f"el usuario {entry['username']} tiene otro correo")
        actual = {role.name for role in user.roles}
        if actual != {entry["role"]}:
            errors.append(f"el usuario {entry['username']} tiene los roles {sorted(actual)}")


def check_dashboards(config: dict[str, Any], errors: list[str]) -> None:
    matrix = config["dashboard_roles"]
    total = sum(len(role_names) for role_names in matrix.values())
    if len(matrix) != 4 or total != EXPECTED_ASSOCIATIONS:
        errors.append(f"la matriz tiene {total} asociaciones y deben ser 12")
    declared = {item["name"] for item in config["roles"]}
    for slug, role_names in matrix.items():
        unknown = set(role_names) - declared
        if unknown:
            errors.append(f"la matriz de {slug} usa roles inexistentes: {sorted(unknown)}")
        dashboard = db.session.query(Dashboard).filter_by(slug=slug).one_or_none()
        if dashboard is None:
            errors.append(f"falta el dashboard {slug}")
            continue
        if not dashboard.published:
            errors.append(f"el dashboard {slug} no esta publicado")
        actual = {role.name for role in dashboard.roles}
        if actual != set(role_names):
            errors.append(f"el dashboard {slug} tiene los roles {sorted(actual)}")


def check_rls(configs: list[dict[str, Any]], errors: list[str]) -> None:
    rules = db.session.query(RowLevelSecurityFilter).all()
    fact_rules = []
    for rule in rules:
        tables = {(table.schema, table.table_name) for table in rule.tables}
        if ("core", "fact_shipments") in tables:
            fact_rules.append(rule)
    if len(fact_rules) != 1:
        errors.append(f"hay {len(fact_rules)} reglas RLS sobre core.fact_shipments")
    for config in configs:
        table = get_table_or_none(config["dataset"])
        if table is None:
            errors.append(f"falta el dataset {config['dataset']['table_name']}")
            continue
        matches = [rule for rule in rules if rule.name == config["name"]]
        if len(matches) != 1:
            errors.append(f"hay {len(matches)} reglas RLS llamadas {config['name']}")
            continue
        rule = matches[0]
        filter_type = getattr(rule.filter_type, "value", rule.filter_type)
        if filter_type != config["filter_type"]:
            errors.append(f"la regla {rule.name} tiene filter_type {filter_type}")
        if rule.group_key != config["group_key"]:
            errors.append(f"la regla {rule.name} tiene group_key {rule.group_key}")
        if rule.clause != render_clause(config):
            errors.append(f"la clausula de {rule.name} no es determinista")
        actual_roles = {role.name for role in rule.roles}
        if actual_roles != {config["role"]}:
            errors.append(f"la regla {rule.name} tiene los roles {sorted(actual_roles)}")
        actual_tables = {(item.schema, item.table_name) for item in rule.tables}
        expected_tables = {(config["dataset"]["schema"], config["dataset"]["table_name"])}
        if actual_tables != expected_tables:
            errors.append(f"la regla {rule.name} apunta a {sorted(actual_tables)}")


def rendered_rls(table: SqlaTable, username: str) -> str | None:
    """Devuelve el filtro RLS que Superset aplica a `username` sobre `table`."""
    user = security_manager.find_user(username=username)
    if user is None:
        return None
    g.user = user
    clauses = table.get_sqla_row_level_filters()
    return " AND ".join(f"({clause})" for clause in clauses)


def check_rls_rendering(configs: list[dict[str, Any]], errors: list[str]) -> None:
    for config in configs:
        table = get_table_or_none(config["dataset"])
        if table is None:
            continue
        for username, carrier_key in config["carrier_key_by_user"].items():
            rendered = rendered_rls(table, username)
            if rendered is None:
                continue
            if "{{" in rendered or "{%" in rendered:
                errors.append(f"la RLS de {username} no esta renderizada")
            if carrier_key not in rendered:
                errors.append(f"la RLS de {username} no filtra por su carrier_key")
            for other in config["carrier_key_by_user"].values():
                if other != carrier_key and other in rendered:
                    errors.append(f"la RLS de {username} mezcla carrier_key ajenos")


def check_columns(errors: list[str]) -> None:
    outside = sorted(
        f"{table.schema}.{table.table_name}"
        for table in db.session.query(SqlaTable).all()
        if (table.schema, table.table_name) not in ALLOWED_TABLES
    )
    if outside:
        errors.append(f"hay datasets fuera de marts y core.fact_shipments: {outside}")
    tables = {
        table.table_name: table
        for table in db.session.query(SqlaTable)
        .filter(SqlaTable.schema.in_(["marts", "core"]))
        .all()
    }
    if set(tables) != set(DATASETS):
        errors.append(f"los datasets son {sorted(tables)}")
        return
    for name in DATASETS:
        table = tables[name]
        with table.database.get_sqla_engine() as engine, engine.connect() as connection:
            rows = connection.execute(
                text(
                    "select column_name from information_schema.columns "
                    "where table_schema = :schema and table_name = :table_name"
                ),
                {"schema": table.schema, "table_name": table.table_name},
            )
            actual = {row[0] for row in rows}
        expected = {column.column_name for column in table.columns}
        missing = expected - actual
        if missing:
            errors.append(f"{table.schema}.{table.table_name} no tiene {sorted(missing)}")


def scalar(engine: Any, sql: str, **params: Any) -> int:
    with engine.connect() as connection:
        value = connection.execute(text(sql), params).scalar()
    return int(value or 0)


def check_carrier_queries(configs: list[dict[str, Any]], errors: list[str]) -> None:
    """Cuenta, con la RLS de cada usuario carrier aplicada, filas propias y ajenas."""
    config = next(
        (item for item in configs if item["dataset"]["table_name"] == "fact_shipments"),
        None,
    )
    if config is None:
        errors.append("no hay regla RLS sobre fact_shipments")
        return
    table = get_table_or_none(config["dataset"])
    if table is None:
        return
    relation = f"{table.schema}.{table.table_name}"
    with table.database.get_sqla_engine() as engine:
        total = scalar(engine, f"select count(*) from {relation}")
        if total <= 0:
            errors.append(f"{relation} no tiene filas")
        for username, carrier_key in sorted(config["carrier_key_by_user"].items()):
            rendered = rendered_rls(table, username)
            if not rendered:
                errors.append(f"el usuario {username} no tiene filtro RLS aplicado")
                continue
            own = scalar(
                engine,
                f"select count(*) from {relation} where {rendered} and carrier_key = :carrier_key",
                carrier_key=carrier_key,
            )
            foreign = scalar(
                engine,
                f"select count(*) from {relation} where {rendered} "
                "and carrier_key is distinct from :carrier_key",
                carrier_key=carrier_key,
            )
            print(
                f"Carrier {username}: carrier_key={carrier_key} "
                f"propio={own} total={total} ajeno={foreign}"
            )
            if own <= 0:
                errors.append(f"la RLS de {username} no devuelve filas de {carrier_key}")
            if foreign != 0:
                errors.append(f"la RLS de {username} devuelve {foreign} filas ajenas")


def superset_base_url() -> str:
    """URL local de Superset, configurable con SUPERSET_BI_URL."""
    return os.environ.get("SUPERSET_BI_URL", "http://127.0.0.1:8088").rstrip("/")


def request_json(url: str, payload: dict[str, Any], headers: dict[str, str]) -> Any:
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", **headers},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            return json.load(response)
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:500]
        raise HttpStatusError(url, exc.code, detail) from exc
    except urllib.error.URLError as exc:
        raise AccessError(f"no se pudo conectar con {url}: {exc.reason}") from exc


def login_token(username: str, password: str) -> str:
    """Obtiene un token de la API de Superset por usuario y contrasena."""
    body = request_json(
        f"{superset_base_url()}/api/v1/security/login",
        {
            "username": username,
            "password": password,
            "provider": "db",
            "refresh": False,
        },
        {},
    )
    token = body.get("access_token") if isinstance(body, dict) else None
    if not token:
        raise AccessError(f"la API no devolvio token para {username}")
    return str(token)


def http_auth_headers(username: str) -> dict[str, str]:
    """Autentica al usuario con SUPERSET_BI_TEST_PASSWORD o con sesion local firmada."""
    secret = os.environ.get("SUPERSET_BI_TEST_PASSWORD")
    if secret:
        return {"Authorization": f"Bearer {login_token(username, secret)}"}
    user = security_manager.find_user(username=username)
    if user is None:
        raise AccessError(f"falta el usuario {username}")
    app = current_app._get_current_object()
    serializer = app.session_interface.get_signing_serializer(app)
    if serializer is None:
        raise AccessError("no se pudo firmar la sesion local")
    cookie = serializer.dumps({"_user_id": str(user.id), "_fresh": True})
    return {"Cookie": f"session={cookie}"}


def http_chart_rows(
    headers: dict[str, str],
    datasource_id: int,
    chart_id: int,
    dashboard_id: int,
    column: str,
) -> list[Any]:
    """Consulta /api/v1/chart/data pidiendo una sola columna y devuelve las filas."""
    body = request_json(
        f"{superset_base_url()}/api/v1/chart/data",
        {
            "datasource": {"id": datasource_id, "type": "table"},
            "queries": [
                {
                    "columns": [column],
                    "metrics": [],
                    "row_limit": 10000,
                    "filters": [],
                    "time_range": "No filter",
                    "granularity": None,
                    "post_processing": [],
                    "orderby": [],
                    "annotation_layers": [],
                    "extras": {"having": "", "where": ""},
                }
            ],
            "form_data": {
                "dashboardId": dashboard_id,
                "slice_id": chart_id,
                "type": "table",
                "datasource": f"{datasource_id}__table",
            },
            "result_type": "results",
            "result_format": "json",
        },
        headers,
    )
    results = body.get("result") if isinstance(body, dict) else None
    if not results:
        raise AccessError("la API de chart/data no devolvio resultados")
    return results[0].get("data", [])


def http_chart_keys(
    headers: dict[str, str],
    datasource_id: int,
    chart_id: int,
    dashboard_id: int,
) -> set[str]:
    """Claves de carrier que recibe el usuario."""
    rows = http_chart_rows(headers, datasource_id, chart_id, dashboard_id, "carrier_key")
    return {
        str(row["carrier_key"])
        for row in rows
        if isinstance(row, dict) and row.get("carrier_key") is not None
    }


def check_http_carrier_queries(configs: list[dict[str, Any]], errors: list[str]) -> None:
    """Comprueba por HTTP, en los dos ordenes, que cada carrier solo recibe su carrier_key."""
    config = next(
        (item for item in configs if item["dataset"]["table_name"] == "fact_shipments"),
        None,
    )
    if config is None:
        errors.append("no hay regla RLS sobre fact_shipments")
        return
    table = get_table_or_none(config["dataset"])
    if table is None:
        errors.append(f"falta el dataset {config['dataset']['table_name']}")
        return
    chart = db.session.query(Slice).filter_by(slice_name="Mis envíos").one_or_none()
    if chart is None:
        errors.append("falta el chart Mis envíos")
        return
    if chart.datasource_id != table.id:
        errors.append(f"el chart Mis envíos no usa el dataset {table.table_name}")
        return
    dashboard = next(
        (item for item in chart.dashboards if item.slug == "my-operations"),
        chart.dashboards[0] if chart.dashboards else None,
    )
    if dashboard is None:
        errors.append("el chart Mis envíos no esta en ningun dashboard")
        return
    users = config["carrier_key_by_user"]
    if len(users) < 2:
        errors.append("se necesitan dos usuarios carrier para la comprobacion HTTP")
        return
    usernames = sorted(users)
    for order in (usernames, list(reversed(usernames))):
        order_label = "->".join(order)
        for username in order:
            expected = users[username]
            try:
                keys = http_chart_keys(
                    http_auth_headers(username),
                    table.id,
                    chart.id,
                    dashboard.id,
                )
            except Exception as exc:  # noqa: BLE001
                errors.append(f"la consulta HTTP de {username} en orden {order_label} fallo: {exc}")
                continue
            shown = ", ".join(sorted(keys)) if keys else "(ninguna)"
            print(f"HTTP orden {order_label} usuario {username}: claves={shown}")
            foreign = sorted(key for key in keys if key != expected)
            if foreign:
                errors.append(f"{username} en orden {order_label} recibio claves ajenas: {foreign}")
            if expected not in keys:
                errors.append(
                    f"{username} en orden {order_label} no recibio su carrier_key {expected}"
                )


def check_http_quality_access(errors: list[str]) -> None:
    """La medicion de calidad la recibe Gobierno; un carrier externo, un 403."""
    table = get_table_or_none({"schema": "marts", "table_name": "mart_data_quality"})
    slugs = ("data-quality", "my-operations")
    dashboards = {
        item.slug: item for item in db.session.query(Dashboard).filter(Dashboard.slug.in_(slugs))
    }
    if table is None or set(dashboards) != set(slugs):
        errors.append("falta marts.mart_data_quality o uno de sus dashboards de prueba")
        return
    charts = [item for item in dashboards["data-quality"].slices if item.datasource_id == table.id]
    if not charts:
        errors.append("data-quality no tiene graficos sobre marts.mart_data_quality")
        return
    # El carrier lo intenta tambien declarando su propio dashboard.
    for username, slug, expected in (
        ("bi_governance", "data-quality", 200),
        ("bi_carrier_alpha", "data-quality", 403),
        ("bi_carrier_alpha", "my-operations", 403),
    ):
        try:
            http_chart_rows(
                http_auth_headers(username),
                table.id,
                charts[0].id,
                dashboards[slug].id,
                "rule_id",
            )
            code, detail = 200, ""
        except HttpStatusError as exc:
            code, detail = exc.code, f" ({exc})"
        except AccessError as exc:
            errors.append(f"la consulta de {username} a mart_data_quality fallo: {exc}")
            continue
        print(f"HTTP mart_data_quality usuario {username} dashboard {slug}: {code}")
        if code != expected:
            errors.append(
                f"{username} recibio {code} de mart_data_quality con {slug}; "
                f"se esperaba {expected}{detail}"
            )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--apply",
        action="store_true",
        help="crea o actualiza roles, usuarios, matriz y RLS",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="verifica sin escribir",
    )
    parser.add_argument(
        "--roles",
        type=Path,
        default=Path("dashboards/superset/roles.yaml"),
        help="ruta de roles.yaml",
    )
    parser.add_argument(
        "--rls",
        type=Path,
        default=Path("dashboards/superset/rls"),
        help="carpeta con las reglas RLS",
    )
    args = parser.parse_args()
    if args.apply == args.check:
        parser.error("indica exactamente uno de --apply o --check")
    return args


def main() -> int:
    args = parse_args()
    app = create_app()
    with app.app_context():
        load_models()
        try:
            config = load_yaml(args.roles)
            rls_configs = load_rls(args.rls)
            if args.apply:
                roles = apply_roles(config)
                apply_users(config, roles)
                apply_dashboards(config, roles)
                apply_rls(rls_configs, roles)
                db.session.commit()
            errors: list[str] = []
            check_roles(config, errors)
            check_users(config, errors)
            check_dashboards(config, errors)
            check_rls(rls_configs, errors)
            check_rls_rendering(rls_configs, errors)
            check_columns(errors)
            check_carrier_queries(rls_configs, errors)
            check_http_carrier_queries(rls_configs, errors)
            check_http_quality_access(errors)
        except AccessError as exc:
            db.session.rollback()
            print(f"Error: {exc}", file=sys.stderr)
            return 1
        except Exception as exc:  # noqa: BLE001
            db.session.rollback()
            print(f"Error inesperado: {exc}", file=sys.stderr)
            return 1
        if errors:
            for error in errors:
                print(f"Error: {error}", file=sys.stderr)
            return 1
        total = sum(len(role_names) for role_names in config["dashboard_roles"].values())
        print(
            f"Accesos ok: {len(config['roles'])} roles, "
            f"{len(config['users'])} usuarios, {total} asociaciones"
        )
        return 0


if __name__ == "__main__":
    sys.exit(main())
