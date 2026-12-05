"""Read a development or release checkpoint. Credentials and deployment stay with their owners."""
from __future__ import annotations

import argparse
import hashlib
import importlib
import json
import os
import re
import subprocess
import sys
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote, urlencode, urlsplit

kit = importlib.import_module("3can_codex")
convergence = importlib.import_module("3can_convergence")
SHA = re.compile(r"[0-9a-f]{40}")
DIGEST = re.compile(r"[0-9a-f]{64}")
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}")
SCHEMA = "3can.delivery/v1"


class GateError(ValueError):
    """A specific missing prerequisite or a failed evidence check."""


class Unavailable(OSError):
    """A source could not be read completely."""


def need(condition, reason):
    if not condition:
        raise GateError(reason)


def command(argv, *, cwd=None):
    # Provider error text can contain private URLs. Keep output on the success path only.
    result = subprocess.run(argv, cwd=cwd, capture_output=True, timeout=45, check=False)
    if result.returncode:
        raise Unavailable(f"{Path(argv[0]).stem.upper()}_READ_FAILED")
    return result.stdout.decode("utf-8").strip()


def git(root, *args):
    return command(["git", "--no-replace-objects", "-C", str(root), *args])


def local_ref(root, ref, reason):
    result = subprocess.run(["git", "--no-replace-objects", "-C", str(root), "rev-parse", "--verify",
                             "--quiet", ref + "^{commit}"], capture_output=True, timeout=10)
    value = result.stdout.decode("ascii").strip()
    need(result.returncode == 0 and SHA.fullmatch(value), reason)
    return value


def common_git_dir(root):
    return Path(git(root, "rev-parse", "--path-format=absolute", "--git-common-dir")).resolve()


def github(path, *, pages=False, collection=None):
    args = ["gh", "api", "--hostname", "github.com", "--method", "GET"]
    if pages:
        args += ["--paginate", "--slurp"]
    value = json.loads(command([*args, path]))
    if not pages:
        return value
    rows = []
    for page in value:
        items = page[collection] if collection else page
        if not isinstance(items, list):
            raise Unavailable("INCOMPLETE_PROVIDER_PAGE")
        rows.extend(items)
    return rows


def same_repo(value, repo):
    return (value or {}).get("full_name", "").casefold() == repo


def policy_for(path, root, *, offline=False):
    policy = json.loads(path.read_text(encoding="utf-8"))
    capsule, context, _ = kit._project_execution_reality(root)
    need(context.get("workspace_id"), "PROJECT_OR_ORIGIN_MISMATCH")
    repo = policy["repository"]
    need(isinstance(repo, str) and re.fullmatch(r"[a-z0-9_.-]+/[a-z0-9_.-]+", repo)
         and capsule["git_repository"] == "github.com/" + repo, "POLICY_REPOSITORY_MISMATCH")
    need(policy["schema"] == SCHEMA, "INVALID_POLICY")
    git(root, "check-ref-format", "refs/heads/" + policy["base_branch"])
    if "local_review" in policy:
        cfg = policy["local_review"]
        need(isinstance(cfg, dict) and all(cfg.get(k) == context[k] for k in ("project_id", "project_namespace")),
             "REVIEW_PROJECT_MISMATCH")
        need(isinstance(cfg.get("principal"), str) and cfg["principal"].strip(), "NAMED_REVIEWER_REQUIRED")
        common = common_git_dir(root)
        for value in (path.resolve(), Path(cfg["store"]), Path(cfg["signers"])):
            need(value.is_absolute(), "REVIEW_TRUST_PATH_NOT_ABSOLUTE")
            need(not any(value.resolve().is_relative_to(p) for p in (root, common)), "REVIEW_TRUST_INPUT_INSIDE_CANDIDATE")
        git(root, "check-ref-format", "refs/heads/" + cfg["branch"])
        if "base_ref" in cfg:
            need(cfg["base_ref"].startswith(("refs/heads/", "refs/remotes/origin/")), "INVALID_REVIEW_BASE_REF")
            git(root, "check-ref-format", cfg["base_ref"])
        if offline:
            return policy
    need(NAME.fullmatch(policy["environment"])
         and NAME.fullmatch(policy["qa_environment"]), "INVALID_POLICY")
    git(root, "check-ref-format", "refs/heads/" + policy["evidence_branch"])
    need(policy["base_branch"] != policy["evidence_branch"], "SEPARATE_EVIDENCE_REF_REQUIRED")
    need(re.fullmatch(r"[A-Za-z0-9_.-]+\.ya?ml", policy["workflow"]), "INVALID_WORKFLOW")
    jobs = policy["required_jobs"]
    need(isinstance(jobs, list) and jobs and all(isinstance(j, str) and j.strip() for j in jobs)
         and len(set(jobs)) == len(jobs), "REQUIRED_JOBS_MISSING")
    for key in ("reviewers", "publishers"):
        if key == "reviewers" and "local_review" in policy:
            continue
        ids = policy[key]
        need(isinstance(ids, list) and ids and all(type(i) is int and i > 0 for i in ids),
             "NAMED_PROVIDER_ACTORS_REQUIRED")
    for role in ("qa", "uat", "release"):
        need(isinstance(policy["principals"][role], str) and policy["principals"][role].strip(),
             "NAMED_SIGNERS_REQUIRED")
    return policy


