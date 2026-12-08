# Mandatory Production Approval (including GitHub private repositories)

SafarHub’ning GitHub Pro konfiguratsiyasida private `ta-release-control` dispatch va prod hostdagi OIDC verifier ishlatiladi. Credential prod hostda saqlanadi. Candidate, test receipt va rerun qoidalari [implementatsiya rejasidagi T11 vazifada](../superpowers/plans/2026-11-18-safarhub.md#t11--github-pro-production-release-gate) belgilangan.

## Verified GitHub limitation (November 2026)
GitHub docs state environment **required reviewers** on GitHub Free/Pro/Team are available for **public** repositories; private repository availability differs by plan and is **not safe to assume**. Private repository branch protection/review is available on GitHub Pro/Team/Enterprise, but approval of a PR is not the same as explicit approval to deploy an exact artifact. Sources: [GitHub environment rules](https://docs.github.com/en/actions/how-tos/deploy/configure-and-manage-deployments/manage-environments), [branch protection](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-protected-branches).

## Approach A — native environment review (when your actual plan/repo supports it)
- Github `environment: production` with required reviewers, selected permitted approvers, prevent-self-review if supported.
- Environment secrets visible to deploy job only after approval; production branch restrictions `main`.
- Release job `needs: [verify-candidate]`; its artifact SHA + digest shown in release summary; review approvals audited.
- Check actual repository UI/entitlement; do not assume feature exists in private repo.

## Approach B — recommended robust fallback for private repos
**Separate `ta-release-control` private repository** with tightly limited `write` rights to designated release operators only. It owns the protected release workflow. The production host agent owns deploy credentials and grants operations only after verifying the release request.

1. `main` push in service repo runs all gates and publishes **immutable pending candidate** `(service, commit_sha, tree_sha, image_digest, test_deployment_id, contract_hash, migration_revision, expiry)` to release registry / signed candidate manifest.
2. Authorized person opens `ta-release-control` GitHub Actions `workflow_dispatch`, selects the candidate ID and types a change-ticket/reason. **This is the explicit production authorization**. Keep membership restricted; otherwise `workflow_dispatch` is not independent approval.
3. Release controller fetches candidate from trusted registry/API (does not trust arbitrary input digest), validates it is current, test-verified, unexpired and source-tree-equal to `main`; validates operator GitHub identity against a maintained allowlist/organization team.
4. Controller alone uses prod credentials and deploys the **tested digest**. Audit GitHub actor, run id, UTC time, candidate, digest, migration, resulting health.
5. Any main push without this explicit dispatch leaves prod unchanged. Newer candidate supersedes older only by approval policy, not implicit.

If separate approver is required organizationally, repo access and independent identity must enforce it; solo operator can provide explicit manual authorization, but not two-person approval. For stronger two-person control use separate approver plus separate deployment executor or a paid native protection feature.

## Threats and rules
- **Never** use editable `workflow_dispatch(image_tag=latest)` to deploy arbitrary tag or SHA.
- Candidate may not smuggle source not tested: compare tree hash and registry provenance.
- Release approval for a particular service does not grant all-service prod deploy rights.
- On approval artifact mismatches or stale test (> configured max age), fail closed and require re-test.
- No prod SSH key in pull request test workflow, non-protected branch, GitHub job output, Docker build context or artifact.
- Limit `GITHUB_TOKEN` permissions and pin actions to SHA. If runner compromise, revoke deploy credentials and halt releases.

## Acceptance tests for gate
1. `main` push alone: prod digest **unchanged**; candidate pending.
2. Non-approver dispatch: rejected, no prod credentials or deployment.
3. Approver selects untested digest: rejected.
4. Test completed for digest A but prod candidate digest B: rejected.
5. Authorized dispatch of tested digest: migration preflight, deploy, audit.
6. Migration failure before service switch: no new application traffic.
7. Rollback: previous digest restored without assuming DB downgrade.
