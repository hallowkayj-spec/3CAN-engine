from __future__ import annotations

import ast
import hashlib
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path


PACKAGE_ROOT = Path(__file__).resolve().parents[2]
SCANNER_PATH = PACKAGE_ROOT / "scripts" / "prerelease_scan.py"
SPEC = importlib.util.spec_from_file_location("threecan_prerelease_scan", SCANNER_PATH)
assert SPEC and SPEC.loader
SCANNER = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = SCANNER
SPEC.loader.exec_module(SCANNER)


def _write_manifest(root: Path, required_paths: list[str]) -> None:
    (root / SCANNER.PACKAGE_MANIFEST).write_text(
        json.dumps(
            {
                "schema_version": 1,
                "package": "fixture",
                "required_paths": required_paths,
            }
        ),
        encoding="utf-8",
    )


def test_real_release_package_manifest_is_complete() -> None:
    # Structural completeness is testable before the final explicit-path
    # staging step.  Git tracking is exercised independently below and by the
    # pre-release scanner in CI.
    assert SCANNER.scan_package_manifest(
        PACKAGE_ROOT,
        verify_git_tracking=False,
    ) == []


def test_public_scanner_detects_generic_user_profile_paths_without_self_exemption(
    tmp_path: Path,
) -> None:
    fixture = tmp_path / "fixture.txt"
    fixture.write_text(
        "C:" + "/Users/example/private.txt\n",
        encoding="utf-8",
    )

    secrets, rebinding = SCANNER.scan(tmp_path)

    assert secrets == []
    assert len(rebinding) == 1
    assert "fixture.txt:1" in rebinding[0]
    source = SCANNER_PATH.read_text(encoding="utf-8")
    assert "rel_posix ==" not in source


PROFILE_PATH = "C:" + "/Users/example/evidence.txt"
STALE_LICENSE = "PolyForm " + "Shield is the old license"


def _tracked_only_fixture(root: Path) -> Path:
    """One staged source file beside untracked local evidence, as in a working checkout."""
    _git(root, "init", "-q")
    tracked = root / "src" / "module.py"
    tracked.parent.mkdir()
    tracked.write_text("VALUE = 1\n", encoding="utf-8")
    run_dir = root / "output" / "run"
    run_dir.mkdir(parents=True)
    (run_dir / "receipt.json").write_text(PROFILE_PATH + "\n", encoding="utf-8")
    (run_dir / "history.md").write_text(STALE_LICENSE + "\n", encoding="utf-8")
    (run_dir / "tool.py").write_text("import numpy as np\nDATA = np.load('cache.npz')\n", encoding="utf-8")
    runtime = root / "graph" / "nodes" / "PRIVATE-node.json"
    runtime.parent.mkdir(parents=True)
    runtime.write_text("{}", encoding="utf-8")
    _git(root, "add", "src/module.py")
    return tracked


def _scan_command(root: Path, *flags: str) -> subprocess.CompletedProcess[str]:
    # The ceiling keeps Git from adopting a checkout that happens to contain the test directory.
    return subprocess.run(
        [sys.executable, str(SCANNER_PATH), str(root), "--strict", *flags],
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "GIT_CEILING_DIRECTORIES": str(root.parent)},
    )


LOCAL_ONLY_FINDINGS = [
    "output/run/receipt.json:1",  # portability: a local profile path
    "graph/nodes/PRIVATE-node.json",  # runtime graph artifact
    "output/run/history.md:1",  # superseded license wording
    "output/run/tool.py",  # unreviewed numpy.load consumer
]


def test_tracked_only_scan_ignores_untracked_local_evidence(tmp_path: Path) -> None:
    """The same checkout, scanned both ways: only the mode decides what is reported."""
    _tracked_only_fixture(tmp_path)

    full = _scan_command(tmp_path)
    tracked_only = _scan_command(tmp_path, "--tracked-only")

    assert all(item in full.stdout for item in LOCAL_ONLY_FINDINGS), full.stdout
    assert not any(item in tracked_only.stdout for item in LOCAL_ONLY_FINDINGS), tracked_only.stdout
    # The fixture is not a release package, so the package-level checks fail both runs.
    assert "package manifest findings" in tracked_only.stdout and tracked_only.returncode == 1
    assert not list(tmp_path.rglob("3can-index-scan-*"))  # the export never lands in the checkout