def workflow(api, policy, sha, event, branch, pr):
    query = urlencode({"event": event, "head_sha": sha, "branch": branch, "per_page": 100})
    runs = github(f"{api}/actions/workflows/{policy['workflow']}/runs?{query}",
                  pages=True, collection="workflow_runs")
    runs = [r for r in runs if r["head_sha"] == sha and r["event"] == event
            and r["head_branch"] == branch and same_repo(r["repository"], policy["repository"])
            and same_repo(r["head_repository"], policy["repository"])
            and r["path"] == ".github/workflows/" + policy["workflow"]
            and (event != "pull_request" or any(p["number"] == pr for p in r["pull_requests"]))]
    if not runs:
        return {"passed": False, "reason": "CI_RUN_MISSING", "sha": sha}
    run = max(runs, key=lambda r: (r["run_number"], r["run_attempt"]))
    attempt = run["run_attempt"]
    jobs = github(f"{api}/actions/runs/{run['id']}/attempts/{attempt}/jobs?per_page=100",
                  pages=True, collection="jobs")
    failed = []
    outcomes = {}
    for name in policy["required_jobs"]:
        matches = [j for j in jobs if j["name"] == name]
        outcomes[name] = [{"status": j["status"], "conclusion": j["conclusion"]} for j in matches]
        if len(matches) != 1 or not all(
            j["head_sha"] == sha and j["run_id"] == run["id"] and j["status"] == "completed"
            and j["conclusion"] == "success" for j in matches
        ):
            failed.append(name)
    return {"passed": run["status"] == "completed" and run["conclusion"] == "success" and not failed,
            "sha": sha, "run": run["id"], "attempt": attempt, "conclusion": run["conclusion"],
            "unmet_jobs": failed, "jobs": outcomes, "ref": run["html_url"]}


def review_for(api, policy, pr):
    rows = github(f"{api}/pulls/{pr['number']}/reviews?per_page=100", pages=True)
    latest = {}
    for item in sorted(rows, key=lambda v: v["id"]):
        actor = item["user"]["id"]
        if actor in policy["reviewers"] and actor != pr["user"]["id"] and item["state"] in {
            "APPROVED", "DISMISSED", "CHANGES_REQUESTED"
        }:
            latest[actor] = item
    approvals = [r for r in latest.values() if r["state"] == "APPROVED"
                 and r["commit_id"] == pr["head"]["sha"]]
    return {"passed": bool(approvals) and not any(r["state"] == "CHANGES_REQUESTED" for r in latest.values()),
            "refs": [{"id": r["id"], "actor": r["user"]["id"], "ref": r["html_url"]} for r in approvals]}


def ensure_commit(root, sha):
    if subprocess.run(["git", "--no-replace-objects", "-C", str(root), "cat-file", "-e", sha + "^{commit}"],
                      capture_output=True, timeout=10).returncode:
        git(root, "fetch", "--no-tags", "--no-write-fetch-head", "origin", sha)


