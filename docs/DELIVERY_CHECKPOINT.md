# Delivery checkpoint

Project Kit owner: development and release tooling. `scripts/3can_delivery.py` checks a development worktree, a technical review of one same-repository change, and a release from its actual merge commit. The report identifies the PR head and merge SHA and the CI that ran on each. Local checks use Python 3.11+ and Git. Signed reviews also use OpenSSH. Hosted checks use the GitHub CLI for read-only requests. Only an explicit writeback changes a project knowledge node.

## Run the example

From the engine checkout, run the following with an empty temporary test directory. The test generates short-lived fixture keys, runs the real convergence engine and release builder, exercises the ZIP, signs three Git records and simulates an operator copying and reading back the deployed bytes. It then restores and exercises the previous ZIP. GitHub responses and business actors are synthetic.

```sh
python -m pytest neural-memory/tests/test_delivery_checkpoint.py::test_complete_delivery_and_rollback -qs
python -m pytest neural-memory/tests/test_delivery_checkpoint.py -q
```

The widget returns 21 for input 7 in QA and on the simulated target. The restored version returns 14. The suite also covers edited candidates, wrong principals, independent review, failed/skipped CI, missing or withdrawn decisions, duplicate observations, bad readbacks and unavailable writeback. The publisher writeback test uses an isolated on-disk 3CAN graph, interrupts the transport at rollback, then verifies both semantic events by reading the graph file after replay.

## Who supplies the facts

| Source | Operator and credential | Evidence |
| --- | --- | --- |
| Development checkpoint | Developer in the Change worktree, local Git and the activated delivery-change task | Final current convergence receipt, clean HEAD, receipt digest |
| Technical review | Default team policy uses a listed GitHub reviewer other than the author. An operator can select a local Owner or delegated reviewer holding a trusted SSH signing key | Effective GitHub review of this head, or a signed local decision and report for this project, PR, base and head |
| CI and build | Repository Actions workflow with its normal read-only job token and artifact service | Latest matching PR run and push run, passing required jobs on the exact SHA, immutable artifact ID and outer digest |
| E2E | QA signer in an isolated pre-deployment environment | Signed QA record, actual test report for these bytes and configuration |
| UAT | Named business acceptor using their own signing key | Signed decision, QA revision and UAT evidence |
| Release authorization | Named release owner using their own signing key | Separately signed decision, UAT revision and exact rollback target |
| Deployment and rollback | Single authorized publisher with deployment-write access and the target credential | Deployment ID and payload, authenticated status, target readback and smoke log |
| 3CAN | Scoped agent with a verified Project Kit capsule, Workorder and existing project node | Compact semantic delta, compare-and-set receipt and exact readback |

The operator supplies the executable, policy and SSH allowed-signers file from a trusted control checkout or protected runner-mounted configuration. Keep candidate code, developer-provided policy and PR jobs outside that credential boundary. QA runs candidate code in isolation. The publisher and GitHub reader have distinct credentials. The reader needs repository metadata, contents, PR, Actions and deployments read access. Configure only publisher identities whose deployment-write credential is isolated to the authorized job or Supervisor. The environment lock and target credential remain with the publisher.

Copy `examples/codex-cli-project-kit/.agents/delivery.example.json` into that trusted configuration. Replace all synthetic identities with the repository, workflow, full set of required job names, trusted reviewer/publisher GitHub numeric IDs, target/QA environment names and named SSH principals. Populate the allowed-signers file with each principal and its public key using Git's native format, e.g. `qa@example.invalid ssh-ed25519 <public-key>`. Keep signing keys with their respective people or QA system.

## Offline development and single-maintainer review

Use `python "$D" --root . --require local` for a development receipt. A project that delegates technical review to its Owner or a local reviewer can opt in through an operator-owned policy outside the candidate. The following is a complete local review policy. For hosted use add the same `local_review` object to the full delivery policy. The operator chooses the review source before reading the change.

```json
{
  "schema": "3can.delivery/v1",
  "repository": "example/widget",
  "base_branch": "main",
  "local_review": {
    "project_id": "widget",
    "project_namespace": "widget",
    "store": "/trusted/widget-review",
    "branch": "reviews",
    "signers": "/trusted/widget-review.allowed_signers",
    "principal": "review@example.invalid"
  }
}
```

The operator provisions a separate local Git repository with an initialized review branch, the named reviewer's public key in Git's SSH allowed-signers format, and a trusted copy of the reader. Give the developer read access. Only authorized reviewers may update the current evidence ref and reports. Protect this store and policy from ref rewinds, replacement and changes by candidate code. A linked worktree shares Git refs and is unsuitable as the evidence store. A single GitHub account can author the PR and leave a technical comment. The local approval derives its authority from the reviewer's signature and the operator's trust configuration.

