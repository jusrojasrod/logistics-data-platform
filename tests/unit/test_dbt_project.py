"""Pruebas de la preparación del proyecto dbt y de la publicación de artefactos.

``dbt`` se sustituye por un ejecutable real de prueba que anota sus argumentos, de modo
que se comprueban el proceso lanzado, su código de salida y su efecto en disco.
"""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from nexora.transformation import dbt_project
from nexora.transformation.dbt_project import DbtProjectError, ensure_packages, publish_artifacts

INSTALL = 'mkdir -p "$3/dbt_packages/dbt_utils" && : > "$3/dbt_packages/dbt_utils/dbt_project.yml"'


def _fake_dbt(tmp_path: Path, body: str) -> tuple[str, Path]:
    calls = tmp_path / "calls"
    script = tmp_path / "dbt"
    script.write_text(f'#!/bin/sh\necho "$@" >> "{calls}"\n{body}\n', encoding="utf-8")
    script.chmod(0o755)
    return str(script), calls


@pytest.fixture
def project(tmp_path: Path) -> Path:
    path = tmp_path / "project"
    path.mkdir()
    return path


def _run_dir(tmp_path: Path, **artifacts: str) -> Path:
    path = tmp_path / "run"
    (path / "target").mkdir(parents=True)
    for name, content in artifacts.items():
        (path / "target" / f"{name}.json").write_text(content, encoding="utf-8")
    return path


def test_deps_runs_once_only_when_the_package_is_missing(tmp_path: Path, project: Path) -> None:
    dbt, calls = _fake_dbt(tmp_path, INSTALL)

    assert ensure_packages(project, dbt) is True
    assert ensure_packages(project, dbt) is False
    assert calls.read_text(encoding="utf-8").splitlines() == [
        f"deps --project-dir {project} --profiles-dir {project}"
    ]


def test_interrupted_install_is_repeated(tmp_path: Path, project: Path) -> None:
    (project / "dbt_packages" / "dbt_utils").mkdir(parents=True)
    dbt, calls = _fake_dbt(tmp_path, INSTALL)

    assert ensure_packages(project, dbt) is True
    assert calls.exists()


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ("echo 'sin red' >&2; exit 2", "código 2:\nsin red"),
        ("echo 'nada que instalar'", "no instaló dbt_utils:\nnada que instalar"),
    ],
)
def test_failed_deps_raises_with_the_dbt_output(
    tmp_path: Path, project: Path, body: str, message: str
) -> None:
    dbt, _ = _fake_dbt(tmp_path, body)
    with pytest.raises(DbtProjectError, match=message):
        ensure_packages(project, dbt)


def test_artifacts_replace_the_previous_ones_and_leave_no_temporaries(
    tmp_path: Path, project: Path
) -> None:
    run_dir = _run_dir(tmp_path, manifest="nuevo", run_results="resultados", catalog="ajeno")
    target = project / "target"
    target.mkdir()
    (target / "manifest.json").write_text("anterior", encoding="utf-8")

    published = publish_artifacts(str(run_dir), project_dir=str(project), context={"run_id": "r"})

    assert published == ["manifest.json", "run_results.json"]
    assert {path.name: path.read_text(encoding="utf-8") for path in target.iterdir()} == {
        "manifest.json": "nuevo",
        "run_results.json": "resultados",
    }


def test_target_is_created_on_a_new_clone(tmp_path: Path, project: Path) -> None:
    publish_artifacts(_run_dir(tmp_path, manifest="m", run_results="r"), project)
    assert (project / "target" / "manifest.json").read_text(encoding="utf-8") == "m"


def test_missing_artifact_warns_and_keeps_the_previous_one(
    tmp_path: Path, project: Path, caplog: pytest.LogCaptureFixture
) -> None:
    (project / "target").mkdir()
    previous = project / "target" / "run_results.json"
    previous.write_text("anterior", encoding="utf-8")

    with caplog.at_level(logging.WARNING):
        published = publish_artifacts(_run_dir(tmp_path, manifest="nuevo"), project)

    assert published == ["manifest.json"]
    assert previous.read_text(encoding="utf-8") == "anterior"
    assert [record.getMessage() for record in caplog.records] == [
        "dbt no generó run_results.json: se conserva el anterior, si existe"
    ]


def test_reader_never_sees_a_partial_manifest(
    tmp_path: Path, project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Una copia cortada a la mitad deja intacto el manifiesto anterior y sin restos."""
    target = project / "target"
    target.mkdir()
    manifest = target / "manifest.json"
    manifest.write_text("anterior", encoding="utf-8")
    seen: list[str] = []

    def interrupted(source: Path, destination: Path) -> None:
        Path(destination).write_text("a med", encoding="utf-8")
        seen.append(manifest.read_text(encoding="utf-8"))
        raise OSError("disco lleno")

    monkeypatch.setattr(dbt_project.shutil, "copyfile", interrupted)
    with pytest.raises(OSError, match="disco lleno"):
        publish_artifacts(_run_dir(tmp_path, manifest="nuevo"), project)

    assert seen == ["anterior"]
    assert [path.name for path in target.iterdir()] == ["manifest.json"]
    assert manifest.read_text(encoding="utf-8") == "anterior"
