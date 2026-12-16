# Sandbox image for ci-medic runs. Dependencies are baked in at build time:
# the agent runs with --network none and cannot install anything.
FROM python:3.12-slim

RUN apt-get update \
 && apt-get install -y --no-install-recommends git ripgrep patch procps \
 && rm -rf /var/lib/apt/lists/*

RUN pip install --no-cache-dir "pytest==8.*"

RUN useradd --uid 1000 --create-home --shell /bin/bash agent \
 && mkdir /workspace && chown agent:agent /workspace

ENV HOME=/tmp \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_INPUT=1 \
    PYTEST_ADDOPTS="-p no:cacheprovider"

USER agent
WORKDIR /workspace
COPY reaper.py /usr/local/bin/reaper.py
CMD ["python", "-u", "/usr/local/bin/reaper.py"]