With `D=examples/codex-cli-project-kit/scripts/3can_delivery.py`, these commands work offline from a complete clone. The default base is its cached `refs/remotes/origin/<base_branch>`. To select an existing local integration ref explicitly, set `local_review.base_ref` to its full name, for example `refs/heads/main`. A missing base stops the check. The source is the current named branch and commit. The reader rechecks both refs and the worktree after reading the review.

```sh
python "$D" --root . --require local
python "$D" --root . --policy "$POLICY" --require review --output "$OUT/review-request.json"
```

The second command returns exit 2 and `LOCAL_REVIEW_MISSING` before the first decision. Before opening a PR, the signed subject has `pr: null`. Hosted mode can use it for the same project, repository, source branch and commit, target branch and exact base. Add `--pr 7` to bind the decision to that particular PR as well. Hosted mode gets those facts from GitHub. In both cases the record is selected by the SHA-256 of the full source branch ref, so a later decision for the change supersedes the earlier one.

The reviewer checks `review.subject`, inspects that diff and writes the technical findings at the returned `review.evidence_path` in the separate review repository. Run the following there. Set `EXPIRY` to the reviewer's explicit UTC deadline and `REQUEST` to the report from the preceding command.

```sh
evidence=$(jq -r .review.evidence_path "$REQUEST")
decision=$(jq -r .review.decision_path "$REQUEST")
git add -- "$evidence"
blob=$(git rev-parse ":$evidence")
jq --arg evidence "$blob" --arg until "$EXPIRY" \
  '{schema,role:"review",subject:.review.subject,decision:"approved",expires_at:$until,evidence:$evidence}' \
  "$REQUEST" > "$decision"
git add -- "$decision"
git -c gpg.format=ssh -c user.signingkey="$REVIEW_SIGNING_KEY" commit -S -m "Review widget change 7"
```

Run `--require review` again in the candidate checkout. An eligible signature gives `LOCAL_REVIEW_APPROVED` and exit 0. Its `review.refs` entry names the signer, revision and exact Git blob of the report. To read it offline, pass its `ref` directly to `git -C "$REVIEW_STORE" show`. The development receipt appears separately in `development`. Each local review result has `admit=false`.

To request changes or withdraw approval, the reviewer signs a new decision with `changes_requested` or `withdrawn` and its report. The reader always selects the current policy branch. An expired approval returns `LOCAL_REVIEW_EXPIRED`. A different project, PR, base or head cannot reuse approval. Unsigned records, the wrong signing role, missing or mismatched report bytes and untrusted inputs fail closed. Only an explicit `--hosted` fetches PR and CI facts in this policy. For a merged PR the reader binds the first parent of the actual merge commit as its integration baseline. Integration that rewrites multiple commits and cannot reproduce that baseline requires a fresh review. GitHub review types, QA, business UAT, release authorization and deployment results retain their existing meanings.

```sh
python "$D" --root . --pr 7 --policy "$FULL_POLICY" --hosted
# For release, also supply the verified merged artifact, configuration and release-role signers.
python "$D" --root . --pr 7 --policy "$FULL_POLICY" --hosted --bundle "$BUNDLE" \
  --config "$CONFIG_VERSION" --signers "$SIGNERS" --require admit
```

## A team run

The following shell examples use the checked-out engine layout. An installed Project Kit uses `scripts/3can_delivery.py`. Set `PR`, `POLICY` and `SIGNERS` from the operator's configuration. Store reports outside the source tree or under its ignored output directory.

```sh
D=examples/codex-cli-project-kit/scripts/3can_delivery.py
K=examples/codex-cli-project-kit/scripts/3can_convergence.py
# In the developer's worktree, select and customize the existing delivery-change oracle first.
python "$K" --root . verify --stage final
python "$D" --root . --require local
# Once the PR exists, require the same clean HEAD and current receipt. Attach its digest and link to the PR.
python "$D" --root . --policy "$POLICY" --pr "$PR" --require local
# From the trusted reader, inspect the current PR, decisive review and the latest CI attempt.
python "$D" --root . --policy "$POLICY" --pr "$PR"
```

Selector activation and exact commands are in the [existing delivery gate guide](CODEX_CONVERGENCE_HOOK.md). The PR template records the checks performed by the author. The release reader independently checks provider review and CI. It accepts an approval of the current PR head by a listed reviewer other than its author. A dismissal, change request, draft, missing job, skipped job or unsuccessful run cannot authorize release. Candidate CI must run on a push to the configured base branch at the **merged** SHA. This repository's workflow triggers push CI on `main` and `develop`. An integration branch needs its own corresponding trusted push workflow and artifact retention before it can release through this gate. A missing push run returns `RELEASE_CI_BLOCKED` with `CI_RUN_MISSING`.

