import shutil
import unittest
from pathlib import Path

from ruamel.yaml import YAML

from helpers import TEMPLATE, TmpDirMixin
from validate import validate_path

SETTINGS = {"model_map": {"default": "m"}}
GUIDE_HEADINGS = ["## What this repository is", "## Setup", "## Checks you must run",
                  "## Checks you must not try", "## Conventions", "## Pull requests"]


def errors(v):
    return [f for f in v.findings if f.severity == "error"]


def add_stage(root: Path, point: str) -> None:
    """Apply the extra-stage recipe: stage `docs` for worker `docs-keeper`, "before-review" or "after-review"."""
    (root / "workers/docs-keeper").mkdir(parents=True)
    (root / "workers/docs-keeper/worker.md").write_text("---\ndescription: Keeps the docs in step.\n---\nYou keep the docs in step.\n")
    yaml = YAML()
    data = yaml.load(root / "factory.yaml")
    stages = data["blueprint"]["stages"]
    stages["docs"] = {"worker": "docs-keeper", "inputs": "The diff.\n", "outputs": "Docs changes.\n",
                      "prompt": "Update the docs for this change and commit.\n",
                      "to": "review" if point == "before-review" else "handoff"}
    if point == "before-review":
        stages["implement"]["to"] = "docs"
    else:
        for edge in stages["review"]["to"]:
            if edge["stage"] == "handoff":
                edge["stage"] = "docs"
    yaml.dump(data, root / "factory.yaml")


class BaseTemplate(TmpDirMixin, unittest.TestCase):
    def test_validates_with_no_refusals(self):
        v = validate_path(TEMPLATE, settings=SETTINGS)
        self.assertEqual(errors(v), [])

    def test_shape(self):
        bp = validate_path(TEMPLATE, settings=SETTINGS).blueprint
        self.assertEqual(bp.worker, "foreman")
        self.assertEqual([e.to for e in bp.start], ["plan"])
        self.assertEqual({n: s.worker for n, s in bp.stages.items()},
                         {"plan": "foreman", "implement": "implementer", "review": "reviewer", "handoff": "foreman"})
        self.assertEqual([e.to for e in bp.stages["plan"].edges], ["end", "implement"])
        self.assertEqual([(e.to, e.when) for e in bp.stages["implement"].edges], [("review", None)])
        self.assertEqual([e.to for e in bp.stages["review"].edges], ["implement", "handoff"])
        self.assertEqual([(e.to, e.when) for e in bp.stages["handoff"].edges], [("end", None)])
        gates = bp.stages["plan"].gates
        self.assertEqual([g.name for g in gates], ["scope"])
        self.assertTrue(gates[0].when)
        self.assertEqual([len(s.gates) for n, s in bp.stages.items() if n != "plan"], [0, 0, 0])

    def test_uses_nothing_unenforced(self):
        text = (TEMPLATE / "factory.yaml").read_text()
        for key in ("runner", "secrets", "networkPolicy", "mcpServers", "integrations"):
            self.assertNotIn(key, text)
        for folder in ("automations", "scorers", "runners"):
            self.assertFalse((TEMPLATE / folder).exists())
        self.assertIn("owner: OWNER", text); self.assertIn("name: NAME", text)

    def test_repo_guide_skeleton(self):
        v = validate_path(TEMPLATE, settings=SETTINGS)
        self.assertEqual(v.tree.shared_skills, ["repo-guide"])
        guide = (TEMPLATE / "skills/repo-guide/SKILL.md").read_text()
        self.assertEqual([l for l in guide.splitlines() if l.startswith("## ")], GUIDE_HEADINGS)

    def test_extra_stage_at_each_point_validates(self):
        for point, before, after in (("before-review", "implement", "review"), ("after-review", "review", "handoff")):
            root = self.tmp / point
            shutil.copytree(TEMPLATE, root)
            add_stage(root, point)
            v = validate_path(root, settings=SETTINGS)
            self.assertEqual(errors(v), [], point)
            self.assertIn("docs", [e.to for e in v.blueprint.stages[before].edges], point)
            self.assertEqual([(e.to, e.when) for e in v.blueprint.stages["docs"].edges], [(after, None)], point)