def test_tracked_only_scan_reports_every_kind_of_staged_finding(tmp_path: Path) -> None:
    tracked = _tracked_only_fixture(tmp_path)
    tracked.write_text(PROFILE_PATH + "\n", encoding="utf-8")
    (tmp_path / "src" / "notes.md").write_text(STALE_LICENSE + "\n", encoding="utf-8")
    (tmp_path / "src" / "loader.py").write_text("import numpy as np\nDATA = np.load('cache.npz')\n", encoding="utf-8")
    _git(tmp_path, "add", "src")
    _git(tmp_path, "add", "-f", "graph/nodes/PRIVATE-node.json")

    reported = _scan_command(tmp_path, "--tracked-only").stdout

    assert all(
        item in reported
        for item in ("src/module.py:1", "src/notes.md:1", "src/loader.py", "graph/nodes/PRIVATE-node.json")
    ), reported
    assert not any(item in reported for item in LOCAL_ONLY_FINDINGS[:1] + LOCAL_ONLY_FINDINGS[2:])


def test_tracked_only_scan_reads_staged_content_whatever_the_working_copy_says(tmp_path: Path) -> None:
    """Index flags and checkout filters change what a working copy shows, never what a commit publishes."""
    _tracked_only_fixture(tmp_path)
    src = tmp_path / "src"
    # Hidden from Git by an index flag, then cleaned in the working copy.
    (src / "hidden.py").write_text(PROFILE_PATH + "\n", encoding="utf-8")
    # Absent from the working copy altogether.
    (src / "sparse.py").write_text(PROFILE_PATH + "\n", encoding="utf-8")
    # Rewritten on every checkout by a locally configured filter.
    (src / "filtered.cfg").write_text(PROFILE_PATH + "\n", encoding="utf-8")
    (tmp_path / ".gitattributes").write_text("*.cfg filter=rewrite\n", encoding="utf-8")
    _git(tmp_path, "config", "filter.rewrite.smudge", "git --version")
    _git(tmp_path, "add", ".gitattributes", "src")
    _git(tmp_path, "update-index", "--assume-unchanged", "src/hidden.py")
    _git(tmp_path, "update-index", "--skip-worktree", "src/sparse.py")
    (src / "hidden.py").write_text("VALUE = None\n", encoding="utf-8")
    (src / "sparse.py").unlink()

    reported = _scan_command(tmp_path, "--tracked-only")

    assert "unstaged" not in reported.stdout  # Git itself sees no difference
    assert all(
        f"src/{name}:1" in reported.stdout for name in ("hidden.py", "sparse.py", "filtered.cfg")
    ), reported.stdout


def test_tracked_only_scan_refuses_unstaged_changes_to_tracked_files(tmp_path: Path) -> None:
    tracked = _tracked_only_fixture(tmp_path)
    commit = ("-c", "user.email=scan@example.invalid", "-c", "user.name=Scan Test", "commit", "-qm")
    staged_then_edited = tmp_path / "src" / "settings.py"
    staged_then_edited.write_text(PROFILE_PATH + "\n", encoding="utf-8")
    staged_then_deleted = tmp_path / "src" / "notes.txt"
    staged_then_deleted.write_text(PROFILE_PATH + "\n", encoding="utf-8")
    _git(tmp_path, "add", "src")
    staged_then_edited.write_text("VALUE = None\n", encoding="utf-8")
    staged_then_deleted.unlink()

    refused = _scan_command(tmp_path, "--tracked-only")

    assert refused.returncode == 1 and "have unstaged changes" in refused.stdout
    assert "src/settings.py" in refused.stdout and "src/notes.txt" in refused.stdout
    assert "src/module.py" not in refused.stdout
    assert "findings" not in refused.stdout  # nothing was scanned

    # Committed with the finding, cleaned in the working copy only: HEAD still publishes it.
    _git(tmp_path, "checkout", "--", "src")
    _git(tmp_path, *commit, "with the finding")
    staged_then_edited.write_text("VALUE = None\n", encoding="utf-8")
    assert "have unstaged changes" in _scan_command(tmp_path, "--tracked-only").stdout

    # Staged: one content again, and the scan runs.
    staged_then_deleted.unlink()
    _git(tmp_path, "add", "-A", "src")
    resolved = _scan_command(tmp_path, "--tracked-only")
    assert "unstaged" not in resolved.stdout and "src/settings.py:1" not in resolved.stdout
    assert tracked.read_text(encoding="utf-8") == "VALUE = 1\n"