def source_subject(api, args, policy, pr, ci):
    sha = pr["merge_commit_sha"]
    name = f"3can-release-{sha}-{ci['attempt']}"
    rows = github(f"{api}/actions/runs/{ci['run']}/artifacts?name={name}&per_page=100",
                  pages=True, collection="artifacts")
    matches = [a for a in rows if a["name"] == name and a["expired"] is False
               and a["workflow_run"]["id"] == ci["run"] and a["workflow_run"]["head_sha"] == sha]
    need(len(matches) == 1, "CI_BUILD_ARTIFACT_MISSING_OR_AMBIGUOUS")
    artifact = matches[0]
    with args.bundle.open("rb") as handle:
        need(artifact["digest"] == "sha256:" + hashlib.file_digest(handle, "sha256").hexdigest(),
             "CI_ARTIFACT_DIGEST_MISMATCH")
        with zipfile.ZipFile(handle) as bundle:
            receipts = [f for f in bundle.infolist() if f.filename.endswith(".receipt.json")]
            need(len(receipts) == 1 and receipts[0].file_size <= 16384, "BUILD_RECEIPT_MISSING")
            receipt = json.loads(bundle.read(receipts[0]))
            need(receipt["source_commit"] == sha, "BUILD_COMMIT_MISMATCH")
            archives = [f for f in bundle.infolist() if f.filename == receipt["archive"]]
            need(receipt["schema_version"] == "3can.public-release-package/v1" and receipt["status"] == "VERIFIED"
                 and len(archives) == 1 and receipt["archive_bytes"] == archives[0].file_size,
                 "BUILD_RECEIPT_MISMATCH")
            with bundle.open(archives[0]) as content:
                digest = hashlib.file_digest(content, "sha256").hexdigest()
                with zipfile.ZipFile(content) as archive:
                    need(archive.comment == sha.encode("ascii"), "ARCHIVE_SOURCE_MISMATCH")
            need(digest == receipt["archive_sha256"], "ARTIFACT_DIGEST_MISMATCH")
    ensure_commit(args.root, sha)
    need(receipt["source_tree"] == git(args.root, "rev-parse", sha + "^{tree}"), "BUILD_TREE_MISMATCH")
    need(NAME.fullmatch(args.config or ""), "CONFIG_VERSION_REQUIRED")
    subject = {"repository": policy["repository"], "pr": pr["number"], "sha": sha, "sha256": digest,
               "environment": policy["environment"], "config": args.config}
    return subject, {"id": artifact["id"], "digest": artifact["digest"], "name": name,
                     "member": receipt["archive"], "ref": artifact["url"]}


def evidence_tip(api, policy):
    name = quote(policy["evidence_branch"], safe="")
    branch = github(f"{api}/branches/{name}")
    need(branch["name"] == policy["evidence_branch"] and branch["protected"] is True,
         "EVIDENCE_BRANCH_UNPROTECTED")
    types = {rule["type"] for rule in github(f"{api}/rules/branches/{name}?per_page=100", pages=True)}
    if not {"non_fast_forward", "deletion"} <= types:
        classic = github(f"{api}/branches/{name}/protection")
        need(classic.get("allow_force_pushes", {}).get("enabled") is False
             and classic.get("allow_deletions", {}).get("enabled") is False,
             "EVIDENCE_HISTORY_REWRITE_ALLOWED")
    tip = branch["commit"]["sha"]
    need(SHA.fullmatch(tip), "EVIDENCE_REF_INVALID")
    return tip


