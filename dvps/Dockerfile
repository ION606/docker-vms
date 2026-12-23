FROM debian:trixie-slim

ENV DEBIAN_FRONTEND=noninteractive

# The package generates SSH host keys at install time. Delete them so they are
# not shared by every instance; entrypoint.sh creates unique ones.
RUN apt-get update && apt-get install -y --no-install-recommends \
    openssh-server sudo bash-completion ca-certificates curl wget \
    iproute2 iputils-ping dnsutils procps less nano locales \
    && rm -rf /var/lib/apt/lists/* /etc/ssh/ssh_host_* \
    && { localedef -i en_US -c -f UTF-8 en_US.UTF-8 || true; }

COPY sshd-dvps.conf /etc/ssh/sshd_config.d/10-dvps.conf
COPY entrypoint.sh /entrypoint.sh
RUN chmod 0644 /etc/ssh/sshd_config.d/10-dvps.conf && chmod 0755 /entrypoint.sh

EXPOSE 22
ENTRYPOINT ["/entrypoint.sh"]
