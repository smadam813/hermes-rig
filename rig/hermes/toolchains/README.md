# Per-repository toolchains

Some repositories need tools the Hermes image does not carry (a compiler, a language runtime, a
test runner). This folder holds one install script per repository. At image build, the Dockerfile
runs every `*.sh` here as root, in name order, keeps a copy of each as
`/opt/toolchains/<owner>-<name>.sh` (so `/generate-factory` can tell whether the image already has
a script as it is now), then makes `/opt/toolchains` world-readable.

## Naming

One script per repository, named `<owner>-<name>.sh`: lower case, with every character outside
`a-z0-9._-` replaced by `-`. The repository `Acme/My.Repo` gets `acme-my.repo.sh`.

## Rules for a script

- POSIX `sh`, starting with `set -eu`, then the comment `# Toolchain for <owner/name>`, naming
  the repository exactly (two repositories can share a file name: `a-b/c` and `a/b-c`).
- Pin versions. Check a checksum or signature for every download when upstream publishes one.
- Install only under `/opt/toolchains/<owner>-<name>/` (tools in its `bin/`). A factory's commands
  put that `bin/` on `PATH` themselves, per command.
- Never touch the image's Node or Python, and never change the default `PATH`.
- Never fetch or run the repository's own code at build time.

## Who writes them

`/generate-factory` writes these scripts for the repositories it sets up. Edit one by hand only
to fix it.

## Removing one

Delete the file, then run `docker compose up -d --build`. The rebuilt image no longer has that
toolchain.