def signed_record(root, tip, path, role, principal, signers):
    listing = git(root, "ls-tree", "-l", tip, "--", path)
    if not listing:
        return None
    mode, kind, blob, size = listing.split("\t", 1)[0].split()
    need((mode, kind) == ("100644", "blob") and int(size) <= 16384, "INVALID_RECORD_BLOB")
    # First-parent history attributes a merge-introduced change to the merge, which is ineligible.
    revision, status, signer, fingerprint, parents = git(
        root, "-c", "gpg.ssh.allowedSignersFile=" + str(signers.resolve()),
        "log", "-1", "--no-show-signature", "--first-parent", "--format=%H%x00%G?%x00%GS%x00%GF%x00%P",
        tip, "--", path).split("\0")
    need(SHA.fullmatch(revision) and status == "G" and signer == principal
         and fingerprint.startswith("SHA256:") and " " not in parents,
         role.upper() + "_SIGNATURE_INVALID")
    record = json.loads(git(root, "cat-file", "blob", blob))
    need(record["schema"] == SCHEMA and record["role"] == role, "INVALID_RECORD_SCHEMA")
    return {"revision": revision, "signer": signer, "record": record}


def evidence_record(root, tip, subject, role, policy, signers):
    path = f"delivery/{subject['pr']}/{subject['environment']}/{role}.json"
    item = signed_record(root, tip, path, role, policy["principals"][role], signers)
    if not item or item["record"]["subject"] != subject:
        return None
    link = item["record"]["evidence"]
    need(safe_link(link), "EVIDENCE_LINK_REQUIRED")
    return {**item, "ref": link}


def review_subject(policy, number, base, head, branch):
    need(SHA.fullmatch(base) and SHA.fullmatch(head), "REVIEW_COMMIT_REQUIRED")
    cfg = policy["local_review"]
    return {"repository": policy["repository"], "project_id": cfg["project_id"],
            "project_namespace": cfg["project_namespace"], "pr": number,
            "base_branch": policy["base_branch"], "base_sha": base, "head_sha": head, "head_branch": branch}


def checkout_subject(root, policy, number, base_ref):
    ref = git(root, "rev-parse", "--symbolic-full-name", "HEAD")
    need(ref.startswith("refs/heads/"), "REVIEW_NAMED_CHANGE_REQUIRED")
    base = local_ref(root, base_ref, "REVIEW_BASE_NOT_CACHED")
    return review_subject(policy, number, base, git(root, "rev-parse", "HEAD"), ref.removeprefix("refs/heads/"))


def signed_review(root, policy, subject):
    cfg = policy["local_review"]
    store, signers = Path(cfg["store"]), Path(cfg["signers"])
    need(store.is_dir() and signers.is_file(), "REVIEW_TRUST_INPUT_UNAVAILABLE")
    # A linked worktree shares writable refs with the candidate, even outside its directory.
    common = common_git_dir(store)
    need(not any(common.is_relative_to(p) for p in (root, common_git_dir(root))), "REVIEW_STORE_SHARED_WITH_CANDIDATE")
    ref = "refs/heads/" + cfg["branch"]
    tip = local_ref(store, ref, "REVIEW_BRANCH_UNAVAILABLE")
    change = hashlib.sha256(("refs/heads/" + subject["head_branch"]).encode()).hexdigest()
    path = f"delivery/reviews/{change}/review"
    item = signed_record(store, tip, path + ".json", "review", cfg["principal"], signers)
    result = {"source": "signed_local", "subject": subject, "tip": tip, "refs": [], "status": "MISSING",
              "decision_path": path + ".json", "evidence_path": path + ".md"}
    if item:
        record = item["record"]
        listing = git(store, "ls-tree", "-l", item["revision"], "--", path + ".md")
        blob = record["evidence"]
        fields = listing.partition("\t")[0].split()
        need(isinstance(blob, str) and SHA.fullmatch(blob) and len(fields) == 4
             and fields[:3] == ["100644", "blob", blob] and int(fields[3]) > 0, "REVIEW_EVIDENCE_MISMATCH")
        result["refs"] = [{"revision": item["revision"], "signer": item["signer"],
                           "ref": item["revision"] + ":" + path + ".md", "blob": blob}]
        decision = record["decision"]
        need(decision in ("approved", "changes_requested", "withdrawn"), "INVALID_REVIEW_DECISION")
        expected = subject if record["subject"].get("pr") is not None else {**subject, "pr": None}
        result["signed_pr"] = record["subject"].get("pr")
        if json.dumps(record["subject"], sort_keys=True) != json.dumps(expected, sort_keys=True):
            result["status"] = "STALE"
        elif decision == "approved":
            try:
                until = datetime.fromisoformat(record.get("expires_at", ""))
            except (TypeError, ValueError):
                raise GateError("REVIEW_EXPIRY_REQUIRED") from None
            need(until.utcoffset() is not None, "REVIEW_EXPIRY_REQUIRED")
            result["expires_at"] = record["expires_at"]
            result["status"] = "APPROVED" if datetime.now(timezone.utc) < until else "EXPIRED"
        else:
            result["status"] = decision.upper()
    need(local_ref(store, ref, "REVIEW_BRANCH_UNAVAILABLE") == tip, "REVIEW_CHANGED_DURING_READ")
    return {**result, "passed": result["status"] == "APPROVED"}


