"""Exercise the public checkpoint with real Git, signers and artifact bytes. Only GitHub/CD is simulated."""
from __future__ import annotations

import hashlib
import importlib
import json
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from test_async_graph_concurrency import graph_runtime  # noqa: F401

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "examples" / "codex-cli-project-kit" / "scripts"
REPO = "example/widget"
LINK = "https://example.invalid/evidence/"
SCHEMA = "3can.delivery/v1"


def run(args, cwd=None):
    return subprocess.run(args, cwd=cwd, check=True, text=True, capture_output=True,
                          encoding="utf-8", timeout=45).stdout.strip()


def save(path, data):
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


class Lane:
    def __init__(self, folder, patch):
        self.folder = folder
        self.root = folder / "widget"
        self.root.mkdir()
        patch.syspath_prepend(str(SCRIPTS))
        patch.syspath_prepend(str(ROOT / "scripts"))
        patch.setenv("GIT_CONFIG_GLOBAL", str(folder / "gitconfig"))
        self.tool = importlib.import_module("3can_delivery")
        self.git("init", "-qb", "main")
        self.git("config", "user.email", "developer@example.invalid")
        self.git("config", "user.name", "Fixture developer")
        self.git("config", "core.autocrlf", "false")
        self.git("remote", "add", "origin", "https://github.com/" + REPO + ".git")
        save(self.root / ".agents/project.json", {"schema_version": 1, "project_id": "widget",
             "project_namespace": "widget", "project_root": ".", "git_repository": "github.com/" + REPO})
        (self.root / ".gitignore").write_text(".codex/convergence.json\ntest-results/\n", encoding="utf-8")
        (self.root / "widget.py").write_text("import sys\nprint(int(sys.argv[1]) * 2)\n", encoding="utf-8")
        scan = self.root / "scripts/prerelease_scan.py"
        scan.parent.mkdir()
        scan.write_text("from pathlib import Path\nimport sys\n"
                        "assert (Path(sys.argv[1]) / 'widget.py').is_file()\n", encoding="utf-8")
        self.git("add", ".")
        self.git("commit", "-qm", "Publish the first fixture version")
        self.previous = self.git("rev-parse", "HEAD")
        self.previous_receipt, self.previous_archive = self.build("v1.0.0")
        self.git("switch", "-qc", "change")
        (self.root / "widget.py").write_text("import sys\nprint(int(sys.argv[1]) * 3)\n", encoding="utf-8")
        self.git("commit", "-qam", "Triple the input")
        self.head = self.git("rev-parse", "HEAD")
        self.git("switch", "-q", "main")
        self.git("merge", "--no-ff", "-qm", "Merge the reviewed change", self.head)
        self.candidate = self.git("rev-parse", "HEAD")
        self.receipt, self.archive = self.build("v1.1.0")
        self.bundle = folder / "download.zip"
        self.pack()
        self.signers = folder / "allowed_signers"
        for role in ("qa", "uat", "release"):
            key = folder / (role + "-key")
            run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)])
            with self.signers.open("a", encoding="utf-8") as allowed:
                allowed.write(role + "@example.invalid " + key.with_suffix(".pub").read_text().strip() + "\n")
        self.git("switch", "-qc", "delivery-records")
        self.tip = self.candidate
        self.policy = {"schema": SCHEMA, "repository": REPO, "base_branch": "main",
                       "evidence_branch": "delivery-records", "workflow": "ci.yml",
                       "required_jobs": ["tests", "lint"], "reviewers": [20], "publishers": [40],
                       "environment": "preview", "qa_environment": "qa",
                       "principals": {r: r + "@example.invalid" for r in ("qa", "uat", "release")}}
        self.subject = {"repository": REPO, "pr": 7, "sha": self.candidate,
                        "sha256": self.receipt["archive_sha256"], "environment": "preview", "config": "cfg2"}
        self.restore = {"sha": self.previous, "sha256": self.previous_receipt["archive_sha256"], "config": "cfg1"}
        self.pr = {"number": 7, "user": {"id": 10}, "state": "closed", "merged": True, "draft": False,
                   "merge_commit_sha": self.candidate, "html_url": LINK + "pr-7",
                   "head": {"sha": self.head, "ref": "change", "repo": {"full_name": REPO}},
                   "base": {"ref": "main", "repo": {"full_name": REPO}}}
        self.reviews = [{"id": 21, "user": {"id": 20}, "state": "APPROVED", "commit_id": self.head,
                         "html_url": LINK + "review-21"}]
        self.runs, self.jobs = [], {}
        self.new_run("pull_request", self.head, 100)
        self.new_run("push", self.candidate, 101)
        self.deployments = []
        self.statuses = {}
        self.protected = True
        self.rules = [{"type": "non_fast_forward"}, {"type": "deletion"}]
        patch.setattr(self.tool, "github", self.api)

    def git(self, *args):
        return run(["git", "-C", str(self.root), *args])

    def build(self, version):
        builder = importlib.import_module("build_release")
        receipt = builder.build_release(self.root, version, self.folder / "artifacts", "HEAD")
        return receipt, self.folder / "artifacts" / receipt["archive"]

    def pack(self):
        with zipfile.ZipFile(self.bundle, "w") as archive:
            archive.write(self.archive, self.archive.name)
            archive.writestr("build.receipt.json", json.dumps(self.receipt))
        self.artifact = {"id": 310, "name": f"3can-release-{self.candidate}-1", "expired": False,
                         "workflow_run": {"id": 101, "head_sha": self.candidate},
                         "digest": "sha256:" + hashlib.sha256(self.bundle.read_bytes()).hexdigest(),
                         "url": LINK + "artifact-310"}

    def new_run(self, event, sha, number):
        branch = "main" if event == "push" else "change"
        repo = {"full_name": REPO}
        self.runs.append({"id": number, "run_attempt": 1, "run_number": number, "head_sha": sha,
                          "event": event, "head_branch": branch, "head_repository": repo, "repository": repo,
                          "pull_requests": [{"number": 7}], "path": ".github/workflows/ci.yml",
                          "status": "completed", "conclusion": "success", "html_url": LINK + str(number)})
        self.jobs[number] = [{"name": name, "run_id": number, "head_sha": sha, "status": "completed",
                              "conclusion": "success"} for name in self.policy["required_jobs"]]

    def api(self, path, *, pages=False, collection=None):
        url = urlsplit(path)
        assert url.path.startswith("repos/" + REPO + "/")
        rel = url.path.split("/", 3)[3]
        if rel == "pulls/7":
            return self.pr
        if rel == "pulls/7/reviews":
            return self.reviews
        if rel == "actions/workflows/ci.yml/runs":
            query = parse_qs(url.query)
            return [r for r in self.runs if [r["head_sha"]] == query["head_sha"]]
        if rel.endswith("/artifacts"):
            return [self.artifact]
        if rel.startswith("actions/runs/"):
            return self.jobs[int(rel.split("/")[2])]
        if rel == "branches/delivery-records":
            return {"name": "delivery-records", "protected": self.protected, "commit": {"sha": self.tip}}
        if rel == "rules/branches/delivery-records":
            return self.rules
        if rel == "branches/delivery-records/protection":
            return {"allow_deletions": {"enabled": False}, "allow_force_pushes": {"enabled": True}}
        if rel == "deployments":
            return self.deployments
        if rel.startswith("deployments/"):
            return self.statuses[int(rel.split("/")[1])]
        raise AssertionError(path)

    def cli(self, *extra, release=True, **options):
        save(self.folder / "policy.json", self.policy)
        report = self.folder / "result.json"
        args = ["--root", str(self.root), "--output", str(report)]
        if options.get("local") is not True:
            args += ["--pr", "7", "--policy", str(self.folder / "policy.json")]
            if release:
                args += ["--bundle", str(self.bundle),
                         "--config", self.subject["config"], "--signers", str(self.signers)]
        code = self.tool.main([*args, *extra])
        return code, json.loads(report.read_text(encoding="utf-8"))

    def sign(self, role, decision, *, signer=None, subject=None, **fields):
        record = {"schema": SCHEMA, "subject": subject or self.subject, "role": role, "decision": decision,
                  "evidence": LINK + role, **fields}
        path = self.root / f"delivery/7/preview/{role}.json"
        save(path, record)
        self.git("add", str(path))
        self.git("-c", "gpg.format=ssh", "-c", "user.signingkey=" + str(self.folder / ((signer or role) + "-key")),
                 "commit", "-S", "-qm", role + " " + decision)
        self.tip = self.git("rev-parse", "HEAD")
        return self.tip

    def approve(self):
        qa = self.sign("qa", "passed", tested_in="qa")
        uat = self.sign("uat", "approved", after=qa)
        return self.sign("release", "approved", after=uat, rollback=self.restore)

    def publish(self, approval, *, rollback_of=None):
        target = {**self.subject, **(self.restore if rollback_of else {})}
        source = self.previous_archive if rollback_of else self.archive
        destination = self.folder / "simulated-target"
        destination.mkdir(exist_ok=True)
        running = destination / "deployed.zip"
        shutil.copyfile(source, running)
        (destination / "config").write_text(target["config"], encoding="utf-8")
        read_digest = hashlib.sha256(running.read_bytes()).hexdigest()
        read_config = (destination / "config").read_text(encoding="utf-8")
        assert exercise_archive(running, destination) == ("14" if rollback_of else "21")
        identifier = 500 + len(self.deployments)
        payload = {"schema": SCHEMA, "subject": target, "approval": approval}
        if rollback_of:
            payload["rollback_of"] = rollback_of
        self.deployments.append({"id": identifier, "sha": target["sha"], "environment": "preview",
                                 "task": "rollback" if rollback_of else "deploy", "payload": payload,
                                 "creator": {"id": 40}, "statuses_url": LINK + str(identifier)})
        readback = hashlib.sha256(f"{read_digest}\n{read_config}".encode("ascii")).hexdigest()
        self.statuses[identifier] = [{"id": identifier + 10, "state": "success", "environment": "preview",
                                      "description": "verified sha256:" + readback,
                                      "log_url": LINK + "readback", "creator": {"id": 40}}]
        return identifier