def test_tracked_only_scan_fails_closed_without_a_usable_index(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "module.py").write_text("VALUE = 1\n", encoding="utf-8")
    no_git = _scan_command(outside, "--tracked-only")
    assert no_git.returncode == 1
    assert "tracked-only scan requires a readable Git checkout" in no_git.stdout

    # An untracked directory inside another checkout lists nothing; that is not a clean scan.
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    _tracked_only_fixture(checkout)
    nested = checkout / "output" / "run"
    empty = subprocess.run(
        [sys.executable, str(SCANNER_PATH), str(nested), "--strict", "--tracked-only"],
        capture_output=True, text=True, check=False,
        env={**os.environ, "GIT_CEILING_DIRECTORIES": str(tmp_path)},
    )
    assert empty.returncode == 1
    assert "found no Git-tracked files below the root" in empty.stdout

    both = _scan_command(checkout, "--tracked-only", "--extracted-package")
    assert both.returncode == 2 and "--extracted-package" in both.stderr

    # Two tracked names that a case-insensitive file system would merge into one file.
    blob = subprocess.run(
        ["git", "-C", str(checkout), "rev-parse", ":src/module.py"], capture_output=True, text=True, check=True
    ).stdout.strip()
    _git(checkout, "update-index", "--add", "--cacheinfo", f"100644,{blob},src/MODULE.py")
    _git(checkout, "update-index", "--skip-worktree", "src/MODULE.py")
    collision = _scan_command(checkout, "--tracked-only")
    assert collision.returncode == 1 and "differ only in case" in collision.stdout
    _git(checkout, "update-index", "--force-remove", "src/MODULE.py")

    # A conflict in progress has no single staged content.
    subprocess.run(
        ["git", "-C", str(checkout), "update-index", "--index-info"],
        input=f"100644 {blob} 1\tsrc/merge.py\n100644 {blob} 2\tsrc/merge.py\n".encode("ascii"),
        capture_output=True, check=True,
    )
    unmerged = _scan_command(checkout, "--tracked-only")
    assert unmerged.returncode == 1 and "clean" not in unmerged.stdout
    assert "unmerged path" in unmerged.stdout or "unstaged changes" in unmerged.stdout


def test_tracked_only_scan_of_a_subdirectory_covers_that_subdirectory_only(tmp_path: Path) -> None:
    _tracked_only_fixture(tmp_path)
    (tmp_path / "top.py").write_text(PROFILE_PATH + "\n", encoding="utf-8")
    (tmp_path / "src" / "inner.py").write_text(PROFILE_PATH + "\n", encoding="utf-8")
    _git(tmp_path, "add", "top.py", "src/inner.py")

    result = subprocess.run(
        [sys.executable, str(SCANNER_PATH), str(tmp_path / "src"), "--strict", "--tracked-only"],
        capture_output=True, text=True, check=False,
        env={**os.environ, "GIT_CEILING_DIRECTORIES": str(tmp_path.parent)},
    )

    assert "inner.py:1" in result.stdout and "top.py" not in result.stdout, result.stdout


def test_tracked_only_scan_reads_a_tracked_name_that_contains_a_backslash(tmp_path: Path) -> None:
    if os.name == "nt":
        return  # A backslash separates path components there; such a name cannot exist.
    _tracked_only_fixture(tmp_path)
    odd = tmp_path / "odd\\name.py"
    odd.write_text(PROFILE_PATH + "\n", encoding="utf-8")
    _git(tmp_path, "add", "--", odd.name)

    assert "odd\\name.py:1" in _scan_command(tmp_path, "--tracked-only").stdout


def test_manifest_rejects_missing_duplicate_and_escaping_paths(tmp_path: Path) -> None:
    required = tmp_path / "present.txt"
    required.write_text("ok", encoding="utf-8")
    _write_manifest(
        tmp_path,
        ["present.txt", "present.txt", "missing.txt", "../outside.txt"],
    )

    findings = SCANNER.scan_package_manifest(tmp_path)

    assert any("duplicate" in finding for finding in findings)
    assert any("missing" in finding for finding in findings)
    assert any("escapes package" in finding for finding in findings)