For isolated QA before merge, same-repository PR runs retain `3can-pr-<PR>-<head SHA>-<run attempt>`. The normal PR tests run on GitHub's test merge. The preview builder fetches the exact PR head, packages its Git tree and includes the source commit and ZIP digest in the receipt. Select the artifact by its ID in that PR run, verify the outer digest and the receipt, and exercise the extracted ZIP. Report the head, environment and observed results. Preview evidence is scoped to that head. Release admission requires a subsequent merged build and its own QA evidence.

On a qualifying push the build job uploads one Actions artifact named `3can-release-<merge SHA>-<run attempt>` containing the builder's ZIP, checksum and receipt. Download the original artifact ZIP by immutable ID into `BUNDLE` using the read-only credential. The checkpoint resolves the expected artifact again from the exact push run, checks the outer SHA-256, the builder receipt, inner ZIP digest, ZIP source comment and Git tree. Keep the outer download intact. For example, on a binary-safe shell:

```sh
gh api "repos/$REPOSITORY/actions/artifacts/$ARTIFACT_ID/zip" > "$BUNDLE"
python "$D" --root . --policy "$POLICY" --pr "$PR" --signers "$SIGNERS" \
  --bundle "$BUNDLE" --config "$CONFIG_VERSION" --output "$REPORT"
```

The first release report includes the immutable `subject` and the inner archive member. A release without a passing E2E remains `CANDIDATE_DELIVERABLE`. The QA operator extracts exactly that member, verifies its SHA-256 from the report, exercises the candidate with the named configuration in the configured QA environment, and stores the test output at a stable evidence URL.

The role records use Git as their storage and signature verifier. Maintain one protected, append-only, same-repository evidence branch named in the policy. Disable force pushes, branch deletion and bypass for ordinary writers. The operator owns protection and the trusted team policy. Put the three files under `delivery/<PR>/<target environment>/` on this branch. A separate evidence worktree avoids changing the source checkout. Each role signs its own single-parent commit. For example the QA signer's commands, run in the evidence worktree, are:

```sh
DIR="delivery/$PR/$(jq -r .subject.environment "$REPORT")"
mkdir -p "$DIR"
jq --arg link "$QA_REPORT" --arg qa "$QA_ENVIRONMENT" \
  '{schema,subject,role:"qa",decision:"passed",tested_in:$qa,evidence:$link}' "$REPORT" > "$DIR/qa.json"
git add -- "$DIR/qa.json"
git -c gpg.format=ssh -c user.signingkey="$QA_SIGNING_KEY" commit -S -m "Record pre-deployment E2E"
```

Publish the signed commit through the team's authorized evidence-branch process. Read the checkpoint again. Use the following fields for the next two records, copying `schema` and the complete `subject` from that report. Each owner signs and publishes in turn. Record a rejection or withdrawal by replacing that role's file with its separately signed decision. File deletion leaves the approval missing. The checkpoint resolves the current protected ref on each invocation and checks it again after reading.

| File | Additional fields |
| --- | --- |
| `uat.json` | `"role":"uat", "decision":"approved", "after":"<records.qa.revision>", "evidence":"https://example.invalid/uat/7"` |
| `release.json` | `"role":"release", "decision":"approved", "after":"<records.uat.revision>", "evidence":"https://example.invalid/release/7", "rollback":{"sha":"<previous Git SHA>","sha256":"<previous archive SHA-256>","config":"<previous config version>"}` |

A role's current signed commit, complete subject and predecessor are checked independently. Changing QA or UAT requires renewed downstream signatures. A new SHA, archive digest, environment or configuration requires new evidence. Store stable HTTPS evidence pointers without credentials or signed download queries. The report shows the role principal and revision for independent inspection.

## Publish under the environment lock

The protected publisher acquires its existing per-environment lock **before** calling the checkpoint again. In an Actions publisher use one shared concurrency group such as `publish-preview` and `cancel-in-progress: false` across every job that can change that target. Keep the fresh gate, creation of the deployment, actual rollout and first status update in that same locked job. A Supervisor can hold its normal single-writer lock instead. The evidence service and target are separate systems. The operator also checks for an outstanding deployment before a retry and reconciles an ambiguous prior attempt by its provider ID.

```sh
python "$D" --root . --policy "$POLICY" --pr "$PR" --signers "$SIGNERS" \
  --bundle "$BUNDLE" --config "$CONFIG_VERSION" --require admit --output "$REPORT" || exit $?
```

Only `admit=true` and exit zero satisfy the pre-CD gate. The report names the inner archive the operator promotes. The ordinary display command can exit zero for a blocked state. A failed requested gate exits 2. An unreadable authority exits 3.

