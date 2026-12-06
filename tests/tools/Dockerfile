# Disposable image that checks the benchmark modules against real, pinned tools.
FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016
# The server packages (extended profile): no PostgreSQL cluster is created at install time. wrk was rebuilt as +b1 on both architectures.
RUN mkdir -p /etc/postgresql-common/createcluster.d && echo 'create_main_cluster = false' > /etc/postgresql-common/createcluster.d/ovb.conf \
 && apt-get update && apt-get install -y --no-install-recommends nginx-light=1.26.3-3+deb13u12 wrk=4.1.0-4+b1 postgresql-17=17.12-0+deb13u1 \
    postgresql-client-17=17.12-0+deb13u1 redis-server=5:8.0.2-3+deb13u3 redis-tools=5:8.0.2-3+deb13u3 && rm -rf /var/lib/apt/lists/*
# sysbench was binary-rebuilt on arm64 only, so its version differs by architecture.
RUN if [ "$(dpkg --print-architecture)" = arm64 ]; then sysbench=1.0.20+ds-7+b1; else sysbench=1.0.20+ds-7; fi && apt-get update && apt-get install -y --no-install-recommends fio=3.39-1 sysbench=$sysbench iperf3=3.18-2+deb13u2 tinymembench=0.4+git20231218+ds-2+b1 openssl && rm -rf /var/lib/apt/lists/*
RUN useradd --uid 10001 --create-home bench
USER 10001
WORKDIR /home/bench
COPY --chown=10001 client/ client/
