"""Pruebas del workflow del ensayo, leído como texto."""

from __future__ import annotations

import re

from scripts.rehearsal.environment import ROOT
from scripts.rehearsal.phase import LIMITS

WORKFLOW = (ROOT / ".github/workflows/platform-rehearsal.yml").read_text(encoding="utf-8")
STEPS = re.split(r"^      - ", WORKFLOW, flags=re.M)[1:]
PINNED = re.compile(r"uses: actions/[a-z-]+@[0-9a-f]{40} # v\d+\.\d+\.\d+")


def _block(name: str, indent: int) -> str:
    """Líneas que cuelgan de una clave, hasta la siguiente con la misma sangría."""
    match = re.search(rf"^ {{{indent}}}{name}:\n((?: {{{indent + 1}}}.*\n|\n)+)", WORKFLOW, re.M)
    assert match, name
    return match[1]


def test_every_action_is_pinned_to_a_full_commit() -> None:
    uses = re.findall(r"uses: .*", WORKFLOW)
    assert uses
    assert all(PINNED.fullmatch(line) for line in uses), uses


def test_permissions_are_minimal() -> None:
    assert re.search(r"^permissions: \{\}$", WORKFLOW, re.M)
    assert _block("permissions", 4) == "      contents: read\n"
    assert WORKFLOW.count("permissions:") == 2
    assert "persist-credentials: false" in WORKFLOW


def test_triggers_exclude_pull_requests_and_schedules() -> None:
    triggers = re.findall(r"^  (\w+):", _block("on", 0), re.M)
    assert triggers == ["workflow_dispatch", "push"]
    assert re.findall(r"branches: .*", WORKFLOW) == ['branches: ["feat/actions-rehearsal"]']
    assert not re.search(r"pull_request|schedule", WORKFLOW)


def test_secrets_only_reach_the_docker_hub_step() -> None:
    with_secrets = [step for step in STEPS if "secrets." in step]
    assert len(with_secrets) == 1
    assert "phase run images" in with_secrets[0]
    assert set(re.findall(r"secrets\.(\w+)", WORKFLOW)) == {
        "DOCKERHUB_USERNAME",
        "DOCKERHUB_TOKEN",
    }


def test_job_limit_is_longer_than_its_phases() -> None:
    limits = re.findall(r"^    timeout-minutes: (\d+)$", WORKFLOW, re.M)
    assert [int(value) > sum(LIMITS.values()) for value in limits] == [True]
    assert int(limits[0]) < 360


def test_phases_run_in_order() -> None:
    phases = re.findall(r"phase run (\w+)", WORKFLOW)
    assert phases == [name for name in LIMITS if name in phases]
    assert phases[0] == "images"
    assert phases[-1] == "checks"


def test_passwords_are_masked_before_use_and_searched_at_the_end() -> None:
    masked = next(i for i, step in enumerate(STEPS) if "environment --mask" in step)
    first = next(i for i, step in enumerate(STEPS) if "phase run" in step)
    assert masked < first
    summary, search = STEPS[-2:]
    assert "phase summary" in summary
    assert "secret_scan" in search
    assert "if: always()" in summary
    assert "if: always()" in search


def test_rehearsals_do_not_overlap_or_cancel() -> None:
    assert _block("concurrency", 4) == (
        "      group: platform-rehearsal\n      cancel-in-progress: false\n"
    )
