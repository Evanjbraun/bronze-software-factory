"""The job container's entry point: read the job from S3, do it, and write the result back.

Work jobs clone with a read-only token and revoke it before anything else runs, so the model
and the code it writes never hold a usable GitHub credential. Publish jobs run no
model-written code; they sign in as the factory's GitHub App to push.
"""

import os
import subprocess
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from factory.github.client import API, GitHubApp, GitHubError, request
from factory.harness import ClaudeCode
from factory.jobs import AGENT_KINDS, Job, JobResult, publish, work
from factory.model import Task
from factory.workflow import load_workflow


def run_container(env: Mapping[str, str], s3: Any, workdir: Path) -> JobResult:
    bucket, prefix = env["FACTORY_BUCKET"], env["FACTORY_PREFIX"]
    job = Job.model_validate_json(_get(s3, bucket, f"{prefix}/job.json"))
    task = Task.model_validate_json(_get(s3, bucket, f"{prefix}/task.json"))
    repo, out = workdir / "repo", workdir / "out"
    out.mkdir(parents=True, exist_ok=True)
    if job.kind == "publish":
        built_prefix = env["FACTORY_BUILT_PREFIX"]
        built = JobResult.model_validate_json(_get(s3, bucket, f"{built_prefix}/result.json"))
        bundle = out / "run.bundle"
        s3.download_file(bucket, f"{built_prefix}/run.bundle", str(bundle))
        app = GitHubApp(env["GITHUB_APP_CLIENT_ID"], env["GITHUB_APP_PRIVATE_KEY"])
        token = app.token(job.repo, {"contents": "write"})
        _clone(f"https://x-access-token:{token}@github.com/{job.repo}.git", repo)
        result = publish(job, built, repo, bundle)
    else:
        clone_url = env["FACTORY_CLONE_URL"]
        _clone(clone_url, repo)
        _forget(clone_url, repo, job.repo)
        harness = None
        if job.kind in AGENT_KINDS:
            model = load_workflow(repo / ".factory/workflow.yml").model
            harness = ClaudeCode.from_env(model=model, env=env)
        result = work(job, task, repo, out, harness)
        if result.bundle:
            s3.upload_file(str(out / "run.bundle"), bucket, f"{prefix}/run.bundle")
    s3.put_object(
        Bucket=bucket, Key=f"{prefix}/result.json", Body=result.model_dump_json().encode()
    )
    return result


def _clone(url: str, into: Path) -> None:
    done = subprocess.run(
        ["git", "clone", "--quiet", "--no-single-branch", url, str(into)],
        capture_output=True,
        text=True,
    )
    if done.returncode != 0:
        safe = done.stderr.replace(url, "<repository>")
        raise RuntimeError(f"git clone failed: {safe.strip()}")


def _forget(clone_url: str, repo: Path, name: str) -> None:
    """Drop the read token from git's config and the environment, then revoke it."""
    subprocess.run(
        ["git", "-C", str(repo), "remote", "set-url", "origin", f"https://github.com/{name}.git"],
        check=True,
    )
    os.environ.pop("FACTORY_CLONE_URL", None)
    if "x-access-token:" not in clone_url:
        return  # cloned without a token, as from a local mirror
    token = clone_url.split("x-access-token:", 1)[1].split("@", 1)[0]
    try:
        request(API, token, "DELETE", "installation/token")
    except GitHubError as e:
        raise RuntimeError(f"couldn't revoke the clone token: {e}") from e


def _get(s3: Any, bucket: str, key: str) -> bytes:
    return s3.get_object(Bucket=bucket, Key=key)["Body"].read()