def exercise_archive(archive, folder):
    with zipfile.ZipFile(archive) as bundle:
        path = next(p for p in bundle.namelist() if p.endswith("/widget.py"))
        entry = bundle.extract(path, folder)
    return run([sys.executable, entry, "7"])


@pytest.fixture
def lane(tmp_path, monkeypatch):
    return Lane(tmp_path, monkeypatch)


@pytest.fixture
def sign_review(lane):
    store = lane.folder / "operator-review"
    store.mkdir()

    def git(*args):
        return run(["git", "-C", str(store), *args])

    git("init", "-qb", "reviews")
    git("config", "user.name", "Local reviewer")
    git("config", "user.email", "review@example.invalid")
    git("config", "core.autocrlf", "false")
    git("commit", "--allow-empty", "-qm", "Initialize reviewer-controlled history")
    key = lane.folder / "review-key"
    run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)])
    with lane.signers.open("a", encoding="utf-8") as allowed:
        allowed.write("review@example.invalid " + key.with_suffix(".pub").read_text().strip() + "\n")
    lane.policy["local_review"] = {"store": str(store), "branch": "reviews", "signers": str(lane.signers),
                                   "principal": "review@example.invalid", "project_id": "widget",
                                   "project_namespace": "widget"}
    del lane.policy["reviewers"]
    lane.pr["base"]["sha"] = lane.previous
    lane.git("update-ref", "refs/remotes/origin/main", lane.previous)
    lane.git("switch", "-q", "change")

    def sign(decision="approved", *, subject=None, signer=key, **fields):
        change = hashlib.sha256(b"refs/heads/change").hexdigest()
        directory = "delivery/reviews/" + change
        path = store / directory
        path.mkdir(parents=True, exist_ok=True)
        (path / "review.md").write_text("Checked input 7 and observed output 21.\n", encoding="utf-8")
        git("add", "--", directory + "/review.md")
        record = {"schema": SCHEMA, "role": "review", "decision": decision,
                  "subject": subject or {"repository": REPO, "project_id": "widget", "project_namespace": "widget",
                                         "base_branch": "main", "base_sha": lane.previous,
                                         "head_sha": lane.head, "head_branch": "change", "pr": 7},
                  "evidence": git("rev-parse", ":" + directory + "/review.md"),
                  "expires_at": "2099-01-01T00:00:00Z", **fields}
        save(path / "review.json", record)
        git("add", "--", directory + "/review.json")
        opts = ["-c", "gpg.format=ssh", "-c", "user.signingkey=" + str(signer)] if signer else []
        git(*opts, "commit", "-S" if signer else "--no-gpg-sign", "-qm", decision)
        return git("rev-parse", "HEAD")

    return sign