def _git(root: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(root), *args],
        check=True,
        capture_output=True,
        text=True,
    )


def test_manifest_rejects_required_files_not_tracked_by_git(tmp_path: Path) -> None:
    _git(tmp_path, "init", "-q")
    present = tmp_path / "present.txt"
    present.write_text("ok", encoding="utf-8")
    _write_manifest(tmp_path, ["present.txt"])
    _git(tmp_path, "add", SCANNER.PACKAGE_MANIFEST)

    findings = SCANNER.scan_package_manifest(tmp_path)

    assert any("required file is not tracked by Git: present.txt" in item for item in findings)

    _git(tmp_path, "add", "present.txt")
    assert SCANNER.scan_package_manifest(tmp_path) == []


def test_manifest_fails_closed_outside_a_git_checkout(tmp_path: Path) -> None:
    (tmp_path / "present.txt").write_text("ok", encoding="utf-8")
    _write_manifest(tmp_path, ["present.txt"])

    findings = SCANNER.scan_package_manifest(tmp_path)

    assert any("not inside a readable Git checkout" in item for item in findings)


def test_runtime_scan_rejects_databases_outside_graph(tmp_path: Path) -> None:
    state = tmp_path / "state"
    state.mkdir()
    (state / "route_ticket_ledger.sqlite3").write_bytes(b"runtime")
    (state / "route_ticket_ledger.sqlite3-wal").write_bytes(b"runtime")
    (state / "route_ticket_ledger.sqlite3-shm").write_bytes(b"runtime")
    (state / "route_ticket_ledger.sqlite3-journal").write_bytes(b"runtime")

    assert SCANNER.scan_runtime_artifacts(tmp_path) == [
        "state/route_ticket_ledger.sqlite3",
        "state/route_ticket_ledger.sqlite3-journal",
        "state/route_ticket_ledger.sqlite3-shm",
        "state/route_ticket_ledger.sqlite3-wal",
    ]


def test_runtime_scan_allows_only_documentation_in_graph(tmp_path: Path) -> None:
    graph = tmp_path / "neural-memory" / "graph"
    graph.mkdir(parents=True)
    (graph / "README.md").write_text("runtime state is local", encoding="utf-8")

    assert SCANNER.scan_runtime_artifacts(tmp_path) == []

    (graph / "activity_log.json").write_text("[]", encoding="utf-8")
    assert SCANNER.scan_runtime_artifacts(tmp_path) == [
        "neural-memory/graph/activity_log.json"
    ]


def test_runtime_scan_rejects_shared_lock_and_project_kit_state(
    tmp_path: Path,
) -> None:
    runtime_files = [
        "neural-memory/.3can-locks/graph-demo.lock",
        "examples/codex-cli-project-kit/data/_3can_runtime/session-demo.json",
        "examples/codex-cli-project-kit/data/_3can_pending_writeback/pending.json",
        "examples/codex-cli-project-kit/test-results/3can/receipt.json",
    ]
    for rel in runtime_files:
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("runtime state", encoding="utf-8")

    assert SCANNER.scan_runtime_artifacts(tmp_path) == sorted(runtime_files)


