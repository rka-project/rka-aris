# The RKA gate: standard-library Python, no packages installed, runs as a non-root user.
# Built by `bin/workbench build` with workbench/gate as build context.
FROM python:3.12-slim

RUN useradd --system --uid 10001 --no-create-home gate \
 && mkdir -p /var/log/gate && chown gate /var/log/gate
COPY gate.py routes.json /app/
RUN chmod 0444 /app/gate.py /app/routes.json

USER gate
ENV PYTHONUNBUFFERED=1
EXPOSE 9712 9741
HEALTHCHECK --interval=10s --timeout=3s --retries=3 \
  CMD ["python3", "-c", "import socket; socket.create_connection(('127.0.0.1', 9712), 2).close()"]
ENTRYPOINT ["python3", "/app/gate.py"]