def test_signed_local_review_offline_and_negative_decisions(lane, sign_review, monkeypatch):
    def no_hosted(*args, **kwargs):
        pytest.fail("offline checkpoint requested GitHub")

    monkeypatch.setattr(lane.tool, "github", no_hosted)
    def read():
        return lane.cli("--require", "review", release=False)

    assert read()[1]["state"] == "LOCAL_REVIEW_MISSING"
    revision = sign_review()
    code, report = read()
    assert (code, report["state"], report["admit"]) == (0, "LOCAL_REVIEW_APPROVED", False)
    assert report["review"]["refs"][0]["revision"] == revision
    assert report["review"]["refs"][0]["ref"] == revision + ":" + report["review"]["evidence_path"]
    assert lane.cli("--require", "local", release=False)[1]["state"] == "LOCAL_CHECKPOINT_PENDING"
    assert lane.cli("--require", "admit")[1]["reason"] == "HOSTED_CHECK_REQUIRED"
    for decision in ("changes_requested", "withdrawn"):
        sign_review(decision)
        code, report = read()
        assert (code, report["state"]) == (2, "LOCAL_REVIEW_" + decision.upper())
    sign_review(expires_at="2000-01-01T00:00:00Z")
    assert read()[1]["state"] == "LOCAL_REVIEW_EXPIRED"
    sign_review(expires_at="2099-01-01")
    assert read()[1]["reason"] == "REVIEW_EXPIRY_REQUIRED"
    sign_review(evidence="0" * 40)
    assert read()[1]["reason"] == "REVIEW_EVIDENCE_MISMATCH"
    sign_review("changes_requested", signer=lane.folder / "qa-key")
    assert read()[1]["reason"] == "REVIEW_SIGNATURE_INVALID"
    sign_review(signer=None)
    assert read()[1]["reason"] == "REVIEW_SIGNATURE_INVALID"


