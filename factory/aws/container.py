"""The job container's entry point: read the job from S3, do it, and write the result back.

Work jobs clone with a read-only token and revoke it before anything else runs, so the model
and the code it writes never hold a usable GitHub credential. Publish jobs run no
model-written code; they sign in as the factory's GitHub App to push. An agent's transcript
goes to the job's folder as it grows; the relay copies it into the feed.
"""

import os
import subprocess
from collections.abc import Mapping
from contextlib import nullcontext
from pathlib import Path
from typing import Any

from factory import git
from factory.github.client import API, GitHubApp, GitHubError, request
from factory.harness import ClaudeCode
from factory.jobs import AGENT_KINDS, Job, JobResult, publish, work
from factory.model import Task
from factory.transcript import LiveTranscript
from factory.workflow import load_workflow

# git asks this helper for credentials and it answers from the environment, so a token never
# appears in a URL, on a command line, or in git's config.
HELPER = (
    '!f() { test "$1" = get && '
    'printf "username=x-access-token\\npassword=%s\\n" "$FACTORY_GIT_TOKEN"; }; f'
)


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
        os.environ["FACTORY_GIT_TOKEN"] = app.token(job.repo, {"contents": "write"})
        _clone(_origin(env, job.repo), repo)
        git.git(repo, "config", "--local", "--add", "credential.helper", "")  # for the push
        git.git(repo, "config", "--local", "--add", "credential.helper", HELPER)
        result = publish(job, built, repo, bundle)
    else:
        token = env.get("FACTORY_CLONE_TOKEN", "")
        os.environ["FACTORY_GIT_TOKEN"] = token
        _clone(_origin(env, job.repo), repo)
        _forget(token)
        harness, live = None, None
        if job.kind in AGENT_KINDS:
            model = load_workflow(repo / ".factory/workflow.yml").model

            def put(key: str, body: bytes) -> None:
                s3.put_object(Bucket=bucket, Key=f"{prefix}/{key}", Body=body)

            live = LiveTranscript(put)
            harness = ClaudeCode.from_env(model=model, env=env, on_line=live.add)
        with live or nullcontext():  # the whole transcript is written before the result
            result = work(job, task, repo, out, harness)
        if result.bundle:
            s3.upload_file(str(out / "run.bundle"), bucket, f"{prefix}/run.bundle")
    s3.put_object(
        Bucket=bucket, Key=f"{prefix}/result.json", Body=result.model_dump_json().encode()
    )
    return result


def _origin(env: Mapping[str, str], repo: str) -> str:
    """GitHub, or a credential-free mirror such as a local path in tests."""
    return env.get("FACTORY_CLONE_URL") or f"https://github.com/{repo}.git"


def _clone(url: str, into: Path) -> None:
    done = subprocess.run(
        [
            "git",
            "-c",
            "credential.helper=",  # ignore other helpers, such as a desktop credential manager
            "-c",
            f"credential.helper={HELPER}",
            "clone",
            "--quiet",
            "--no-single-branch",
            url,
            str(into),
        ],
        capture_output=True,
        text=True,
    )
    if done.returncode != 0:
        raise RuntimeError(f"git clone of {url} failed: {done.stderr.strip()}")


def _forget(token: str) -> None:
    """Drop the read token from the environment, then revoke it."""
    os.environ.pop("FACTORY_GIT_TOKEN", None)
    os.environ.pop("FACTORY_CLONE_TOKEN", None)
    if not token:
        return  # cloned without one, as from a local mirror
    try:
        request(API, token, "DELETE", "installation/token")
    except GitHubError as e:
        raise RuntimeError(f"couldn't revoke the clone token: {e}") from e


def _get(s3: Any, bucket: str, key: str) -> bytes:
    return s3.get_object(Bucket=bucket, Key=key)["Body"].read()
