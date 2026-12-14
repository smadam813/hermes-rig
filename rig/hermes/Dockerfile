# The rig's Hermes image: the pinned Hermes image plus the GitHub CLI (gh), so a worker can
# reach GitHub. Entrypoint and user are the base image's (root, then the entrypoint drops to
# hermes). Keep the FROM reference the same as x-hermes-image in compose.yaml.
FROM nousresearch/hermes-agent:v1.0.3@sha256:a573bcc2879965f535d2f4be4dae7165df041f162872afde5ad5d87064682761

ARG GH_VERSION=2.107.0
# The current signing key of GitHub's apt repository for gh (the older key expired 2026-09-05).
ARG GH_KEY_FINGERPRINT=7F38BBB59D064DBCB3D84D725612B36462313325

# GitHub's install steps for Debian (https://github.com/cli/cli/blob/trunk/docs/install_linux.md),
# plus a check that the downloaded keyring holds the expected key before apt trusts it.
RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates curl gpg \
 && mkdir -p -m 755 /etc/apt/keyrings \
 && curl -fsSL https://cli.github.com/packages/githubcli-archive-keyring.gpg -o /etc/apt/keyrings/githubcli-archive-keyring.gpg \
 && gpg --show-keys --with-colons /etc/apt/keyrings/githubcli-archive-keyring.gpg | grep -q "^fpr:::::::::${GH_KEY_FINGERPRINT}:" \
 && chmod go+r /etc/apt/keyrings/githubcli-archive-keyring.gpg \
 && echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/githubcli-archive-keyring.gpg] https://cli.github.com/packages stable main" > /etc/apt/sources.list.d/github-cli.list \
 && apt-get update \
 && apt-get install -y --no-install-recommends "gh=${GH_VERSION}" \
 && rm -rf /var/lib/apt/lists/*

# git asks gh for github.com credentials, for any user and any HOME.
RUN git config --system credential.https://github.com.helper "" \
 && git config --system --add credential.https://github.com.helper "!gh auth git-credential"

# Per-repository toolchains (docs: rig/hermes/toolchains/README.md). Every *.sh in the folder runs
# here as root, in name order; each installs only under /opt/toolchains/<owner>-<name>/. A copy of each
# script that ran is kept as /opt/toolchains/<owner>-<name>.sh, so the image can be compared with the folder.
COPY toolchains/ /tmp/toolchains/
RUN set -eu; mkdir -p /opt/toolchains; \
    for f in /tmp/toolchains/*.sh; do [ -e "$f" ] || continue; echo "toolchain: ${f##*/}"; sh "$f"; cp "$f" /opt/toolchains/; done; \
    chmod -R a+rX /opt/toolchains; rm -rf /tmp/toolchains

# At every start, write GH_TOKEN as gh's login into GH_CONFIG_DIR (a tmpfs), because Hermes strips
# GH_TOKEN from worker terminals (docs/rig-findings.md, finding 12).
COPY --chmod=755 03-gh-config /etc/cont-init.d/03-gh-config