def safe_link(value):
    if not isinstance(value, str):
        return False
    url = urlsplit(value)
    return (url.scheme == "https" and bool(url.hostname) and not url.username and not url.password
            and not url.query and not any(c.isspace() for c in value))


def decisions(args, policy, tip, subject):
    records = {}
    for role in ("qa", "uat", "release"):
        item = evidence_record(args.root, tip, subject, role, policy, args.signers)
        if not item:
            return records, {"qa": "CANDIDATE_DELIVERABLE", "uat": "WAITING_UAT",
                             "release": "WAITING_RELEASE_APPROVAL"}[role]
        record = item.pop("record")
        records[role] = {**item, "decision": record["decision"]}
        if role == "qa":
            if record["decision"] != "passed" or record.get("tested_in") != policy["qa_environment"]:
                return records, "E2E_NOT_PASSED"
        else:
            if record["decision"] in {"withdrawn", "rejected"}:
                return records, role.upper() + "_" + record["decision"].upper()
            prev = records["qa" if role == "uat" else "uat"]["revision"]
            if record["decision"] != "approved" or record.get("after") != prev:
                return records, role.upper() + "_APPROVAL_STALE"
        if role == "release":
            rollback = record["rollback"]
            need(isinstance(rollback, dict) and SHA.fullmatch(rollback.get("sha", ""))
                 and DIGEST.fullmatch(rollback.get("sha256", "")) and NAME.fullmatch(rollback.get("config", ""))
                 and (rollback["sha256"], rollback["config"]) != (subject["sha256"], subject["config"]),
                 "ROLLBACK_TARGET_REQUIRED")
            records[role]["rollback"] = rollback
    return records, "CD_ADMITTED"


def deployment_status(api, deployment, policy, subject):
    rows = github(f"{api}/deployments/{deployment['id']}/statuses?per_page=100", pages=True)
    result = {"id": deployment["id"], "approval": deployment["payload"]["approval"],
              "state": "DEPLOYING", "ref": deployment["statuses_url"]}
    if not rows:
        return result
    latest = max(rows, key=lambda row: row["id"])
    state = latest["state"]
    result["status_id"] = latest["id"]
    if (latest["creator"]["id"] not in policy["publishers"] or latest["environment"] != subject["environment"]):
        result["state"] = "DEPLOYMENT_UNVERIFIED"
    elif state in {"failure", "error"}:
        result["state"] = "DEPLOYMENT_FAILED"
    elif state == "success":
        # Written by the publisher only after reading back BOTH values from the target.
        pair = (subject["sha256"] + "\n" + subject["config"]).encode("ascii")
        expected = "verified sha256:" + hashlib.sha256(pair).hexdigest()
        result["state"] = ("DEPLOYED" if latest["description"] == expected and safe_link(latest["log_url"])
                           else "AWAITING_READBACK")
    elif state not in {"queued", "pending", "in_progress"}:
        result["state"] = "DEPLOYMENT_" + ("INACTIVE" if state == "inactive" else "UNVERIFIED")
    if safe_link(latest.get("log_url")):
        result["ref"] = latest["log_url"]
    return result