def test_public_benchmark_fixtures_are_synthetic_and_private_graph_free() -> None:
    fixture_path = (
        PACKAGE_ROOT
        / "neural-memory"
        / "benchmark"
        / "route_benchmark_v1.json"
    )
    fixture = json.loads(fixture_path.read_text(encoding="utf-8"))
    evidence = fixture["release_evidence"]

    assert len(fixture["queries"]) == 46
    assert fixture["fixture_scope"] == "synthetic_public"
    assert evidence["status"] == "synthetic_public_fixture"
    assert evidence["reproducible_from_release_package"] is True
    assert evidence["requires_excluded_runtime_graph"] is False
    assert evidence["raw_result_receipt_included"] is True
    receipt = PACKAGE_ROOT / evidence["result_receipt"]
    assert receipt.is_file()
    receipt_payload = json.loads(receipt.read_text(encoding="utf-8"))
    assert receipt_payload["status"] == "VERIFIED_CANDIDATE"
    assert receipt_payload["route_benchmark"]["queries"] == 46
    for relative_path, expected_sha256 in receipt_payload["source_sha256"].items():
        source_path = PACKAGE_ROOT / relative_path
        assert source_path.is_file()
        git_bytes = source_path.read_bytes().replace(b"\r\n", b"\n")
        assert hashlib.sha256(git_bytes).hexdigest() == expected_sha256
    assert evidence["fixture_changed_after_recorded_2026_04_15_run"] is True
    assert evidence["historical_2026_04_15_score_reproducible"] is False

    substrate = json.loads(
        (
            PACKAGE_ROOT
            / "neural-memory"
            / "benchmark"
            / "substrate_bench_v1.json"
        ).read_text(encoding="utf-8")
    )
    assert len(substrate["cases"]) == 10
    assert substrate["fixture_scope"] == "synthetic_public"
    assert substrate["release_evidence"]["status"] == "synthetic_public_fixture"

    seed_tree = ast.parse(
        (
            PACKAGE_ROOT / "neural-memory" / "backend" / "seed_nodes.py"
        ).read_text(encoding="utf-8")
    )
    seed_ids = {
        keyword.value.value
        for call in ast.walk(seed_tree)
        if isinstance(call, ast.Call)
        and getattr(call.func, "id", None) == "NodeCreate"
        for keyword in call.keywords
        if keyword.arg == "id"
        and isinstance(keyword.value, ast.Constant)
        and isinstance(keyword.value.value, str)
    }
    fixture_ids = {
        node_id
        for query in fixture["queries"]
        for node_id in [query["expected_top1"], *query["expected_any3"]]
    }
    substrate_ids = {
        node_id
        for case in substrate["cases"]
        for node_id in [case["expected_top1"], *case["expected_top3"]]
    }
    assert fixture_ids <= seed_ids
    assert substrate_ids <= seed_ids
    assert SCANNER.scan_public_benchmark_fixtures(PACKAGE_ROOT) == []


def test_public_benchmark_scan_rejects_private_derived_content(
    tmp_path: Path,
) -> None:
    benchmark = tmp_path / "neural-memory" / "benchmark"
    benchmark.mkdir(parents=True)
    safe_payload = {
        "fixture_scope": "synthetic_public",
        "release_evidence": {
            "status": "synthetic_public_fixture",
            "requires_excluded_runtime_graph": False,
        },
        "queries": [],
    }
    for rel in SCANNER.PUBLIC_BENCHMARK_FIXTURES:
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(safe_payload), encoding="utf-8")

    private_payload = dict(safe_payload)
    private_payload["queries"] = [
        {"query": "DeepSeek API key", "expected_top1": "SES-20260419-private"}
    ]
    (tmp_path / SCANNER.PUBLIC_BENCHMARK_FIXTURES[0]).write_text(
        json.dumps(private_payload),
        encoding="utf-8",
    )

    findings = SCANNER.scan_public_benchmark_fixtures(tmp_path)
    assert any("private-derived benchmark content" in item for item in findings)


def test_real_numpy_load_consumers_are_reviewed_and_pickle_disabled() -> None:
    assert SCANNER.scan_numpy_load_policy(PACKAGE_ROOT) == []


def test_numpy_load_policy_rejects_pickle_and_unreviewed_consumers(
    tmp_path: Path,
) -> None:
    for rel in SCANNER.TRUSTED_NUMPY_LOAD_CONSUMERS:
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            "import numpy as np\nnp.load('cache.npz', allow_pickle=False)\n",
            encoding="utf-8",
        )

    unsafe = tmp_path / sorted(SCANNER.TRUSTED_NUMPY_LOAD_CONSUMERS)[0]
    unsafe.write_text(
        "import numpy as np\nnp.load('cache.npz', allow_pickle=True)\n",
        encoding="utf-8",
    )
    rogue = tmp_path / "neural-memory" / "tools" / "unreviewed_loader.py"
    rogue.write_text(
        "import numpy as numeric\nnumeric.load('cache.npz', allow_pickle=False)\n",
        encoding="utf-8",
    )

    findings = SCANNER.scan_numpy_load_policy(tmp_path)
    assert any("must set allow_pickle=False" in item for item in findings)
    assert any("not in the reviewed allowlist" in item for item in findings)


def test_project_kit_ignore_template_covers_local_artifacts() -> None:
    assert SCANNER.scan_project_kit_runtime_ignores(PACKAGE_ROOT) == []