def test_signed_review_binds_project_pr_base_head_and_store(lane, sign_review):
    sign_review()
    def read():
        return lane.cli("--require", "review", release=False)[1]

    subject = read()["review"]["subject"]
    for key, value in (("repository", "other/widget"), ("project_namespace", "other"), ("project_id", "other"),
                       ("pr", 8), ("base_branch", "other"), ("base_sha", lane.candidate), ("head_sha", lane.previous),
                       ("head_branch", "other")):
        sign_review(subject={**subject, key: value})
        assert read()["state"] == "LOCAL_REVIEW_STALE"
    sign_review()
    lane.git("update-ref", "refs/remotes/origin/main", lane.candidate)
    assert read()["state"] == "LOCAL_REVIEW_STALE"
    lane.git("update-ref", "-d", "refs/remotes/origin/main")
    assert read()["reason"] == "REVIEW_BASE_NOT_CACHED"
    lane.git("update-ref", "refs/remotes/origin/main", lane.previous)
    lane.git("commit", "--allow-empty", "-qm", "New candidate")
    assert read()["state"] == "LOCAL_REVIEW_STALE"
    lane.policy["local_review"]["store"] = str(lane.root)
    assert read()["reason"] == "REVIEW_TRUST_INPUT_INSIDE_CANDIDATE"
    linked = lane.folder / "linked"
    lane.git("worktree", "add", "--detach", str(linked), lane.head)
    lane.policy["local_review"]["store"] = str(linked)
    assert read()["reason"] == "REVIEW_STORE_SHARED_WITH_CANDIDATE"


def test_pre_pr_signature_and_explicit_local_base(lane, sign_review):
    lane.git("update-ref", "-d", "refs/remotes/origin/main")
    lane.git("branch", "review-base", lane.previous)
    lane.policy["local_review"]["base_ref"] = "refs/heads/review-base"
    args = ["--policy", str(lane.folder / "policy.json"), "--require", "review"]
    _, request = lane.cli(*args, local=True)
    subject = request["review"]["subject"]
    assert subject["pr"] is None and subject["base_sha"] == lane.previous and subject["head_branch"] == "change"
    revision = sign_review(subject=subject)
    assert lane.cli(*args, local=True)[0] == 0
    lane.pr.update(merged=False, state="open")
    _, hosted = lane.cli("--hosted", release=False)
    assert hosted["state"] == "AWAITING_MERGE" and hosted["review"]["signed_pr"] is None
    assert hosted["review"]["refs"][0]["revision"] == revision
    lane.pr["head"]["ref"] = "different-change"
    assert lane.cli("--hosted", release=False)[1]["state"] == "CHANGE_BLOCKED"


