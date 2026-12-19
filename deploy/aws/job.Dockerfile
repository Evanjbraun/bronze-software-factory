# The factory's job image: the factory, git, Python with uv, Node, and Claude Code.
# A repository whose checks need other tools builds its own image FROM this one.
# Build from the repository root: docker build -f deploy/aws/job.Dockerfile .
FROM python:3.13-slim-bookworm

ARG CLAUDE_CODE_VERSION=latest
RUN apt-get update \
 && apt-get install -y --no-install-recommends git ca-certificates nodejs npm \
 && npm install -g "@anthropic-ai/claude-code@${CLAUDE_CODE_VERSION}" \
 && rm -rf /var/lib/apt/lists/* /root/.npm

COPY --from=ghcr.io/astral-sh/uv:0.10.9 /uv /uvx /usr/local/bin/

ENV UV_PROJECT_ENVIRONMENT=/opt/factory/.venv UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy
WORKDIR /opt/factory
COPY pyproject.toml uv.lock README.md LICENSE NOTICE ./
COPY factory ./factory
RUN uv sync --frozen --no-dev --extra aws --no-editable
ENV PATH="/opt/factory/.venv/bin:${PATH}"

# Jobs run as an ordinary user in their own folder.
RUN useradd --create-home --uid 10001 worker && mkdir /work && chown worker /work
USER worker
WORKDIR /work
ENV FACTORY_WORKDIR=/work
ENTRYPOINT ["factory", "aws", "job"]
