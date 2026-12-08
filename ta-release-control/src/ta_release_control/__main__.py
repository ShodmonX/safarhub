import argparse
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from nacl.encoding import HexEncoder
from nacl.signing import SigningKey, VerifyKey

from .agent import ReleaseAgent, ReleaseError
from .deploy import GitHubRepository, HookRuntime
from .host import ReleaseHTTPServer
from .ledger import TestLedger
from .store import ReleaseStore
from .test_receipts import Receipt, canonical, verify_receipt
from .trust import GitHubTrust


def repositories(config):
    return {service: GitHubRepository(settings["repository"], settings["repository_id"],
                                      Path(config["github_token_file"]).read_text().strip())
            for service, settings in config["services"].items()}


def production(config, runtime):
    keys = {service: VerifyKey(Path(settings["test_verify_key_file"]).read_bytes().strip(), encoder=HexEncoder)
            for service, settings in config["services"].items()}
    trust = GitHubTrust(**(config["trust"] | {"actor_ids": frozenset(config["trust"]["actor_ids"])}))
    return ReleaseAgent(ReleaseStore(Path(config["state"])), trust, keys, runtime,
                        workflow_url=config.get("workflow_url"))


def reconcile_test(config, git, runtime, service):
    ledger = TestLedger(config["state"])
    settings = config["services"][service]
    signing_key = SigningKey(Path(settings["test_signing_key_file"]).read_bytes().strip(), encoder=HexEncoder)
    known = [(row["commit_sha"], row["tree_sha"]) for row in ledger.entries(service)]
    history = git.first_parent_since(settings["test_baseline"], known)

    def deploy(commit, tree):
        deployment_id = f"test-{commit}"
        artifact = runtime.test_deploy(service, commit, tree, deployment_id)
        if set(artifact) != {"image_digest", "contract_hash", "migration_revision", "smoke_result"}:
            raise ValueError("test deploy hook returned invalid deployment metadata")
        return Receipt(service, commit, tree, artifact["image_digest"], artifact["contract_hash"],
                       artifact["migration_revision"], deployment_id, artifact["smoke_result"], datetime.now(UTC))

    ledger.reconcile(service, history, git.test_outcome, deploy, signing_key)
    return [{key: value for key, value in item.items() if key != "receipt"} for item in ledger.entries(service)]


def main():
    parser = argparse.ArgumentParser(description="SafarHub host-side release controller")
    parser.add_argument("--config", type=Path, required=True)
    commands = parser.add_subparsers(dest="command", required=True)
    serve = commands.add_parser("serve")
    serve.add_argument("--bind", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8080)
    for action in ("reconcile-test", "export-receipts", "candidate", "request-backfill"):
        command = commands.add_parser(action)
        command.add_argument("service")
    commands.choices["request-backfill"].add_argument("commit_sha")
    receipts = commands.add_parser("import-receipts")
    receipts.add_argument("file", type=Path)
    args = parser.parse_args()
    config = json.loads(args.config.read_bytes())
    if args.command == "export-receipts":
        print(canonical(TestLedger(config["state"]).receipts(args.service)).decode("ascii"))
        return

    git = repositories(config)
    runtime = HookRuntime(git, {service: settings["hooks_dir"] for service, settings in config["services"].items()})
    if args.command == "reconcile-test":
        print(json.dumps(reconcile_test(config, git[args.service], runtime, args.service)))
        return
    if args.command == "request-backfill":
        rows = TestLedger(config["state"]).entries(args.service)
        if not any(row["status"] == "missing_trigger" and row["commit_sha"] == args.commit_sha for row in rows):
            raise ReleaseError("only a missing protected first-parent trigger can be backfilled")
        git[args.service].request_backfill(args.commit_sha)
        return
    agent = production(config, runtime)
    if args.command == "serve":
        admin_key = None
        if config.get("admin_public_key_file"):
            from nacl.signing import VerifyKey
            import base64
            admin_key = VerifyKey(base64.b64decode(
                Path(config["admin_public_key_file"]).read_text().strip(), validate=True))
        with ReleaseHTTPServer((args.bind, args.port), agent, admin_verify_key=admin_key,
                               environment=config.get("environment", "prod")) as server:
            server.serve_forever()
    elif args.command == "import-receipts":
        for signed in json.loads(args.file.read_bytes()):
            service = signed["receipt"]["service"]
            receipt = verify_receipt(signed, agent.receipt_keys[service])
            if receipt.completed_at + timedelta(hours=72) > datetime.now(UTC):
                agent.store.put_receipt(signed)
    elif args.command == "candidate":
        repository = git[args.service]
        commit = repository.branch("main")
        if repository.main_outcome(commit) != "success":
            raise ReleaseError("current protected main commit has not passed candidate CI")
        tree = repository.commit(commit)["tree"]["sha"]
        candidate = agent.create_candidate(args.service, commit, tree)
        print(candidate.id)


if __name__ == "__main__":
    try:
        main()
    except ReleaseError as exc:
        raise SystemExit(str(exc)) from None