Use standard GitHub Deployments on this repository. For `task=deploy`, send `ref=subject.sha`, `environment=subject.environment`, `auto_merge=false` and payload `{"schema":"3can.delivery/v1","subject":<report.subject>,"approval":<records.release.revision>}`. The publisher records pending/in-progress, failure/error or success through deployment statuses using its own GitHub identity. On success it reads the running archive digest and configuration from the target, performs its smoke test, and publishes its stable HTTPS log URL in `log_url`. Set the status `environment` explicitly. Compute the 80-character `description` from the **observed** digest and configuration:

```python
description = "verified sha256:" + hashlib.sha256(
    (observed_archive_sha256 + "\n" + observed_config_version).encode("ascii")
).hexdigest()
```

A bare success is `AWAITING_READBACK`. Failure gives `DEPLOYMENT_FAILED`. For restoration create a separately identified deployment with `task=rollback`, the approved rollback SHA as `ref`, the same environment and approval, and `payload.rollback_of` equal to the failed/original deployment ID. Use the original subject with only its SHA, digest and configuration replaced by the signed rollback target. The rollback status and readback follow the same contract. Rechecking a deployment with the exact completed smoke evidence yields `DEPLOYED` or `ROLLED_BACK` and closes further admission for that candidate. Duplicate reads have no publication side effect. A later withdrawal remains visible alongside an observed deployment.

## Record the outcome and boundaries

Add `--writeback NODE --agent AGENT --workorder WORKORDER --output REPORT` at meaningful PR/release boundaries. Use the existing bound 3CAN client, node and scoped agent. Keep the report with the provider evidence. A replay with the same scope and facts reuses the semantic marker. The canonical adapter returns `WRITTEN_AND_READBACK_VERIFIED`, `ALREADY_RECORDED`, `CONFLICT` or `UNAVAILABLE`. When offline, keep the original report and recheck explicitly after recovery. Changed provider facts produce a new observation. A local-only stage without a provider pointer returns `NOT_APPLICABLE` for optional writeback. The release decision and requested gate's exit code are computed independently of writeback.

This version supports a same-repository PR, one merge commit, one GitHub Actions build, a protected evidence branch, and one target per invocation. A successful deployment denotes an identified provider result and target readback at that operation. Current target health, unreported operator actions, customer acceptance, production credentials, branch bypass settings and actual administrator activation remain with their respective owners. The fixed v1 record is opt-in. To roll back this integration, revert the checkpoint change, keep existing signed records and provider receipts for audit, and continue using the previous Project Kit and publisher.

## Basis for the integration

GitHub Actions, Checks, artifacts, PR reviews, protected branches and Deployments are hosted services. The checkpoint reads Actions jobs for the selected attempt because a successful aggregate can contain a skipped job. A Deployment is a request for a ref. Its separate authenticated status, log and target readback establish the observed result. A provider environment can withhold publisher credentials until its own rules pass. [Workflow jobs](https://docs.github.com/en/rest/actions/workflow-jobs), [check runs](https://docs.github.com/en/rest/checks/runs), [artifact API](https://docs.github.com/en/rest/actions/artifacts), [deployments](https://docs.github.com/en/rest/deployments/deployments), [statuses](https://docs.github.com/en/rest/deployments/statuses), [environment rules](https://docs.github.com/en/actions/how-tos/deploy/configure-and-manage-deployments/manage-environments).

The open-source GitHub CLI supplies authenticated paginated reads. The pinned MIT-licensed upload action retains the original release and receipt. Git's SSH signature verification binds each decision to a principal in the operator's signer file. Current branch content supplies revocation and Git object IDs link the three decisions. [CLI usage](https://cli.github.com/manual/gh_api), [CLI implementation and MIT license](https://github.com/cli/cli/tree/v2.97.0), [upload implementation](https://github.com/actions/upload-artifact/blob/v7.0.2/src/upload/upload-artifact.ts), [upload license](https://github.com/actions/upload-artifact/blob/v7.0.2/LICENSE), [Git signature implementation](https://github.com/git/git/blob/v2.51.0/gpg-interface.c), [Git license](https://github.com/git/git/blob/v2.51.0/COPYING).

The project's pytest suite can run the actual archive and observe its output through the normal Python entry point. It requires no browser for this CLI product. Argo CD provides synchronization and health hooks for Kubernetes applications. Its controller needs cluster resources and deployment authority, whereas this project already has an environment publisher. The signed release decision and target readback remain necessary with either deployment tool. [pytest usage](https://docs.pytest.org/en/stable/how-to/usage.html), [pytest implementation and MIT license](https://github.com/pytest-dev/pytest/tree/9.0.2), [Argo CD sync phases](https://argo-cd.readthedocs.io/en/stable/user-guide/sync-waves/), [controller implementation](https://github.com/argoproj/argo-cd/blob/v3.0.0/controller/sync.go), [Apache-2.0 license](https://github.com/argoproj/argo-cd/blob/v3.0.0/LICENSE).
