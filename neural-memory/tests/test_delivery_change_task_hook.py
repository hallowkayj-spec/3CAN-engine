"""The repository's own local delivery gate stays valid, CI-aligned and inactive."""
from __future__ import annotations

import importlib.util
import json
import shlex
import shutil
import subprocess
import sys
from pathlib import Path


PACKAGE_ROOT = Path(__file__).resolve().parents[2]
TASK_HOOK = PACKAGE_ROOT / ".codex" / "task-hooks" / "delivery-change.example.json"
CI_WORKFLOW = PACKAGE_ROOT / ".github" / "workflows" / "ci.yml"
ENGINE = (
    PACKAGE_ROOT / "examples" / "codex-cli-project-kit" / "scripts" / "3can_convergence.py"
)
BASE_PLACEHOLDER = "REPLACE-WITH-THE-COMMIT-THE-CHANGE-STARTS-FROM"


def _git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(root), "-c", "user.email=gate@example.invalid", "-c", "user.name=Delivery Gate Test", *args],
        capture_output=True, text=True, check=False,
    )


def _engine():
    spec = importlib.util.spec_from_file_location("delivery_change_convergence", ENGINE)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _task_hook() -> dict:
    return json.loads(TASK_HOOK.read_text(encoding="utf-8"))


def _ci_commands() -> list[list[str]]:
    """Every single-line command the CI workflow runs, split into arguments."""
    commands = []
    for line in CI_WORKFLOW.read_text(encoding="utf-8").splitlines():
        text = line.strip()
        if text.startswith("run:"):
            text = text[len("run:"):].strip()
        if text.startswith(("ruff ", "python ")):
            commands.append(shlex.split(text))
    return commands


def test_task_hook_is_accepted_by_the_real_validator() -> None:
    module = _engine()
    value = _task_hook()

    validated = module.task_oracle.validate_task_hook(value, PACKAGE_ROOT)

    assert validated["task_family"] == "delivery-change"
    assert validated["lifecycle"] == "one_off"
    assert validated["candidate"]["provider"] == {"type": "workspace"}
    # A copy must be edited for the Change it gates before it is selected.
    assert value["goal"].startswith("Replace this")
    assert BASE_PLACEHOLDER in {item["id"]: item["argv"] for item in value["oracles"]}["diff-check"]
    assert TASK_HOOK.read_bytes().isascii() and b"\r" not in TASK_HOOK.read_bytes()


def test_every_criterion_is_proven_by_a_final_deterministic_command() -> None:
    value = _task_hook()
    oracles = {item["id"]: item for item in value["oracles"]}

    bound = set()
    for criterion in value["acceptance"]:
        assert criterion["oracle_ids"], criterion["id"]
        for oracle_id in criterion["oracle_ids"]:
            oracle = oracles[oracle_id]
            assert oracle["type"] == "command" and oracle["kind"] == "DETERMINISTIC"
            assert "final" in oracle["stages"], oracle_id
            bound.add(oracle_id)
    assert bound == set(oracles), "an Oracle that proves no criterion is dead weight"

    # Everything a command names inside the repository ships with the repository.
    manifest = set(
        json.loads((PACKAGE_ROOT / "RELEASE_PACKAGE_MANIFEST.json").read_text(encoding="utf-8"))[
            "required_paths"
        ]
    )
    for oracle in oracles.values():
        for argument in oracle["argv"]:
            path, _, test_name = argument.partition("::")
            if not path.endswith(".py"):
                continue
            assert path in manifest, argument
            if test_name:  # A renamed test must not turn the criterion into "no tests ran".
                source = (PACKAGE_ROOT / path).read_text(encoding="utf-8")
                assert f"\ndef {test_name}(" in source, argument


def test_local_gate_runs_the_lint_scope_and_strict_scan_that_ci_runs() -> None:
    oracles = {item["id"]: item["argv"] for item in _task_hook()["oracles"]}
    ci = _ci_commands()

    ci_ruff = [command for command in ci if command[:2] == ["ruff", "check"]]
    assert ci_ruff == [["ruff", "check", *oracles["ruff-ci-scope"][4:]]]
    assert oracles["ruff-ci-scope"][:4] == ["python", "-m", "ruff", "check"]

    ci_scan = [command for command in ci if "scripts/prerelease_scan.py" in command]
    assert ci_scan == [["python", "scripts/prerelease_scan.py", "--strict"]]
    # Locally the scan covers what the commit would publish; CI scans the clean tree.
    assert oracles["strict-scan-tracked"] == [*ci_scan[0], "--tracked-only"]


