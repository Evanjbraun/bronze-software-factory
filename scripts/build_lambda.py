"""Build the Lambda package, for the dispatcher and the transcript relay: the factory and its
dependencies for Linux.

    uv run python scripts/build_lambda.py    # writes dist/lambda.zip

boto3 isn't included: the Lambda Python runtime provides it.
"""

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PYTHON = "3.13"  # must match the function's runtime in deploy/aws


def main() -> int:
    out = ROOT / "dist" / "lambda.zip"
    with tempfile.TemporaryDirectory() as tmp:
        wheels, target = Path(tmp) / "wheels", Path(tmp) / "package"
        subprocess.run(
            ["uv", "build", "--quiet", "--wheel", "-o", str(wheels), str(ROOT)], check=True
        )
        [wheel] = wheels.glob("*.whl")
        # Linux wheels only: the dependencies with compiled parts must match Lambda's runtime.
        subprocess.run(
            [
                "uv",
                "pip",
                "install",
                "--quiet",
                "--target",
                str(target),
                "--python-platform",
                "x86_64-manylinux2014",
                "--python-version",
                PYTHON,
                "--only-binary",
                ":all:",
                str(wheel),
            ],
            check=True,
        )
        out.parent.mkdir(exist_ok=True)
        shutil.make_archive(str(out.with_suffix("")), "zip", target)
    print(f"wrote {out.relative_to(ROOT)} ({out.stat().st_size // 1024} KiB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
