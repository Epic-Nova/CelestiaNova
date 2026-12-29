ARG CELESTIA_RUNTIME_IMAGE=ubuntu:24.04
FROM ${CELESTIA_RUNTIME_IMAGE}
RUN apt-get update && apt-get install -y --no-install-recommends python3 postgresql-client ca-certificates \
    && rm -rf /var/lib/apt/lists/*
COPY --from=mesh_lease mesh_lease.py /opt/mesh_lease.py
USER 10001:10001
ENTRYPOINT ["python3", "-IB", "/opt/mesh_lease.py", "/etc/voter/mesh-lease.json"]