def test_secure_evidence_configuration_is_documented_without_a_secret() -> None:
    env_values = {
        line.split("=", 1)[0]: line.split("=", 1)[1]
        for line in (PACKAGE_ROOT / ".env.example").read_text(
            encoding="utf-8"
        ).splitlines()
        if line and not line.startswith("#") and "=" in line
    }
    assert env_values["THREECAN_TARGET_ROOTS"] == ""
    assert env_values["THREECAN_EVIDENCE_ROOTS"] == ""
    assert env_values["THREECAN_EVIDENCE_HMAC_KEY"] == ""
    assert env_values["THREECAN_EVIDENCE_MAX_BYTES"] == "4194304"

    documentation = "\n".join(
        [
            (PACKAGE_ROOT / "README.md").read_text(encoding="utf-8"),
            (PACKAGE_ROOT / "README.en.md").read_text(encoding="utf-8"),
            (
                PACKAGE_ROOT
                / "docs"
                / "specs"
                / "3CAN_ENGINE"
                / "EVIDENCE.md"
            ).read_text(encoding="utf-8"),
        ]
    )
    for required in (
        "THREECAN_TARGET_ROOTS",
        "THREECAN_EVIDENCE_ROOTS",
        "THREECAN_EVIDENCE_HMAC_KEY",
        "3can.verification-attestation/v1",
        "hmac-sha256:",
        "review_required",
    ):
        assert required in documentation


def test_graph_ignore_is_deny_by_default_but_keeps_readme(tmp_path: Path) -> None:
    (tmp_path / ".gitignore").write_text(
        (PACKAGE_ROOT / ".gitignore").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    _git(tmp_path, "init", "-q")
    private_paths = [
        "neural-memory/graph/maintenance/legacy_error_migration/backups/run/nodes/ERR-x.json",
        "neural-memory/graph/maintenance/legacy_error_migration/archives/run.jsonl",
        "neural-memory/graph/.legacy_error_migration.lock",
        "neural-memory/graph/route_ticket_ledger.sqlite3-wal",
        "neural-memory/.3can-locks/graph-demo.lock",
        "examples/codex-cli-project-kit/data/_3can_pending_writeback/pending.json",
        "examples/codex-cli-project-kit/data/_3can_runtime/session-demo.json",
        "examples/codex-cli-project-kit/test-results/3can/receipt.json",
    ]
    for rel in private_paths:
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("private", encoding="utf-8")
        result = subprocess.run(
            ["git", "-C", str(tmp_path), "check-ignore", "--quiet", "--", rel],
            check=False,
        )
        assert result.returncode == 0, rel

    readme = tmp_path / "neural-memory" / "graph" / "README.md"
    readme.write_text("runtime state is local", encoding="utf-8")
    result = subprocess.run(
        [
            "git",
            "-C",
            str(tmp_path),
            "check-ignore",
            "--quiet",
            "--",
            "neural-memory/graph/README.md",
        ],
        check=False,
    )
    assert result.returncode == 1


def test_real_release_license_policy_is_coherent() -> None:
    assert SCANNER.scan_license_policy(PACKAGE_ROOT) == []


def test_license_policy_rejects_wrong_header_and_stale_candidates(
    tmp_path: Path,
) -> None:
    (tmp_path / "LICENSE").write_text("not the selected license", encoding="utf-8")
    for rel in SCANNER.LICENSE_POLICY_DOCS:
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            "PolyForm Noncommercial; source-available; not OSI open source.",
            encoding="utf-8",
        )
    stale_wording = "\n".join(
        [
            "PolyForm " + "Shield is the old license",
            "建议 " + "GPL-3.0 或 MPL-2.0，许可证" + "还没选",
            "开源 License 暂缓，等评测跑完再定",
            "请提供许可证选择建议",
        ]
    )
    (tmp_path / "stale.md").write_text(stale_wording, encoding="utf-8")

    findings = SCANNER.scan_license_policy(tmp_path)

    assert any("expected PolyForm Noncommercial" in item for item in findings)
    assert sum("conflicting current-license wording" in item for item in findings) >= 4
    assert sum("commercial-use boundary" in item for item in findings) == len(
        SCANNER.LICENSE_POLICY_DOCS
    )