@pytest.mark.parametrize("moved", ["head", "base", "dirty"])
def test_signed_local_review_rechecks_checkout(lane, sign_review, monkeypatch, moved):
    sign_review()
    verify = lane.tool.signed_review

    def move_after_verification(*args):
        review = verify(*args)
        assert review["passed"]
        if moved == "head":
            lane.git("commit", "--allow-empty", "-qm", "Candidate changed during read")
        elif moved == "base":
            lane.git("update-ref", "refs/remotes/origin/main", lane.candidate)
        else:
            (lane.root / "widget.py").write_text("print(0)\n")
        return review

    monkeypatch.setattr(lane.tool, "signed_review", move_after_verification)
    code, report = lane.cli("--require", "review", release=False)
    assert (code, report["reason"], report["admit"]) == (2, "REVIEW_CHANGED_DURING_READ", False)


def test_opted_in_signed_review_with_same_account_and_separate_release(lane, sign_review):
    sign_review()
    lane.pr.update(merged=False, state="open")
    lane.reviews = [{"id": 21, "user": lane.pr["user"], "state": "COMMENTED", "commit_id": lane.head}]
    _, report = lane.cli("--hosted", release=False)
    assert report["state"] == "AWAITING_MERGE" and report["review"]["source"] == "signed_local"
    assert report["review"]["passed"] and not report["admit"]
    lane.pr["base"]["sha"] = lane.candidate
    assert lane.cli("--hosted", release=False)[1]["state"] == "CHANGE_BLOCKED"
    lane.pr.update(merged=True, state="closed")
    lane.git("switch", "-q", "delivery-records")
    lane.sign("qa", "passed", tested_in="qa")
    assert lane.cli("--hosted", "--require", "admit")[1]["state"] == "WAITING_UAT"
    sign_review("changes_requested")
    assert lane.cli("--hosted", "--require", "admit")[1]["state"] == "CHANGE_BLOCKED"


