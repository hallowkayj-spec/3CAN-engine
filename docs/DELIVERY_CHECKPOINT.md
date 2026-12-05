# Delivery checkpoint

Project Kit owner: development and release tooling. `scripts/3can_delivery.py` reads one same-repository GitHub pull request and one release built from its actual merge commit. A single release can have different PR-head and merge SHAs. The report identifies both and the CI that ran on each. Python 3.11+, Git with SSH signature verification, OpenSSH and GitHub CLI are required. The checkpoint performs read-only GitHub requests. Only an explicit writeback changes a project knowledge node.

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
| PR and review | PR author and a different authorized reviewer with their own GitHub accounts | PR head, actor ID, review ID, current effective review and URL |
| CI and build | Repository Actions workflow with its normal read-only job token and artifact service | Latest matching PR run and push run, passing required jobs on the exact SHA, immutable artifact ID and outer digest |
| E2E | QA signer in an isolated pre-deployment environment | Signed QA record, actual test report for these bytes and configuration |
| UAT | Named business acceptor using their own signing key | Signed decision, QA revision and UAT evidence |
| Release authorization | Named release owner using their own signing key | Separately signed decision, UAT revision and exact rollback target |
| Deployment and rollback | Single authorized publisher with deployment-write access and the target credential | Deployment ID and payload, authenticated status, target readback and smoke log |
| 3CAN | Scoped agent with a verified Project Kit capsule, Workorder and existing project node | Compact semantic delta, compare-and-set receipt and exact readback |

The operator supplies the executable, policy and SSH allowed-signers file from a trusted control checkout or protected runner-mounted configuration. Keep candidate code, developer-provided policy and PR jobs outside that credential boundary. QA runs candidate code in isolation. The publisher and GitHub reader have distinct credentials. The reader needs repository metadata, contents, PR, Actions and deployments read access. Configure only publisher identities whose deployment-write credential is isolated to the authorized job or Supervisor. The environment lock and target credential remain with the publisher.

Copy `examples/codex-cli-project-kit/.agents/delivery.example.json` into that trusted configuration. Replace all synthetic identities with the repository, workflow, full set of required job names, trusted reviewer/publisher GitHub numeric IDs, target/QA environment names and named SSH principals. Populate the allowed-signers file with each principal and its public key using Git's native format, e.g. `qa@example.invalid ssh-ed25519 <public-key>`. Keep signing keys with their respective people or QA system.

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
