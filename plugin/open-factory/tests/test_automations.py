import shlex
import unittest

import automations
from board import BoardError
from helpers import FIRE_SETTINGS, FakeBoard, TmpDirMixin, apply_tree, fire_automation, fire_files, make_tree
from loader import load_tree


def automation(*triggers: str, enabled: bool = True, body: str = "Do the thing.\n") -> str:
    head = "---\n" + ("" if enabled else "enabled: false\n") + "triggers:\n" + "".join(f"  - {t}\n" for t in triggers)
    return head + "---\n" + body


def cron(expr: str, name: str | None = None) -> str:
    named = f"name: '{name}', " if name else ""
    return f"{{provider: schedule, event: cron_fired, schedule: {{{named}cron: '{expr}'}}}}"


GITHUB = "{provider: github, event: pull_request_opened}"


class Automations(TmpDirMixin, unittest.TestCase):
    def tree(self, files: dict[str, str]):
        return load_tree(make_tree(self.tmp, {f"automations/{k}/automation.md": v for k, v in files.items()}))[0]

    def test_hermes_schedule(self):
        for given, want in [("0 9 * * 1", "0 9 * * 1"), ("  */5   * * * *  ", "*/5 * * * *"),
                            ("@hourly", "0 * * * *"), ("@daily", "0 0 * * *"), ("@midnight", "0 0 * * *"),
                            ("@weekly", "0 0 * * 0"), ("@monthly", "0 0 1 * *"), ("@yearly", "0 0 1 1 *"),
                            ("@annually", "0 0 1 1 *"), ("@every 2h", "every 2h"), ("@every 45m", "every 45m"),
                            ("@every 1d", "every 1d"), ("@every 90s", None), ("@every 1h30m", None),
                            ("@every 0h", None), ("@reboot", None), ("0 9 * *", None)]:
            self.assertEqual(automations.hermes_schedule(given), want, given)

    def test_plan_names_jobs_by_factory_automation_and_schedule(self):
        tree = self.tree({
            "nightly": automation(cron("0 2 * * *", "main"), cron("@daily")),
            "GitHub PR labeled": automation(GITHUB, cron("0 9 * * 1", "Sweep 1")),
        })
        jobs, findings = automations.plan(tree, "demo")
        self.assertEqual([(j.name, j.automation, j.schedule, j.script) for j in jobs], [
            ("of-demo.github-pr-labeled.sweep-1", "GitHub PR labeled", "0 9 * * 1", "of-demo.github-pr-labeled.sh"),
            ("of-demo.nightly", "nightly", "0 0 * * *", "of-demo.nightly.sh"),
            ("of-demo.nightly.main", "nightly", "0 2 * * *", "of-demo.nightly.sh")])
        self.assertEqual(findings, [])

    def test_plan_skips_disabled_empty_and_inexpressible(self):
        tree = self.tree({
            "off": automation(cron("@hourly"), cron("@daily"), enabled=False),
            "blank": automation(cron("@hourly"), cron("@daily"), body="  \n"),
            "fast": automation(cron("@every 90s")),
            "ok": automation(cron("@hourly")),
        })
        jobs, findings = automations.plan(tree, "demo")
        self.assertEqual([j.name for j in jobs], ["of-demo.ok"])
        self.assertEqual(sorted(f.code for f in findings),
                         ["I_AUTOMATION_DISABLED", "W_NOT_ENFORCED", "W_NOT_ENFORCED"])
        by_automation = {f.message.split("'")[1]: f for f in findings}
        self.assertEqual(set(by_automation), {"off", "blank", "fast"})
        self.assertEqual(by_automation["off"].message,
                         "Automation 'off' is disabled (enabled: false): no job is scheduled.")
        self.assertIn("has no body", by_automation["blank"].message)
        self.assertEqual(by_automation["fast"].message,
                         "Automation 'fast' schedule '@every 90s' cannot be expressed as a Hermes cron job: "
                         "no job is scheduled for it.")
        self.assertEqual(by_automation["fast"].path, "automations/fast/automation.md")

    def test_plan_refuses_clashing_job_names(self):
        tree = self.tree({"Night Run": automation(cron("@hourly")), "night-run": automation(cron("@daily"))})
        jobs, findings = automations.plan(tree, "demo")
        self.assertEqual([(j.name, j.automation) for j in jobs], [("of-demo.night-run", "Night Run")])
        self.assertEqual([f.code for f in findings], ["E_SCHEDULE_JOB_NAME"])
        self.assertIn("of-demo.night-run", findings[0].message)
        self.assertIn("Night Run", findings[0].message)

    def test_plan_refuses_a_second_automation_that_shares_a_script(self):
        tree = self.tree({"Night Run": automation(cron("@hourly", "a")), "night-run": automation(cron("@daily", "b"))})
        jobs, findings = automations.plan(tree, "demo")
        self.assertEqual([(j.name, j.automation) for j in jobs], [("of-demo.night-run.a", "Night Run")])
        self.assertEqual([f.code for f in findings], ["E_SCHEDULE_JOB_NAME"])
        self.assertIn("of-demo.night-run.sh", findings[0].message)
        self.assertIn("Night Run", findings[0].message)
        self.assertIn("'night-run'", findings[0].message)

    def test_plan_names_a_duplicate_schedule_within_one_automation(self):
        tree = self.tree({"nightly": automation(cron("@hourly", "main"), cron("@daily", "Main"))})
        jobs, findings = automations.plan(tree, "demo")
        self.assertEqual([j.name for j in jobs], ["of-demo.nightly.main"])
        self.assertEqual([f.code for f in findings], ["E_SCHEDULE_JOB_NAME"])
        self.assertIn("more than once", findings[0].message)
        self.assertNotIn("already has", findings[0].message)

    def test_plan_says_when_a_schedule_trigger_has_no_cron(self):
        tree = self.tree({"odd": automation("{provider: schedule, event: something_else}")})
        jobs, findings = automations.plan(tree, "demo")
        self.assertEqual(jobs, [])
        self.assertEqual([f.code for f in findings], ["W_NOT_ENFORCED"])
        self.assertIn("no cron schedule", findings[0].message)
        self.assertNotIn("None", findings[0].message)

    def test_plan_ignores_automations_without_schedule_triggers(self):
        self.assertEqual(automations.plan(self.tree({"pr": automation(GITHUB)}), "demo"), ([], []))

    def test_script_text_quotes_names(self):
        text = automations.script_text("demo", "it's a PR sweep")
        self.assertEqual(text.splitlines()[0], "#!/bin/sh")
        self.assertEqual(shlex.split(text.splitlines()[-1]),
                         ["exec", "hermes", "factory", "run", "demo", "--automation=it's a PR sweep"])

    def test_script_text_quotes_spaces_and_double_quotes(self):
        name = 'GitHub "PR" labeled'
        text = automations.script_text("demo", name)
        self.assertEqual(shlex.split(text.splitlines()[-1]),
                         ["exec", "hermes", "factory", "run", "demo", f"--automation={name}"])

    def test_script_text_keeps_a_leading_dash_in_one_token(self):
        text = automations.script_text("demo", "-x sweep")
        self.assertEqual(shlex.split(text.splitlines()[-1]),
                         ["exec", "hermes", "factory", "run", "demo", "--automation=-x sweep"])

    def test_plan_gives_a_dash_named_automation_a_job(self):
        tree = self.tree({"-x sweep": automation(cron("@hourly")), "-nightly": automation(cron("@daily"))})
        jobs, findings = automations.plan(tree, "demo")
        self.assertEqual(findings, [])
        self.assertEqual([(j.name, j.automation, j.script) for j in jobs],
                         [("of-demo.nightly", "-nightly", "of-demo.nightly.sh"),
                          ("of-demo.x-sweep", "-x sweep", "of-demo.x-sweep.sh")])

    def _seeded(self):
        board, scripts = FakeBoard(), self.tmp / "scripts"
        for name in ("of-demo.old", "of-demo.nightly", "of-demo.nightly", "of-demo2.keep", "other"):
            board.cron_create(name, "0 0 * * *", "x.sh")
        scripts.mkdir()
        for name in ("of-demo.old.sh", "of-demo2.keep.sh", "notes.txt"):
            (scripts / name).write_text("x")
        return board, scripts

    def _jobs(self):
        nightly = automations.Job("of-demo.nightly", "nightly", "0 0 * * *", "of-demo.nightly.sh")
        return [nightly, automations.Job("of-demo.nightly.main", "nightly", "0 2 * * *", "of-demo.nightly.sh")]

    def test_sync_replaces_the_factorys_jobs_and_scripts(self):
        board, scripts = self._seeded()
        automations.sync(self._jobs(), factory_slug="demo", board=board, scripts_dir=scripts)
        self.assertEqual(sorted(j["name"] for j in board.crons.values()),
                         ["of-demo.nightly", "of-demo.nightly.main", "of-demo2.keep", "other"])
        self.assertEqual({p.name for p in scripts.iterdir()}, {"of-demo.nightly.sh", "of-demo2.keep.sh", "notes.txt"})
        script = scripts / "of-demo.nightly.sh"
        self.assertTrue(script.stat().st_mode & 0o100)
        self.assertEqual(script.read_text(), automations.script_text("demo", "nightly"))

    def test_sync_twice_leaves_exactly_those_jobs_and_scripts(self):
        board, scripts = self._seeded()
        for _ in range(2):
            automations.sync(self._jobs(), factory_slug="demo", board=board, scripts_dir=scripts)
        self.assertEqual(sorted(j["name"] for j in board.crons.values()),
                         ["of-demo.nightly", "of-demo.nightly.main", "of-demo2.keep", "other"])
        self.assertEqual({p.name for p in scripts.iterdir()}, {"of-demo.nightly.sh", "of-demo2.keep.sh", "notes.txt"})
        self.assertEqual((scripts / "of-demo.nightly.sh").read_text(), automations.script_text("demo", "nightly"))

    def test_sync_with_no_jobs_only_clears(self):
        board, scripts = self._seeded()
        automations.sync([], factory_slug="demo", board=board, scripts_dir=scripts)
        self.assertEqual(sorted(j["name"] for j in board.crons.values()), ["of-demo2.keep", "other"])
        self.assertEqual({p.name for p in scripts.iterdir()}, {"of-demo2.keep.sh", "notes.txt"})

    def test_clear_without_a_scripts_folder(self):
        board = FakeBoard()
        board.cron_create("of-demo.a", "0 0 * * *", "x.sh")
        automations.clear("demo", board=board, scripts_dir=self.tmp / "missing")
        self.assertEqual(board.crons, {})

    def test_sync_stops_at_the_job_hermes_refuses(self):
        board, scripts = FakeBoard(), self.tmp / "scripts"
        board.cron_fail = {"61 9 * * 1": "Invalid cron expression"}
        jobs = [automations.Job("of-demo.a", "a", "0 0 * * *", "of-demo.a.sh"),
                automations.Job("of-demo.b", "b", "61 9 * * 1", "of-demo.b.sh"),
                automations.Job("of-demo.c", "c", "0 1 * * *", "of-demo.c.sh")]
        created = []
        with self.assertRaisesRegex(BoardError, "Invalid cron expression"):
            automations.sync(jobs, factory_slug="demo", board=board, scripts_dir=scripts, created=created)
        self.assertEqual([j["name"] for j in board.crons.values()], ["of-demo.a"])
        self.assertEqual(created, jobs[:1])


