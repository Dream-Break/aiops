ARG UBUNTU_IMAGE=ubuntu:24.04
FROM ${UBUNTU_IMAGE}

ENV DEBIAN_FRONTEND=noninteractive

RUN apt-get update && \
    apt-get install -y --no-install-recommends \
        openssh-server \
        iproute2 \
        procps \
        curl \
        ca-certificates \
        sudo && \
    rm -rf /var/lib/apt/lists/* && \
    mkdir -p /run/sshd

COPY entrypoint.sh /usr/local/bin/sandbox-entrypoint.sh
RUN sed -i 's/\r$//' /usr/local/bin/sandbox-entrypoint.sh && \
    chmod +x /usr/local/bin/sandbox-entrypoint.sh

# Configure sshd cleanly for internal demo target access
RUN sed -i 's/^#\?PermitRootLogin.*/PermitRootLogin no/' /etc/ssh/sshd_config && \
    sed -i 's/^#\?PasswordAuthentication.*/PasswordAuthentication yes/' /etc/ssh/sshd_config && \
    sed -i 's/^#\?PubkeyAuthentication.*/PubkeyAuthentication yes/' /etc/ssh/sshd_config && \
    sed -i 's/^#\?UseDNS.*/UseDNS no/' /etc/ssh/sshd_config

EXPOSE 22

HEALTHCHECK --interval=10s --timeout=3s --retries=5 \
    CMD ss -tln | grep -q ':22 ' || exit 1

ENTRYPOINT ["/usr/local/bin/sandbox-entrypoint.sh"]
