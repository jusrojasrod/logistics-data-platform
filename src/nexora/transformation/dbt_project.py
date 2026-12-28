"""Preparación del proyecto dbt y publicación de sus artefactos.

:func:`ensure_packages` instala los paquetes de dbt solo si faltan, como en un clon
nuevo. :func:`publish_artifacts` copia ``manifest.json`` y ``run_results.json`` desde
la carpeta temporal en la que Cosmos ejecuta dbt, que se borra al terminar, hasta el
``target/`` del proyecto, de donde los lee el gobierno.

Solo importa la biblioteca estándar: el DAG lo carga al analizarse.
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

LOGGER = logging.getLogger(__name__)

TARGET_DIR: str = "target"
ARTIFACTS: tuple[str, ...] = ("manifest.json", "run_results.json")
REQUIRED_PACKAGE: Path = Path("dbt_packages", "dbt_utils", "dbt_project.yml")


class DbtProjectError(RuntimeError):
    """El proyecto dbt no se pudo preparar."""


def ensure_packages(project_dir: str | Path, executable: str = "dbt") -> bool:
    """Ejecuta ``dbt deps`` si falta ``dbt_utils``; devuelve si hizo falta instalarlo.

    ``dbt deps`` respeta ``package-lock.yml``. Con el paquete instalado no lanza ningún
    proceso ni usa la red.
    """
    project = Path(project_dir)
    if (project / REQUIRED_PACKAGE).is_file():
        return False
    command = [executable, "deps", "--project-dir", str(project), "--profiles-dir", str(project)]
    result = subprocess.run(
        command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, check=False
    )
    if result.returncode != 0:
        raise DbtProjectError(f"dbt deps terminó con código {result.returncode}:\n{result.stdout}")
    if not (project / REQUIRED_PACKAGE).is_file():
        raise DbtProjectError(f"dbt deps no instaló dbt_utils:\n{result.stdout}")
    LOGGER.info("dbt deps:\n%s", result.stdout)
    return True


def _copy_atomically(source: Path, destination: Path) -> None:
    """Copia junto al destino y lo reemplaza de una vez: nadie lee un archivo a medias."""
    partial = destination.with_name(f".{destination.name}.{os.getpid()}.tmp")
    try:
        shutil.copyfile(source, partial)
        os.replace(partial, destination)
    finally:
        partial.unlink(missing_ok=True)


def publish_artifacts(run_dir: str | Path, project_dir: str | Path, **_: Any) -> list[str]:
    """Publica en ``project_dir/target`` los artefactos de ``run_dir/target``.

    Es el callback de Cosmos, que lo llama con su carpeta temporal y el contexto de
    Airflow (ignorado), también cuando dbt termina con error y antes de lanzarlo. Por
    eso un artefacto ausente solo deja un aviso y conserva el anterior: una excepción
    aquí taparía el fallo de dbt. Devuelve los nombres publicados.
    """
    destination = Path(project_dir) / TARGET_DIR
    destination.mkdir(parents=True, exist_ok=True)
    published: list[str] = []
    for name in ARTIFACTS:
        source = Path(run_dir) / TARGET_DIR / name
        if not source.is_file():
            LOGGER.warning("dbt no generó %s: se conserva el anterior, si existe", name)
            continue
        _copy_atomically(source, destination / name)
        published.append(name)
    LOGGER.info("artefactos de dbt publicados en %s: %s", destination, published)
    return published