class Launches(TmpDirMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.compiled, _, _, self.settings = apply_tree(self, make_tree(self.tmp, fire_files()), FIRE_SETTINGS)

    def launch(self, name):
        return automations.launch(self.compiled, name, self.settings)

    def test_launch_for_the_foreman(self):
        self.assertEqual(self.launch("sweep"), automations.Launch("Run the sweep.", None, None, None, None, ()))

    def test_launch_for_another_worker_with_overrides(self):
        self.assertEqual(self.launch("audit"), automations.Launch("Audit the docs.", "auditor", None, "other-model",
                                                                  "auditor", ("acme/docs",)))

    def test_launch_model_equal_to_the_profiles_is_not_an_override(self):
        got = self.launch("same-model")
        self.assertEqual((got.worker, got.model, got.model_worker), ("auditor", None, None))

    def test_launch_foreman_model_override_keeps_the_normal_start(self):
        got = self.launch("tune")
        self.assertEqual((got.worker, got.entry_stage, got.model, got.model_worker), (None, None, "other-model", "lead"))

    def test_launch_for_a_stage(self):
        self.assertEqual(self.launch("review-now"),
                         automations.Launch("Review the latest change.", None, "review", None, None, ()))

    def test_launch_for_a_factory_with_no_foreman(self):
        from types import SimpleNamespace as NS
        compiled = NS(name="demo", resolved=NS(workers={"w": NS(role="worker")},
                                               automations={"a": (None, {}, "Do it.")}))
        with self.assertRaises(RuntimeError) as caught:
            automations.launch(compiled, "a", self.settings)
        self.assertEqual(str(caught.exception), "factory 'demo' has no foreman")

    def test_launch_unknown_and_empty(self):
        with self.assertRaises(KeyError):
            self.launch("nope")
        root = make_tree(self.tmp, fire_files({"automations/blank/automation.md": fire_automation("", "  \n")}))
        compiled, _, _, settings = apply_tree(self, root, FIRE_SETTINGS, allow_unenforced=True)
        with self.assertRaises(ValueError):
            automations.launch(compiled, "blank", settings)


if __name__ == "__main__":
    unittest.main()