def test_complete_delivery_and_rollback(lane, capsys):
    states = []

    def check(expected, *flags, code=0, **opts):
        actual, report = lane.cli(*flags, **opts)
        assert (actual, report["state"]) == (code, expected), report
        states.append(expected)
        return report

    # A fixture-specific command oracle uses the real convergence selector, verifier and receipt.
    lane.git("switch", "-q", "change")
    hook = json.loads((ROOT / ".codex/task-hooks/delivery-change.example.json").read_text(encoding="utf-8"))
    hook["goal"] = "The widget triples a numeric input"
    hook["acceptance"] = [{"id": "widget", "text": hook["goal"], "oracle_ids": ["smoke"]}]
    hook["oracles"] = [{"id": "smoke", "type": "command", "kind": "DETERMINISTIC", "version": "v1",
                        "argv": [sys.executable, "-c",
                                 "import subprocess,sys; assert subprocess.check_output("
                                 "[sys.executable,'widget.py','7']).strip()==b'21'"],
                        "stages": ["final"], "timeout_seconds": 30}]
    # Synthesized local selector lives under the same ignores as the standard repository gate.
    local_path = ".codex/task-hooks/change.local.json"
    with (lane.root / ".git/info/exclude").open("a", encoding="utf-8") as excludes:
        excludes.write("\n" + local_path + "\n")
    save(lane.root / local_path, hook)
    engine = lane.tool.convergence
    digest = engine.task_oracle.sha256_json(engine.task_oracle.validate_task_hook(hook, lane.root))
    selector = json.loads((SCRIPTS.parent / ".codex/convergence.example.json").read_text(encoding="utf-8"))
    selector["run_id"] = "synthetic-widget"
    selector["task_hook"].update(path=local_path, sha256=digest)
    selector["activation"].update(task_hook_sha256=digest, confirmation_ref="synthetic fixture")
    save(lane.root / engine.DEFAULT_CONTRACT, selector)
    local = engine.verify(lane.root, engine.DEFAULT_CONTRACT, engine.DEFAULT_RECEIPT, stage="final", next_objective="")
    assert local["outcome"] == "CONVERGED", local
    verified = check("LOCAL_READY", "--require", "local", release=False)
    assert verified["sha"] == lane.pr["head"]["sha"] and verified["receipt_sha256"] == local["receipt_sha256"]
    (lane.root / "widget.py").write_text("print(0)\n", encoding="utf-8")
    check("LOCAL_CHECKPOINT_PENDING", "--require", "local", code=2, release=False)
    lane.git("restore", "widget.py")
    lane.git("switch", "-q", "delivery-records")
    lane.pr.update(merged=False, state="open")
    check("AWAITING_MERGE", release=False)
    lane.pr.update(merged=True, state="closed")
    check("AWAITING_BUILD", release=False)
    check("CANDIDATE_DELIVERABLE", "--require", "admit", code=2)
    assert exercise_archive(lane.archive, lane.folder / "qa") == "21"
    qa = lane.sign("qa", "passed", tested_in="qa")
    check("WAITING_UAT", "--require", "admit", code=2)
    uat = lane.sign("uat", "approved", after=qa)
    check("WAITING_RELEASE_APPROVAL", "--require", "admit", code=2)
    approved = lane.sign("release", "approved", after=uat, rollback=lane.restore)
    admission = check("CD_ADMITTED", "--require", "admit")
    assert admission["records"]["uat"]["signer"] == "uat@example.invalid"
    assert admission == lane.cli("--require", "admit")[1]
    deployment_id = lane.publish(approved)
    report = check("DEPLOYED", "--require", "deployed")
    assert not report["admit"]
    assert lane.cli("--require", "admit")[0] == 2
    lane.statuses[deployment_id].append({**lane.statuses[deployment_id][0], "id": 800, "state": "failure"})
    check("DEPLOYMENT_FAILED")
    lane.publish(approved, rollback_of=deployment_id)
    checked = check("ROLLED_BACK", "--require", "rolled-back")
    assert checked["deployment"]["rollback"]["target"]["sha256"] == lane.previous_receipt["archive_sha256"]
    capsys.readouterr()
    print("Synthetic release:", " -> ".join(states))
    print("QA + deployed artifact: 7 -> 21; restored artifact: 7 -> 14")


@pytest.mark.parametrize("conclusion", ["failure", "skipped", "neutral", "cancelled", None])
def test_new_ci_attempt_supersedes_success(lane, conclusion):
    lane.new_run("pull_request", lane.head, 102)
    lane.jobs[102][0]["conclusion"] = conclusion
    code, report = lane.cli("--require", "admit", release=False)
    assert (code, report["state"], report["pr_ci"]["unmet_jobs"]) == (2, "CHANGE_BLOCKED", ["tests"])


def test_missing_jobs_release_sha_and_wrong_review(lane):
    lane.jobs[101].pop()
    assert lane.cli()[1]["state"] == "RELEASE_CI_BLOCKED"
    for actor, commit, state in [(10, lane.head, "APPROVED"), (20, lane.previous, "APPROVED"),
                                 (20, lane.head, "DISMISSED"), (20, lane.head, "CHANGES_REQUESTED")]:
        lane.reviews = [{**lane.reviews[0], "user": {"id": actor}, "commit_id": commit, "state": state}]
        assert lane.cli(release=False)[1]["state"] == "CHANGE_BLOCKED"


def test_revocation_reapproval_does_not_restore_release(lane):
    approval = lane.approve()
    lane.sign("uat", "withdrawn")
    assert lane.cli("--require", "admit")[1]["state"] == "UAT_WITHDRAWN"
    lane.sign("uat", "rejected")
    assert lane.cli("--require", "admit")[1]["state"] == "UAT_REJECTED"
    original = json.loads(lane.git("show", approval + ":delivery/7/preview/uat.json"))
    uat2 = lane.sign("uat", "approved", after=original["after"])
    assert lane.cli("--require", "admit")[1]["state"] == "RELEASE_APPROVAL_STALE"
    lane.sign("release", "approved", after=uat2, rollback=lane.restore)
    assert lane.cli("--require", "admit")[0] == 0
    lane.sign("release", "withdrawn")
    assert lane.cli()[1]["state"] == "RELEASE_WITHDRAWN"


