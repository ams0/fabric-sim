ARG NODE_IMAGE=node:22-slim
ARG PYTHON_IMAGE=python:3.12-slim

# The UI bundle is architecture independent: build it once, natively, on the build host.
FROM --platform=$BUILDPLATFORM ${NODE_IMAGE} AS ui
WORKDIR /src/ui
COPY ui/package.json ui/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY ui/ ./
RUN npm run build

FROM ${PYTHON_IMAGE}
LABEL org.opencontainers.image.title="fabric-sim" \
      org.opencontainers.image.description="Simulated SONiC switches, SRX firewalls and GPU nodes with web UI" \
      org.opencontainers.image.source="https://github.com/ams0/fabric-sim"
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 FABRIC_SIM_TOPOLOGIES=/app/topologies \
    FABRIC_SIM_DOCS=/app/docs \
    FABRIC_SIM_HOST=0.0.0.0
WORKDIR /app
COPY pyproject.toml README.md ./
COPY fabricsim ./fabricsim
COPY --from=ui /src/fabricsim/ui_dist ./fabricsim/ui_dist
RUN pip install --no-cache-dir . && useradd --create-home --uid 10001 sim
COPY topologies ./topologies
COPY examples ./examples
COPY docs ./docs
USER sim
# 8080 = UI + control API; 9001-9300 = per-device HTTP APIs; 8300-8399 = SRX NETCONF/SSH;
# 50050-50199 = SONiC gNMI; 2200-2399 = device CLIs over SSH (as set in the topology)
EXPOSE 8080 9001-9300 8300-8399 50050-50199 2200-2399
HEALTHCHECK --interval=15s --timeout=3s --start-period=10s \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/sim/status', timeout=2)"
ENTRYPOINT ["fabric-sim"]
# `docker run IMAGE`, `... IMAGE serve evpn-vxlan` and `... IMAGE --port 8080` all serve on 0.0.0.0
CMD ["serve", "default"]
