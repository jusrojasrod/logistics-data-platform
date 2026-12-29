"""Pruebas del workflow del ensayo, leído como texto."""

from __future__ import annotations

import re

from scripts.rehearsal.environment import ROOT
from scripts.rehearsal.phase import LIMITS

WORKFLOW = (ROOT / ".github/workflows/platform-rehearsal.yml").read_text(encoding="utf-8")
PINNED = re.compile(r"uses: actions/[a-z-]+@[0-9a-f]{40} # v\d+\.\d+\.\d+")


def _block(name: str, indent: int, text: str = WORKFLOW) -> str:
    """Líneas que cuelgan de una clave, hasta la siguiente con la misma sangría."""
    match = re.search(rf"^ {{{indent}}}{name}:\n((?: {{{indent + 1}}}.*\n|\n)+)", text, re.M)
    assert match, name
    return match[1]


def _steps(job: str) -> list[str]:
    return re.split(r"^      - ", _block("steps", 4, job), flags=re.M)[1:]


def _step(fragment: str) -> int:
    """Posición del único paso de ``rehearsal`` que contiene un texto."""
    found = [index for index, step in enumerate(STEPS) if fragment in step]
    assert len(found) == 1, (fragment, found)
    return found[0]


REHEARSAL = _block("rehearsal", 2)
PUBLISH = _block("publish", 2)
STEPS = _steps(REHEARSAL)


def test_every_action_is_pinned_to_a_full_commit() -> None:
    uses = re.findall(r"uses: .*", WORKFLOW)
    assert len(uses) == 7
    assert all(PINNED.fullmatch(line) for line in uses), uses


def test_permissions_are_minimal() -> None:
    assert re.search(r"^permissions: \{\}$", WORKFLOW, re.M)
    assert _block("permissions", 4, REHEARSAL) == "      contents: read\n"
    assert _block("permissions", 4, PUBLISH) == "      pages: write\n      id-token: write\n"
    assert WORKFLOW.count("permissions:") == 3
    assert "persist-credentials: false" in WORKFLOW


def test_it_only_starts_by_hand() -> None:
    assert re.findall(r"^  (\w+):", _block("on", 0), re.M) == ["workflow_dispatch"]
    assert not re.search(r"\bpush:|branches:|pull_request|schedule|workflow_run", WORKFLOW)


def test_secrets_only_reach_the_docker_hub_step() -> None:
    with_secrets = [step for step in STEPS if "secrets." in step]
    assert len(with_secrets) == 1
    assert "phase run images" in with_secrets[0]
    assert "secrets." not in PUBLISH
    assert set(re.findall(r"secrets\.(\w+)", WORKFLOW)) == {
        "DOCKERHUB_USERNAME",
        "DOCKERHUB_TOKEN",
    }


def test_job_limit_is_longer_than_its_phases() -> None:
    limits = re.findall(r"^    timeout-minutes: (\d+)$", REHEARSAL, re.M)
    assert [int(value) > sum(LIMITS.values()) for value in limits] == [True]
    assert int(limits[0]) < 360


def test_all_phases_run_in_order() -> None:
    assert re.findall(r"phase run (\w+)", REHEARSAL) == list(LIMITS)


def test_passwords_are_masked_before_use_and_searched_after_the_page() -> None:
    first = next(index for index, step in enumerate(STEPS) if "phase run" in step)
    assert _step("environment --mask") < first
    assert _step("phase run page") < _step("phase summary") < _step("secret_scan")
    for fragment in ("phase summary", "secret_scan"):
        assert "        if: always()\n" in STEPS[_step(fragment)]
    assert "secret_scan data/tmp/rehearsal/logs data/tmp/rehearsal\n" in REHEARSAL


def test_nothing_is_uploaded_before_the_search_and_the_simulated_failure() -> None:
    simulated = _step("simulate_failure")
    assert _step("secret_scan") < simulated
    assert "        if: inputs.simulate_failure\n" in STEPS[simulated]
    assert "exit 1" in STEPS[simulated]
    uploads = [index for index, step in enumerate(STEPS) if "uses: actions/upload-" in step]
    assert uploads == [simulated + 1, simulated + 2, simulated + 3, simulated + 4]
    assert len(STEPS) == simulated + 5
    assert "        default: false\n" in _block("simulate_failure", 6)


def test_page_is_uploaded_only_when_everything_passed() -> None:
    for fragment in ("name: rehearsal-page", "actions/upload-pages-artifact@"):
        step = STEPS[_step(fragment)]
        # Sin condición propia, GitHub solo ejecuta el paso si los anteriores salieron bien.
        assert "if: " not in step
        assert "path: data/tmp/rehearsal/site\n" in step
        assert "retention-days: 7\n" in step


def test_preview_is_a_separate_artifact_for_review() -> None:
    step = STEPS[_step("name: page-preview")]
    assert _step("actions/upload-pages-artifact@") < _step("name: page-preview")
    assert _step("name: page-preview") < _step("name: capture-diagnostics")
    assert "if: " not in step
    assert "path: data/tmp/rehearsal/preview\n" in step
    assert "if-no-files-found: error\n" in step
    assert "retention-days: 7\n" in step
    # Lo que se publica es solo `site/`.
    assert "preview" not in PUBLISH
    assert "preview" not in STEPS[_step("actions/upload-pages-artifact@")]


def test_diagnostics_need_a_failure_and_a_clean_search() -> None:
    step = STEPS[_step("name: capture-diagnostics")]
    assert "        if: failure() && steps.search.outcome == 'success'\n" in step
    assert "        id: search\n" in STEPS[_step("secret_scan")]
    assert "retention-days: 7\n" in step


def test_artifacts_never_include_the_phase_logs() -> None:
    paths = [
        path
        for step in STEPS
        if "uses: actions/upload-" in step
        for path in re.findall(r"^ +path: (.*)$", step, re.M)
    ]
    names = ("site", "site", "preview", "diagnostics")
    assert paths == [f"data/tmp/rehearsal/{name}" for name in names]


def test_publish_needs_a_manual_run_from_main() -> None:
    assert "    needs: rehearsal\n" in PUBLISH
    assert re.findall(r"^    if: (.*)$", PUBLISH, re.M) == [
        "github.event_name == 'workflow_dispatch' && github.ref == 'refs/heads/main'"
    ]
    assert not re.search(r"always\(\)|failure\(\)|cancelled\(\)", PUBLISH)
    assert "      name: github-pages\n" in _block("environment", 4, PUBLISH)


def test_publish_only_deploys() -> None:
    steps = _steps(PUBLISH)
    assert len(steps) == 1
    assert "uses: actions/deploy-pages@" in steps[0]
    assert "run:" not in steps[0]


def test_runs_do_not_overlap_or_cancel() -> None:
    assert _block("concurrency", 4, REHEARSAL) == (
        "      group: platform-rehearsal\n      cancel-in-progress: false\n"
    )
    assert _block("concurrency", 4, PUBLISH) == (
        "      group: pages\n      cancel-in-progress: false\n"
    )