def test_deployed_fact_survives_later_withdrawal(lane):
    approval = lane.approve()
    lane.publish(approval)
    lane.sign("uat", "withdrawn")
    code, report = lane.cli("--require", "admit")
    assert (code, report["state"], report["gate"]) == (2, "DEPLOYED", "UAT_WITHDRAWN")


def test_wrong_signer_and_unprotected_evidence(lane):
    lane.sign("qa", "passed", tested_in="qa", signer="release")
    assert lane.cli()[1]["reason"] == "QA_SIGNATURE_INVALID"
    lane.protected = False
    assert lane.cli()[1]["reason"] == "EVIDENCE_BRANCH_UNPROTECTED"
    lane.protected, lane.rules = True, []
    assert lane.cli()[1]["reason"] == "EVIDENCE_HISTORY_REWRITE_ALLOWED"


def test_wrong_repo_candidate_environment_and_digest(lane):
    lane.approve()
    for key, value in [("repository", "other/widget"), ("sha", lane.head), ("environment", "other"),
                       ("sha256", "0" * 64), ("config", "cfg3")]:
        lane.sign("qa", "passed", tested_in="qa", subject={**lane.subject, key: value})
        assert lane.cli("--require", "admit")[1]["state"] == "CANDIDATE_DELIVERABLE"
    lane.pr["merge_commit_sha"] = lane.previous
    assert lane.cli()[1]["state"] == "RELEASE_CI_BLOCKED"
    lane.pr["merge_commit_sha"] = lane.candidate
    lane.bundle.write_bytes(lane.bundle.read_bytes() + b"changed")
    assert lane.cli()[1]["reason"] == "CI_ARTIFACT_DIGEST_MISMATCH"
    lane.policy["repository"] = "other/widget"
    assert lane.cli()[1]["reason"] == "POLICY_REPOSITORY_MISMATCH"


def test_missing_smoke_and_wrong_rollback_target(lane):
    approval = lane.approve()
    deployed = lane.publish(approval)
    lane.statuses[deployed][0]["description"] = "success"
    assert lane.cli("--require", "deployed")[1]["state"] == "AWAITING_READBACK"
    rollback = lane.publish(approval, rollback_of=deployed)
    lane.statuses[rollback][0]["description"] = "verified " + "0" * 64 + " cfg1"
    assert lane.cli("--require", "rolled-back")[1]["state"] == "ROLLBACK_UNVERIFIED"


def test_long_config_readback_and_candidate_change(lane):
    lane.subject["config"] = "c" * 80
    lane.restore["config"] = "r" * 80
    approval = lane.approve()
    deployed = lane.publish(approval)
    assert len(lane.statuses[deployed][0]["description"]) <= 140
    assert lane.cli("--require", "deployed")[0] == 0
    lane.publish(approval, rollback_of=deployed)
    assert lane.cli("--require", "rolled-back")[0] == 0
    lane.subject["config"] = "new-config"
    assert lane.cli("--require", "admit")[1]["state"] == "CANDIDATE_DELIVERABLE"


def test_artifact_from_other_run_or_bytes_fails_closed(lane):
    lane.artifact["workflow_run"]["id"] = 900
    assert lane.cli()[1]["reason"] == "CI_BUILD_ARTIFACT_MISSING_OR_AMBIGUOUS"
    lane.receipt["source_commit"] = lane.head
    lane.pack()
    assert lane.cli()[1]["reason"] == "BUILD_COMMIT_MISMATCH"
    lane.receipt["source_commit"] = lane.candidate
    lane.receipt["archive_sha256"] = "0" * 64
    lane.pack()
    assert lane.cli()[1]["reason"] == "ARTIFACT_DIGEST_MISMATCH"


def test_writeback_outage_keeps_evidence_and_no_second_deploy(lane, monkeypatch):
    approval = lane.approve()
    lane.publish(approval)
    monkeypatch.setenv("CODEX_HOME", str(lane.folder / "unconfigured"))
    code, report = lane.cli("--require", "deployed", "--writeback", "DOC-fixture",
                            "--workorder", "WO-fixture", "--agent", "fixture-agent")
    assert (code, report["state"], report["writeback"]["status"]) == (0, "DEPLOYED", "UNAVAILABLE")
    assert not report["admit"] and len(lane.deployments) == 1


