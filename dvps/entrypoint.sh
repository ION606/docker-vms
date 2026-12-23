#!/bin/sh
set -eu

if [ -z "${SSH_PUBLIC_KEY:-}" ] && [ -z "${SSH_PASSWORD_HASH:-}" ]; then
    echo 'SSH_PUBLIC_KEY or SSH_PASSWORD_HASH is required' >&2
    exit 1
fi

if [ -n "${SSH_PUBLIC_KEY:-}" ]; then
    install -d -m 0700 /root/.ssh
    printf '%s\n' "$SSH_PUBLIC_KEY" > /root/.ssh/authorized_keys
    chmod 0600 /root/.ssh/authorized_keys
fi

if [ -n "${SSH_PASSWORD_HASH:-}" ]; then
    # Hash in /etc/shadow format (e.g. $6$... sha512-crypt). Set it, then
    # enable password auth for root via a config fragment that overrides
    # the key-only defaults in 10-dvps.conf.
    usermod -p "$SSH_PASSWORD_HASH" root
    # 00- prefix so it sorts before 10-dvps.conf; sshd uses the first value it sees.
    printf '%s\n' \
        'PasswordAuthentication yes' \
        'KbdInteractiveAuthentication yes' \
        'PermitRootLogin yes' \
        > /etc/ssh/sshd_config.d/00-dvps-password.conf
fi

install -d -m 0755 /run/sshd
ssh-keygen -A
/usr/sbin/sshd -t

exec /usr/sbin/sshd -D -e