def test_diff_criterion_covers_committed_and_uncommitted_parts_of_a_change(tmp_path) -> None:
    """`git diff HEAD --check` would pass on a committed defect; the gate names the start commit."""
    argv = {item["id"]: item["argv"] for item in _task_hook()["oracles"]}["diff-check"]
    assert _git(tmp_path, "init", "-q").returncode == 0
    (tmp_path / "file.txt").write_text("clean\n", encoding="utf-8")
    _git(tmp_path, "add", "file.txt")
    assert _git(tmp_path, "commit", "-qm", "start").returncode == 0
    start = _git(tmp_path, "rev-parse", "HEAD").stdout.strip()

    def check() -> int:
        command = [start if item == BASE_PLACEHOLDER else item for item in argv]
        return subprocess.run(command, cwd=tmp_path, capture_output=True, check=False).returncode

    unedited = subprocess.run(argv, cwd=tmp_path, capture_output=True, check=False)
    assert unedited.returncode != 0  # the placeholder is not a commit
    assert check() == 0

    (tmp_path / "file.txt").write_text("clean\ntrailing space \n", encoding="utf-8")
    assert check() != 0  # uncommitted
    assert _git(tmp_path, "commit", "-qam", "defect").returncode == 0
    assert check() != 0  # committed: still part of the Change
    assert subprocess.run(["git", "diff", "HEAD", "--check"], cwd=tmp_path, check=False).returncode == 0

    (tmp_path / "file.txt").write_text("clean\nfixed\n", encoding="utf-8")
    assert _git(tmp_path, "commit", "-qam", "fix").returncode == 0
    assert check() == 0


def test_gate_stays_inactive_and_an_unedited_copy_cannot_converge(tmp_path) -> None:
    ignored = (PACKAGE_ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert ".codex/convergence.json" in ignored
    assert ".codex/task-hooks/*.local.json" in ignored
    assert "test-results/3can/" in ignored
    assert "/output/" in ignored

    module = _engine()
    root = tmp_path / "elsewhere"
    (root / ".codex" / "task-hooks").mkdir(parents=True)
    for command in (
        ["git", "init", "-q", str(root)],
        ["git", "-C", str(root), "config", "user.email", "gate@example.invalid"],
        ["git", "-C", str(root), "config", "user.name", "Delivery Gate Test"],
    ):
        subprocess.run(command, check=True)
    (root / ".gitignore").write_text(
        ".codex/convergence.json\ntest-results/3can/\n", encoding="utf-8"
    )
    shutil.copyfile(TASK_HOOK, root / ".codex" / "task-hooks" / "change.json")
    subprocess.run(["git", "-C", str(root), "add", "."], check=True)
    subprocess.run(["git", "-C", str(root), "commit", "-qm", "fixture"], check=True)

    contract = Path(".codex/convergence.json")
    receipt = Path("test-results/3can/convergence/receipt.json")
    # No selector: the versioned example alone activates nothing.
    assert module.load_contract(root, contract) == (None, None)

    digest = module.task_oracle.sha256_json(
        module.task_oracle.validate_task_hook(_task_hook(), root)
    )
    (root / contract).write_text(
        json.dumps(
            {
                "schema": "3can.convergence-contract/v2",
                "status": "active",
                "scope": "current_repository_only",
                "run_id": "delivery-gate-fixture",
                "task_hook": {
                    "path": ".codex/task-hooks/change.json",
                    "sha256": digest,
                    "revision": "v1",
                },
                "activation": {
                    "task_hook_sha256": digest,
                    "confirmed_revision": "v1",
                    "confirmed_by": "owner",
                    "confirmation_ref": "fixture",
                },
                "bindings": {},
                "allowed_fallbacks": [],
                "non_goals": ["Merge, deployment and 3CAN writeback stay separate."],
                "guards": [],
            }
        ),
        encoding="utf-8",
    )

    result = module.verify(root, contract, receipt, stage="final", next_objective="")

    # The start commit is still a placeholder, and the repository under test holds
    # none of the lint, scan or test targets: every criterion fails, none is skipped.
    assert result["outcome"] == "FAIL"
    assert result["proof_eligible"] is False
    assert {item["id"]: item["status"] for item in result["acceptance"]} == {
        "diff-hygiene": "fail",
        "lint": "fail",
        "publication-boundary": "fail",
        "release-contract": "fail",
        "focused-tests": "fail",
    }
    assert [item["status"] for item in result["checks"]] == ["fail"] * 5
    assert result["threecan_writeback"]["performed"] is False
