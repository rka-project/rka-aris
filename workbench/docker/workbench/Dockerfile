# Research workbench: Claude Code + Codex + ARIS + RKA bridge + writing skills,
# on top of the RKA Core image so `rka mcp` is available in the same container.
#
# Built by `bin/workbench build` with the repository root as build context.
# ARIS is this repository's own checkout; everything else third-party is pinned
# to a reviewed commit (bump an ARG to update it).

ARG RKA_IMAGE=rka-core:3.1.0-d095205

# This repository without the workbench directory, which is not part of ARIS.
FROM ${RKA_IMAGE} AS aris-src
USER root
COPY . /aris
RUN rm -rf /aris/workbench

FROM ${RKA_IMAGE}

ARG NODE_MAJOR=22
ARG CLAUDE_CODE_VERSION=2.1.296
ARG CODEX_VERSION=0.177.1
# fu-research-suite: the lab's own review and authoring suite. Pinned at the head of
# rka-project/fu-research-suite#10 (1.4.0 plus the JAE venue profile); move to main once merged.
ARG FRS_COMMIT=4ccf545b24631ac71e056da9aeb35651bdb23542
ARG KDENSE_COMMIT=06ce43d
ARG EDWINHU_COMMIT=f5db845
ARG WITH_LATEX=1
ARG USER_UID=1000

USER root
ENV DEBIAN_FRONTEND=noninteractive

# System tools; LaTeX for ARIS /paper-compile unless WITH_LATEX=0.
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      git curl ca-certificates less vim-tiny jq ripgrep procps tini \
      xz-utils build-essential poppler-utils tesseract-ocr tesseract-ocr-eng \
 && if [ "$WITH_LATEX" = "1" ]; then \
      apt-get install -y --no-install-recommends \
        texlive-latex-recommended texlive-latex-extra texlive-fonts-recommended \
        texlive-bibtex-extra texlive-science latexmk biber; \
    fi \
 && rm -rf /var/lib/apt/lists/*

# Node: Claude Code needs >= 22; Debian ships 20. Official release tarball,
# checked against the release's SHASUMS256.txt.
RUN set -eu; \
    arch="$(dpkg --print-architecture)"; case "$arch" in amd64) arch=x64 ;; arm64) arch=arm64 ;; esac; \
    base="https://nodejs.org/dist/latest-v${NODE_MAJOR}.x"; \
    curl -fsSLO "$base/SHASUMS256.txt"; \
    file="$(grep -o "node-v[0-9.]*-linux-${arch}.tar.xz" SHASUMS256.txt | head -1)"; \
    curl -fsSLO "$base/$file"; \
    grep " $file\$" SHASUMS256.txt | sha256sum -c -; \
    tar -xJf "$file" -C /usr/local --strip-components=1 --no-same-owner; \
    rm -f "$file" SHASUMS256.txt; \
    node --version

# Agents.
RUN npm install -g "@anthropic-ai/claude-code@${CLAUDE_CODE_VERSION}" "@openai/codex@${CODEX_VERSION}" \
 && npm cache clean --force

# Research Python environment, separate from RKA's own /app/.venv.
RUN python3 -m venv /opt/research/.venv \
 && /opt/research/.venv/bin/pip install --no-cache-dir uv \
 && /opt/research/.venv/bin/uv pip install --python /opt/research/.venv/bin/python --no-cache \
      numpy pandas scipy statsmodels linearmodels pingouin scikit-learn \
      matplotlib seaborn plotly pyarrow openpyxl requests wrds jupyterlab pypdf \
 && /opt/research/.venv/bin/uv pip freeze --python /opt/research/.venv/bin/python > /opt/research/requirements.lock

# ARIS: this repository.
COPY --from=aris-src /aris /opt/aris

# Third-party sources, pinned. From Edwin Hu's workflows only the writing skills
# are extracted (see extract_edwinhu_writing.sh); nothing else of that repo ships.
COPY workbench/docker/workbench/extract_edwinhu_writing.sh /tmp/extract_edwinhu_writing.sh
RUN git clone -q https://github.com/rka-project/fu-research-suite.git /opt/fu-research-suite-src \
 && git -C /opt/fu-research-suite-src checkout -q "${FRS_COMMIT}" \
 && ln -s /opt/fu-research-suite-src/fu-research-suite /opt/fu-research-suite \
 && git clone -q https://github.com/k-dense-ai/scientific-agent-skills.git /tmp/kdense \
 && git -C /tmp/kdense checkout -q "${KDENSE_COMMIT}" \
 && mkdir -p /opt/skills/kdense \
 && for s in statistical-analysis statistical-power statsmodels scientific-visualization \
             citation-management database-lookup hypothesis-generation peer-review; do \
      cp -R "/tmp/kdense/skills/$s" "/opt/skills/kdense/$s"; \
      # drop tool pre-grants so normal permission prompts apply
      sed -i '1,/^---$/{/^allowed-tools:/d}' "/opt/skills/kdense/$s/SKILL.md"; \
    done \
 && cp /tmp/kdense/LICENSE.md /opt/skills/kdense/LICENSE.md \
 && rm -rf /tmp/kdense \
 && git clone -q https://github.com/edwinhu/workflows.git /tmp/edwinhu \
 && git -C /tmp/edwinhu checkout -q "${EDWINHU_COMMIT}" \
 && sh /tmp/extract_edwinhu_writing.sh /tmp/edwinhu /opt/edwinhu-writing \
 && rm -rf /tmp/edwinhu /opt/edwinhu-writing/scripts/__pycache__ /opt/edwinhu-writing/scripts/lib/__pycache__

# The bridge and the research-writing skill from this repository.
COPY workbench/rka_aris_bridge /opt/rka-aris-bridge/rka_aris_bridge
COPY workbench/shim /opt/rka-aris-bridge/shim
COPY workbench/skills /opt/rka-aris-bridge/skills
COPY workbench/scripts /opt/rka-aris-bridge/scripts
COPY workbench/templates /opt/rka-aris-bridge/templates
COPY workbench/docker/workbench/entrypoint.sh /usr/local/bin/workbench-init
COPY workbench/docker/workbench/rka-aris /usr/local/bin/rka-aris
COPY workbench/docker/workbench/rka-aris-hook /usr/local/bin/rka-aris-hook
# The managed Claude Code policy and its Bash hook (wait loops, Codex jobs): root-owned,
# so the agent (running as `researcher`) can neither edit nor disable it. RKA's rules
# are not here: the RKA gate enforces them on the requests that reach RKA.
COPY workbench/docker/workbench/managed-settings.json /etc/claude-code/managed-settings.json
COPY workbench/docker/workbench/CLAUDE.md /etc/claude-code/CLAUDE.md
RUN chmod 0755 /usr/local/bin/workbench-init /usr/local/bin/rka-aris /usr/local/bin/rka-aris-hook \
      /opt/rka-aris-bridge/shim/research_wiki.py \
 && chmod 0644 /etc/claude-code/managed-settings.json \
 && chmod -R a+rX /opt

RUN useradd --create-home --uid "${USER_UID}" --shell /bin/bash researcher \
 && mkdir -p /work /opt/local-skills && chown researcher:researcher /work

USER researcher
WORKDIR /work
ENV PATH=/opt/research/.venv/bin:/app/.venv/bin:/usr/local/bin:/usr/bin:/bin \
    RKA_API_URL=http://gate:9712 \
    ARIS_REPO=/opt/aris \
    EDITOR=vi

ENTRYPOINT ["tini", "--", "workbench-init"]
CMD ["bash", "-l"]
