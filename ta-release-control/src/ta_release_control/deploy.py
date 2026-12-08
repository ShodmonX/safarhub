import json
import subprocess
from dataclasses import asdict
from pathlib import Path
from urllib.parse import quote, urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .test_receipts import COMMIT, canonical, match

# Eleven 240-second Docker calls plus the 900-second browser smoke fit within this bound.
ADMIN_TEST_DEPLOY_TIMEOUT = 3600


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class GitHubRepository:
    def __init__(self, repository, repository_id, token):
        if not match(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository):
            raise ValueError("invalid GitHub repository name")
        self.repository = repository
        self.repository_id = str(repository_id)
        self.headers = {"Accept": "application/vnd.github+json", "Authorization": f"Bearer {token}",
                        "X-GitHub-Api-Version": "2022-11-28"}
        self.opener = build_opener(NoRedirect())

    def _request(self, path, query=None, payload=None):
        url = f"https://api.github.com/repos/{self.repository}"
        if path:
            url += "/" + path
        if query:
            url += "?" + urlencode(query)
        headers = self.headers if payload is None else self.headers | {"Content-Type": "application/json"}
        with self.opener.open(Request(url, headers=headers, data=None if payload is None else canonical(payload)), timeout=15) as response:
            if response.status == 204:
                return None
            return json.loads(response.read(8 * 1024 * 1024))

    def branch(self, ref):
        repo = self._request("")
        if str(repo["id"]) != self.repository_id:
            raise ValueError("service repository ID changed")
        branch = self._request("branches/" + quote(ref, safe=""))
        if branch["protected"] is not True or not match(COMMIT, branch["commit"]["sha"]):
            raise ValueError("service branch is not protected")
        return branch["commit"]["sha"]

    def commit(self, sha):
        if not match(COMMIT, sha):
            raise ValueError("invalid Git commit SHA")
        commit = self._request("git/commits/" + sha)
        if commit["sha"] != sha or not match(COMMIT, commit["tree"]["sha"]):
            raise ValueError("GitHub commit does not match source tree evidence")
        return commit

    def first_parent_since(self, baseline, known):
        tip = self.branch("test")
        sha = tip
        positions = {commit: index for index, (commit, _) in enumerate(known)}
        added = []
        while sha != baseline and sha not in positions:
            commit = self.commit(sha)
            added.append((sha, commit["tree"]["sha"]))
            if not commit["parents"]:
                raise ValueError("test branch diverged from configured first-parent baseline")
            sha = commit["parents"][0]["sha"]
        if known and sha != known[-1][0]:
            raise ValueError("protected test branch history changed")
        return known + list(reversed(added))

    def _runs(self, workflow, ref, **query):
        path = f"actions/workflows/{workflow}/runs"
        for page in range(1, 11):
            payload = self._request(path, {"branch": ref, "per_page": 100, "page": page} | query)
            runs = payload["workflow_runs"]
            for run in runs:
                if str(run["repository"]["id"]) == self.repository_id and run["head_branch"] == ref:
                    yield run
            if len(runs) < 100:
                return

    def _outcome(self, runs, required_jobs):
        entries = list(runs)
        for run in entries:
            if run["conclusion"] != "success":
                continue
            jobs = self._request(f"actions/runs/{run['id']}/jobs", {"per_page": 100})["jobs"]
            if required_jobs <= {job["name"] for job in jobs if job["conclusion"] == "success"}:
                return "success"
        if any(run["status"] != "completed" for run in entries):
            return "pending"
        return "failure" if entries else None

    def test_outcome(self, commit):
        push_runs = self._runs("test-release.yml", "test", event="push", head_sha=commit)
        required = {"checks", "publish"}
        outcome = self._outcome((run for run in push_runs if run["head_sha"] == commit), required)
        if outcome != "success":
            backfill_runs = self._runs("test-release.yml", "test", event="workflow_dispatch")
            backfill = self._outcome((run for run in backfill_runs if run["display_title"] == f"safarhub-test {commit}"), required)
            return backfill or outcome
        return outcome

    def main_outcome(self, commit):
        runs = self._runs("main-candidate.yml", "main", event="push", head_sha=commit)
        return self._outcome((run for run in runs if run["head_sha"] == commit), {"candidate-ci"})

    def request_backfill(self, commit):
        self._request("actions/workflows/test-release.yml/dispatches", payload={"ref": "test", "inputs": {"commit_sha": commit}})


class HookRuntime:
    def __init__(self, repositories, service_hooks):
        self.repositories = repositories
        self.hooks = {service: Path(path).resolve() for service, path in service_hooks.items()}

    def current_main_tree(self, service):
        git = self.repositories[service]
        return git.commit(git.branch("main"))["tree"]["sha"]

    def _execute(self, service, stage, metadata, *, output=False):
        hook = self.hooks[service] / stage
        timeout = ADMIN_TEST_DEPLOY_TIMEOUT if service == "ta-admin" and stage == "test-deploy" else 900
        result = subprocess.run(
            [hook], input=canonical(metadata), cwd=hook.parent, check=True, timeout=timeout,
            stdout=subprocess.PIPE if output else subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        if output:
            return json.loads(result.stdout)

    def preflight(self, candidate):
        self._execute(candidate.service, "preflight", asdict(candidate) | {"candidate_id": candidate.id})

    def migrate(self, candidate):
        self._execute(candidate.service, "migrate", asdict(candidate))

    def switch(self, candidate):
        self._execute(candidate.service, "switch", asdict(candidate))

    def readiness(self, candidate):
        self._execute(candidate.service, "readiness", asdict(candidate))

    def smoke(self, candidate):
        self._execute(candidate.service, "smoke", asdict(candidate))

    def stop(self, candidate):
        self._execute(candidate.service, "stop", asdict(candidate))

    def test_deploy(self, service, commit_sha, tree_sha, deployment_id):
        return self._execute(service, "test-deploy", {
            "service": service, "test_commit_sha": commit_sha, "tree_sha": tree_sha, "test_deployment_id": deployment_id,
        }, output=True)
