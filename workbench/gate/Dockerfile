# The RKA gate: standard-library Python plus the two text extractors the bridge
# used (pdftotext from poppler-utils, pypdf as fallback), so that the gate, not
# the agent, turns a full text into the text quotes are checked against.
# Runs as a non-root user. Built by `bin/workbench build` with workbench/ as build
# context: the gate imports the bridge's literature rule and queue verdict
# (rka_aris_bridge/literature.py, queue.py) rather than keeping a second copy.
FROM python:3.12-slim

RUN apt-get update \
 && apt-get install -y --no-install-recommends poppler-utils \
 && rm -rf /var/lib/apt/lists/* \
 && pip install --no-cache-dir pypdf==7.4.0 \
 && useradd --system --uid 10001 --no-create-home gate \
 && mkdir -p /var/log/gate /var/lib/gate && chown gate /var/log/gate /var/lib/gate
COPY gate/gate.py gate/rules.py gate/store.py gate/fulltext.py gate/routes.json /app/gate/
COPY rka_aris_bridge/__init__.py rka_aris_bridge/client.py rka_aris_bridge/literature.py rka_aris_bridge/queue.py \
     /app/rka_aris_bridge/
RUN chmod -R a-w /app && chmod -R a+rX /app

USER gate
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
EXPOSE 9712 9741
HEALTHCHECK --interval=10s --timeout=3s --retries=3 \
  CMD ["python3", "-c", "import os, socket; p = 9712 if 'agent' in os.environ.get('GATE_LISTENERS', 'agent') else 9741; socket.create_connection(('127.0.0.1', p), 2).close()"]
ENTRYPOINT ["python3", "/app/gate/gate.py"]