def deployment_for(api, args, policy, subject, tip, records):
    query = urlencode({"environment": subject["environment"], "per_page": 100})
    rows = github(f"{api}/deployments?{query}", pages=True)
    rows = [r for r in rows if r["environment"] == subject["environment"]]
    for row in rows:
        if row["task"] == "deploy" and row["sha"] == subject["sha"]:
            payload = row.get("payload")
            if not (row["creator"]["id"] in policy["publishers"] and isinstance(payload, dict)
                    and payload.get("schema") == SCHEMA and isinstance(payload.get("subject"), dict)):
                return {"id": row["id"], "state": "DEPLOYMENT_UNVERIFIED", "ref": row["statuses_url"]}
    rows = [r for r in rows if r["creator"]["id"] in policy["publishers"]
            and isinstance(r["payload"], dict) and r["payload"].get("schema") == SCHEMA]
    attempts = [r for r in rows if r["task"] == "deploy" and r["sha"] == subject["sha"]
                and r["payload"].get("subject") == subject]
    if not attempts:
        return None
    attempt = max(attempts, key=lambda r: r["id"])
    approval = attempt["payload"].get("approval", "")
    need(SHA.fullmatch(approval), "DEPLOYMENT_APPROVAL_INVALID")
    # Reconstruct the signed chain the publisher referenced, even after a withdrawal.
    release = records.get("release", {})
    if release.get("revision") != approval or "rollback" not in release:
        git(args.root, "merge-base", "--is-ancestor", approval, tip)
        old, then = decisions(args, policy, approval, subject)
        need(then == "CD_ADMITTED" and old["release"]["revision"] == approval, "DEPLOYMENT_APPROVAL_UNBOUND")
        release = old["release"]
    result = deployment_status(api, attempt, policy, subject)
    target = {**subject, **release["rollback"]}
    restores = [r for r in rows if r["task"] == "rollback" and r["sha"] == target["sha"]
                and r["payload"].get("rollback_of") == attempt["id"] and r["id"] > attempt["id"]
                and r["payload"].get("approval") == approval and r["payload"].get("subject") == target]
    if restores:
        rollback = deployment_status(api, max(restores, key=lambda r: r["id"]), policy, target)
        result["rollback"] = {**rollback, "target": target}
        result["state"] = {"DEPLOYED": "ROLLED_BACK", "DEPLOYMENT_FAILED": "ROLLBACK_FAILED"}.get(
            rollback["state"], "ROLLBACK_UNVERIFIED")
    return result


def local_checkpoint(root):
    path = convergence.DEFAULT_RECEIPT
    receipt = convergence.read_receipt(root, path)
    head = git(root, "rev-parse", "HEAD")
    info = convergence._summary(root, convergence.DEFAULT_CONTRACT, path)
    clean = not git(root, "status", "--porcelain")
    ready = (info.get("receipt_outcome") == "CONVERGED" and info.get("receipt_current")
             and (info.get("task") or {}).get("task_family") == "delivery-change" and clean
             and head == git(root, "rev-parse", "HEAD") and receipt == convergence.read_receipt(root, path))
    return {"schema": SCHEMA, "state": "LOCAL_READY" if ready else "LOCAL_CHECKPOINT_PENDING",
            "sha": head, "clean": clean, "outcome": info.get("receipt_outcome"),
            "receipt_sha256": (receipt or {}).get("receipt_sha256"), "receipt_ref": path.as_posix(), "admit": False}