def test_optional_writeback_preserves_early_gate_and_exit_code(lane, monkeypatch):
    monkeypatch.setenv("CODEX_HOME", str(lane.folder / "offline"))
    lane.jobs[101][0]["conclusion"] = "failure"
    for opts, expected in [({"local": True}, "LOCAL_CHECKPOINT_PENDING"), ({}, "RELEASE_CI_BLOCKED")]:
        for requirement in [(), ("--require", "admit")]:
            original, report = lane.cli(*requirement, **opts)
            code, logged = lane.cli(*requirement, "--writeback", "DOC-fixture", "--agent", "dev-fixture",
                                    "--workorder", "WO-test", **opts)
            wb = logged.pop("writeback")
            assert wb["status"] in {"NOT_APPLICABLE", "UNAVAILABLE"}
            assert (code, logged) == (original, report)
            assert logged["state"] == expected
    monkeypatch.setitem(sys.modules, "runtimehook_writeback", None)
    code, report = lane.cli("--writeback", "DOC-fixture", "--agent", "dev-fixture", "--workorder", "WO-test")
    assert (code, report["state"], report["writeback"]["status"]) == (0, "RELEASE_CI_BLOCKED", "UNAVAILABLE")


def test_publisher_results_persist_and_replay_in_isolated_graph(lane, graph_runtime, monkeypatch):  # noqa: F811
    module, engine, graph_dir = graph_runtime
    wb = importlib.import_module("runtimehook_writeback")
    node = "DOC-fixture"
    project = {"project_id": "widget", "project_namespace": "widget"}
    engine.create_node(module.NodeCreate(id=node, name="Widget release", cluster="fixture",
                       content=module.NodeContent(notes="Prior release.", extra=project)))
    selector = lane.folder / "selector.json"
    save(selector, {"engine_root": str(lane.folder / "engine"), "graph_root": str(graph_dir)})
    settings = {"client_path": str(SCRIPTS / "3can_codex.py"), "selector_path": str(selector),
                "base_url": "http://127.0.0.1:1"}
    client = wb._client(settings, lane.root)
    online = True

    def transport(base, path, *, payload=None, **kwargs):
        assert base == settings["base_url"]
        if not online:
            return False, {"error": "fixture_offline"}
        if path.startswith("/api/stats"):
            return True, {"healthy": True, "total_nodes": 1, "readiness": {"production_ready": True},
                          "runtime_identity": client._expected_runtime_identity(lane.folder / "engine", graph_dir)}
        if path == "/api/nodes/" + node:
            return True, engine.nodes[node].model_dump(mode="json")
        if path == "/api/writeback":
            keys = ("project_id", "project_namespace", "workspace_id", "workorder_id")
            updated = engine.session_writeback(payload["changes"], agent_id=payload["agent_id"],
                                              execution_context={k: payload[k] for k in keys})
            return True, {"count": len(updated), "updated": updated}
        pytest.fail(path)

    monkeypatch.setattr(wb, "config", lambda: settings)
    monkeypatch.setattr(wb, "_client", lambda *args: client)
    monkeypatch.setattr(client, "_try_json_request", transport)
    approval = lane.approve()
    deployed = lane.publish(approval)
    flags = ("--writeback", node, "--agent", "fixture-publisher", "--workorder", "WO-widget")
    first = lane.cli("--require", "deployed", *flags)[1]["writeback"]
    assert first["status"] == "WRITTEN_AND_READBACK_VERIFIED", first
    assert lane.cli(*flags)[1]["writeback"]["status"] == "ALREADY_RECORDED"
    lane.publish(approval, rollback_of=deployed)
    online = False
    code, report = lane.cli("--require", "rolled-back", *flags)
    assert (code, report["state"], report["writeback"]["status"]) == (0, "ROLLED_BACK", "UNAVAILABLE")
    pending = report["writeback"]["event_id"]
    online = True
    completed = lane.cli(*flags)[1]["writeback"]
    assert (completed["status"], completed["event_id"]) == ("WRITTEN_AND_READBACK_VERIFIED", pending)
    assert lane.cli(*flags)[1]["writeback"]["status"] == "ALREADY_RECORDED"
    saved = json.loads((graph_dir / ("nodes/" + node + ".json")).read_text(encoding="utf-8"))
    assert saved["content"]["notes"].count(first["event_id"]) == saved["content"]["notes"].count(pending) == 1
