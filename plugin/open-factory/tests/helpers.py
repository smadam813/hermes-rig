"""Shared test helpers: small factory trees on disk and the example factories."""
import os
import tempfile
from pathlib import Path

MINIMAL_FACTORY = (
    'schemaVersion: "0.1"\n'
    "name: demo\n"
    "repositories:\n"
    "  - owner: acme\n"
    "    name: app\n"
    "workerDefaults:\n"
    "  model: m1\n"
)

MINIMAL_FOREMAN = "---\nworkerRole: foreman\n---\nYou are the foreman.\n"

EXAMPLES = Path(os.environ.get("FACTORY_EXAMPLES", "/factories/examples-0.1"))
EXAMPLES_V1ALPHA1 = Path(os.environ.get("FACTORY_EXAMPLES_V1ALPHA1", "/factories/examples"))


def make_tree(tmp: Path, files: dict[str, str | None] | None = None) -> Path:
    """Write a minimal valid factory in a fresh folder under tmp, then overlay files.

    A value of None deletes that file.
    """
    root = Path(tempfile.mkdtemp(dir=tmp))
    base = {"factory.yaml": MINIMAL_FACTORY, "workers/foreman/worker.md": MINIMAL_FOREMAN}
    for rel, text in {**base, **(files or {})}.items():
        path = root / rel
        if text is None:
            if path.exists():
                path.unlink()
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="")
    return root


def example_dirs(base: Path | None = None) -> list[Path]:
    base = base or EXAMPLES
    return sorted(d for d in base.iterdir() if (d / "factory.yaml").is_file())


class TmpDirMixin:
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()


def run_cli(argv: list[str], settings_text: str = "model_map:\n  default: local-model\n") -> tuple[int, str, str]:
    """Run `hermes factory <argv>` without Hermes; settings come from a temporary OPEN_FACTORY_HOME."""
    import contextlib
    import io

    import cli

    out, err = io.StringIO(), io.StringIO()
    with tempfile.TemporaryDirectory() as home:
        Path(home, "settings.yaml").write_text(settings_text, encoding="utf-8")
        old = os.environ.get("OPEN_FACTORY_HOME")
        os.environ["OPEN_FACTORY_HOME"] = home
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                try:
                    code = cli.main(argv)
                except SystemExit as exc:
                    code = exc.code if isinstance(exc.code, int) else 1
        finally:
            if old is None:
                os.environ.pop("OPEN_FACTORY_HOME", None)
            else:
                os.environ["OPEN_FACTORY_HOME"] = old
    return code, out.getvalue(), err.getvalue()