def checkpoint(args):
    if args.pr is None and args.require != "review":
        need(not args.hosted, "PR_REQUIRED")
        return local_checkpoint(args.root)
    need((args.pr is None or args.pr > 0) and args.policy, "RELEASE_POLICY_REQUIRED")
    policy = policy_for(args.policy, args.root, offline=not args.hosted)
    repo = policy["repository"]
    local_mode = "local_review" in policy
    if args.require == "review":
        need(local_mode and not args.hosted, "LOCAL_REVIEW_POLICY_REQUIRED")
    if local_mode and not args.hosted:
        need(not args.bundle and args.require in (None, "local", "review"), "HOSTED_CHECK_REQUIRED")
        base_ref = policy["local_review"].get("base_ref", "refs/remotes/origin/" + policy["base_branch"])
        subject = checkout_subject(args.root, policy, args.pr, base_ref)
        local = local_checkpoint(args.root)
        need(local["sha"] == subject["head_sha"], "REVIEW_CHANGED_DURING_READ")
        if args.require == "local":
            report = {**local, "review_subject": subject, "base_ref": base_ref, "source": "local_git"}
        else:
            need(local["clean"], "REVIEW_WORKTREE_DIRTY")
            review = signed_review(args.root, policy, subject)
            report = {"schema": SCHEMA, "state": "LOCAL_REVIEW_" + review["status"], "admit": False,
                      "review": review, "base_ref": base_ref, "development": local}
        need(checkout_subject(args.root, policy, args.pr, base_ref) == subject
             and (not git(args.root, "status", "--porcelain")) == local["clean"], "REVIEW_CHANGED_DURING_READ")
        return report
    api = "repos/" + repo
    pr = github(f"{api}/pulls/{args.pr}")
    need(pr["number"] == args.pr and same_repo(pr["base"]["repo"], repo)
         and same_repo(pr["head"]["repo"], repo) and pr["base"]["ref"] == policy["base_branch"],
         "PR_REPOSITORY_OR_BASE_MISMATCH")
    head = pr["head"]["sha"]
    need(SHA.fullmatch(head), "INVALID_PR_HEAD")
    if args.require == "local":
        local = local_checkpoint(args.root)
        need(local["sha"] == head, "LOCAL_RECEIPT_NOT_PR_HEAD")
        return {**local, "repository": repo, "pr": args.pr, "ref": pr["html_url"]}
    ci = workflow(api, policy, head, "pull_request", pr["head"]["ref"], args.pr)
    if local_mode:
        # After merge the live base ref may have advanced beyond the reviewed integration base.
        if pr["merged"]:
            merge = pr["merge_commit_sha"]
            need(SHA.fullmatch(merge or ""), "BUILD_COMMIT_MISMATCH")
            ensure_commit(args.root, merge)
            base = git(args.root, "rev-parse", merge + "^1")
        else:
            base = pr["base"]["sha"]
        subject = review_subject(policy, args.pr, base, head, pr["head"]["ref"])
        review = signed_review(args.root, policy, subject)
    else:
        review = review_for(api, policy, pr)
    change_ok = ci["passed"] and review["passed"] and not pr["draft"]
    report = {"schema": SCHEMA, "repository": repo, "pr": args.pr, "head": head, "ref": pr["html_url"],
              "draft": pr["draft"], "author": pr["user"]["id"], "base": pr["base"]["ref"],
              "pr_ci": ci, "review": review, "merged": pr["merged"], "admit": False}
    if not pr["merged"] or not args.bundle:
        report["state"] = ("CHANGE_BLOCKED" if not change_ok or (not pr["merged"] and pr["state"] != "open")
                           else "AWAITING_BUILD" if pr["merged"] else "AWAITING_MERGE")
        return report
    need(args.signers and args.signers.is_file(), "RELEASE_INPUTS_MISSING")
    sha = pr["merge_commit_sha"]
    need(SHA.fullmatch(sha or ""), "BUILD_COMMIT_MISMATCH")
    release_ci = workflow(api, policy, sha, "push", policy["base_branch"], args.pr)
    if not release_ci["passed"]:
        return {**report, "state": "RELEASE_CI_BLOCKED", "release_ci": release_ci}
    subject, build = source_subject(api, args, policy, pr, release_ci)
    tip = evidence_tip(api, policy)
    ensure_commit(args.root, tip)
    records, state = decisions(args, policy, tip, subject)
    observed = deployment_for(api, args, policy, subject, tip, records)
    need(evidence_tip(api, policy) == tip, "EVIDENCE_CHANGED_DURING_READ")
    if local_mode:
        need(signed_review(args.root, policy, review["subject"]) == review, "REVIEW_CHANGED_DURING_READ")
    if not change_ok:
        state = "CHANGE_BLOCKED"
    report.update(subject=subject, build=build, release_ci=release_ci, evidence_tip=tip, records=records,
                  gate=state, deployment=observed, admit=state == "CD_ADMITTED" and observed is None,
                  state=observed["state"] if observed else state)
    return report


def semantic_writeback(args, report):
    if not report.get("ref") or not report.get("repository"):
        return {"status": "NOT_APPLICABLE", "reason": "NO_PROVIDER_CHECKPOINT"}
    if not (args.agent and args.workorder and args.output):
        return {"status": "UNAVAILABLE", "error_code": "WRITEBACK_CONTEXT_REQUIRED"}
    try:
        import runtimehook_writeback as wb

        settings = wb.config()
        if not settings:
            return {"status": "UNAVAILABLE", "error_code": "WRITEBACK_NOT_CONFIGURED"}
        binding = wb.connection(settings, args.root, agent_id=args.agent, workorder_id=args.workorder,
                                node_id=args.writeback)
        summary = {k: report[k] for k in ("repository", "pr", "head", "sha", "subject", "gate", "admit",
                                          "receipt_sha256", "deployment") if k in report}
        summary["records"] = {k: v["revision"] for k, v in report.get("records", {}).items()}
        summary["ci"] = [report[k].get("ref") for k in ("pr_ci", "release_ci") if k in report]
        if "build" in report:
            summary["build"] = report["build"]["ref"]
        event = {"event": "milestone", "activation_id": args.workorder, "checkpoint": "delivery",
                 "result": report["state"], "reference": report["ref"],
                 "summary": json.dumps(summary, sort_keys=True, separators=(",", ":"))}
        return wb.deliver(settings, args.root, binding, event)
    except (ValueError, OSError, KeyError, TypeError, AttributeError, RuntimeError, ImportError, subprocess.SubprocessError):
        return {"status": "UNAVAILABLE", "error_code": "WRITEBACK_BINDING_UNAVAILABLE"}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--pr", type=int)
    parser.add_argument("--hosted", action="store_true", help="Read live GitHub PR, CI and release evidence")
    parser.add_argument("--policy", type=Path, help="Operator-owned configuration from a trusted checkout")
    parser.add_argument("--bundle", type=Path, help="Unmodified GitHub Actions artifact ZIP downloaded by ID")
    parser.add_argument("--config", help="Immutable deploy configuration version")
    parser.add_argument("--signers", type=Path, help="Operator-owned Git SSH allowed signers file")
    parser.add_argument("--require", choices=("local", "review", "admit", "deployed", "rolled-back"))
    parser.add_argument("--writeback", metavar="NODE")
    parser.add_argument("--agent")
    parser.add_argument("--workorder")
    parser.add_argument("--output", type=Path, help="Atomically retain the report, including any writeback failure")
    args = parser.parse_args(argv)
    args.root = args.root.resolve()
    code = 0
    try:
        report = checkpoint(args)
        required = {"local": "LOCAL_READY", "review": "LOCAL_REVIEW_APPROVED",
                    "deployed": "DEPLOYED", "rolled-back": "ROLLED_BACK"}
        if args.require and not (report["admit"] if args.require == "admit"
                                 else report["state"] == required[args.require]):
            code = 2
    except GateError as exc:
        report, code = {"schema": SCHEMA, "state": "BLOCKED", "reason": str(exc), "admit": False}, 2
    except (ValueError, KeyError, IndexError, TypeError, AttributeError, OSError,
            zipfile.BadZipFile, subprocess.SubprocessError) as exc:
        reason = str(exc) if isinstance(exc, Unavailable) else "SOURCE_UNREADABLE_OR_INVALID"
        report, code = {"schema": SCHEMA, "state": "UNAVAILABLE", "reason": reason, "admit": False}, 3
    if args.writeback:
        report["writeback"] = semantic_writeback(args, report)
    if args.output:
        convergence._write_json_atomic(args.output, report)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return code


if __name__ == "__main__":
    # Never let a local Git read turn into an implicit network fetch in a partial clone.
    os.environ["GIT_NO_LAZY_FETCH"] = "1"
    sys.exit(main())
