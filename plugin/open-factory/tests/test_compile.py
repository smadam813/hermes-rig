import json
import os
import unittest
from pathlib import Path
from unittest import mock

import compile as compiler
import paths
from board import BoardError
from helpers import FakeGitHub, TmpDirMixin, apply_tree, commit_file, example_dirs, make_remote, make_tree, remote_seed
from store import Store, insert

HELPER = "---\nworkerRole: custom\n---\nYou help.\n"
FOREMAN_BODY = "You are the foreman.\n"


def _tree(test, files=None):
    return make_tree(test.tmp, files)


def _nightly(name="nightly"):
    body = ("---\ntriggers:\n  - {provider: schedule, event: cron_fired, "
            "schedule: {name: 'main', cron: '0 2 * * *'}}\n---\nDo the thing.\n")
    return {f"automations/{name}/automation.md": body}


class ScheduleJobTests(TmpDirMixin, unittest.TestCase):
    def test_apply_creates_the_schedule_jobs(self):
        compiled, board, store, settings = apply_tree(self, _tree(self, _nightly()))
        self.assertEqual(list(board.crons.values()), [
            {"name": "of-demo.nightly.main", "schedule": "0 2 * * *", "script": "of-demo.nightly.sh"}])
        self.assertTrue((paths.scripts_dir() / "of-demo.nightly.sh").exists())
        want = [{"job": "of-demo.nightly.main", "automation": "nightly", "schedule": "0 2 * * *"}]
        self.assertEqual(compiled.schedules, want)
        on_disk = json.loads((paths.factories_dir() / "demo" / "compiled.json").read_text())
        self.assertEqual(on_disk["schedules"], want)

    def test_reapply_leaves_exactly_the_wanted_jobs(self):
        compiled, board, store, settings = apply_tree(self, _tree(self, _nightly()))
        board.crons["hand"] = {"name": "of-demo.nightly.main", "schedule": "0 2 * * *", "script": "x.sh"}
        compiler.apply(_tree(self, _nightly("weekly")), settings=settings, board=board, store=store)
        self.assertEqual([j["name"] for j in board.crons.values()], ["of-demo.weekly.main"])
        scripts = sorted(p.name for p in paths.scripts_dir().glob("of-demo.*.sh"))
        self.assertEqual(scripts, ["of-demo.weekly.sh"])

    def test_reapply_with_the_automation_disabled_or_removed_leaves_nothing(self):
        disabled = {"automations/nightly/automation.md": _nightly()["automations/nightly/automation.md"].replace(
            "---\ntriggers", "---\nenabled: false\ntriggers", 1)}
        for second in (disabled, {}):
            with self.subTest(second=sorted(second)):
                compiled, board, store, settings = apply_tree(self, _tree(self, _nightly()))
                self.assertEqual(len(board.crons), 1)
                compiler.apply(_tree(self, second), settings=settings, board=board, store=store)
                self.assertEqual([j for j in board.crons.values() if j["name"].startswith("of-demo.")], [])
                self.assertEqual(list(paths.scripts_dir().glob("of-demo.*.sh")), [])

    def test_apply_with_a_refused_schedule_keeps_the_factory(self):
        root = _tree(self, _nightly())
        compiled, board, store, settings = apply_tree(self, _tree(self))
        board.cron_fail = {"0 2 * * *": "Invalid cron expression"}
        with self.assertRaises(BoardError):
            compiler.apply(root, settings=settings, board=board, store=store)
        self.assertEqual([d["slug"] for d in compiler.list_compiled()], ["demo"])
        self.assertEqual(compiler.load_compiled("demo").schedules, [])
        board.cron_fail = {}
        compiler.apply(root, settings=settings, board=board, store=store)
        self.assertEqual([j["name"] for j in board.crons.values()], ["of-demo.nightly.main"])

    TWO = {"automations/nightly/automation.md":
           "---\ntriggers:\n  - {provider: schedule, event: cron_fired, schedule: {name: 'a', cron: '0 2 * * *'}}\n"
           "  - {provider: schedule, event: cron_fired, schedule: {name: 'b', cron: '0 3 * * *'}}\n---\nGo.\n"}

    def test_compiled_schedules_list_only_the_jobs_hermes_created(self):
        root = _tree(self, self.TWO)
        compiled, board, store, settings = apply_tree(self, _tree(self))
        board.cron_fail = {"0 3 * * *": "Invalid cron expression"}
        with self.assertRaises(BoardError):
            compiler.apply(root, settings=settings, board=board, store=store)
        self.assertEqual([j["name"] for j in board.crons.values()], ["of-demo.nightly.a"])
        self.assertEqual(compiler.load_compiled("demo").schedules,
                         [{"job": "of-demo.nightly.a", "automation": "nightly", "schedule": "0 2 * * *"}])

    def test_compiled_schedules_list_every_job_on_success(self):
        compiled, board, store, settings = apply_tree(self, _tree(self, self.TWO))
        want = [{"job": "of-demo.nightly.a", "automation": "nightly", "schedule": "0 2 * * *"},
                {"job": "of-demo.nightly.b", "automation": "nightly", "schedule": "0 3 * * *"}]
        self.assertEqual(compiled.schedules, want)
        self.assertEqual(compiler.load_compiled("demo").schedules, want)
        self.assertEqual(sorted(j["name"] for j in board.crons.values()), [w["job"] for w in want])

    def test_a_failed_rewrite_does_not_hide_the_board_error(self):
        root = _tree(self, self.TWO)
        compiled, board, store, settings = apply_tree(self, _tree(self))
        board.cron_fail = {"0 3 * * *": "Invalid cron expression"}
        original, calls = compiler._write_compiled, []

        def flaky(*args, **kwargs):
            calls.append(1)
            if len(calls) == 2:
                raise OSError("disk full")
            return original(*args, **kwargs)

        with mock.patch.object(compiler, "_write_compiled", flaky):
            with self.assertRaisesRegex(BoardError, "Invalid cron expression"):
                compiler.apply(root, settings=settings, board=board, store=store)
        self.assertEqual(len(calls), 2)
        self.assertEqual(compiler.load_compiled("demo").schedules, [])

    def test_a_failed_clear_still_lists_the_planned_jobs_left_in_hermes(self):
        root = _tree(self, _nightly())
        compiled, board, store, settings = apply_tree(self, root)

        def refuse(job_id):
            raise BoardError(f"`hermes cron remove` failed for {job_id}")

        board.cron_remove = refuse
        with self.assertRaisesRegex(BoardError, "cron remove"):
            compiler.apply(root, settings=settings, board=board, store=store)
        self.assertEqual([j["name"] for j in board.crons.values()], ["of-demo.nightly.main"])
        self.assertEqual(compiler.load_compiled("demo").schedules,
                         [{"job": "of-demo.nightly.main", "automation": "nightly", "schedule": "0 2 * * *"}])

    def test_a_failed_clear_lists_a_surviving_job_with_the_schedule_hermes_holds(self):
        root = _tree(self, _nightly())
        compiled, board, store, settings = apply_tree(self, root)
        for job in board.crons.values():
            job["schedule"] = "every 60m"   # what Hermes holds: old, and not what is planned now

        def refuse(job_id):
            raise BoardError(f"`hermes cron remove` failed for {job_id}")

        board.cron_remove = refuse
        with self.assertRaisesRegex(BoardError, "cron remove"):
            compiler.apply(root, settings=settings, board=board, store=store)
        self.assertEqual(compiler.load_compiled("demo").schedules,
                         [{"job": "of-demo.nightly.main", "automation": "nightly", "schedule": "every 60m"}])

    def test_a_failed_clear_lists_a_surviving_job_whose_name_is_no_longer_planned(self):
        compiled, board, store, settings = apply_tree(self, _tree(self, _nightly("old")))
        board.crons["x1"] = {"name": "of-other.keep", "schedule": "every 5m", "script": "s"}
        board.crons["x2"] = {"name": "of-demo2.x", "schedule": "every 6m", "script": "s"}   # near-miss prefix

        def refuse(job_id):
            raise BoardError(f"`hermes cron remove` failed for {job_id}")

        board.cron_remove = refuse
        with self.assertRaisesRegex(BoardError, "cron remove"):
            compiler.apply(_tree(self, _nightly("new")), settings=settings, board=board, store=store)
        self.assertEqual(compiler.load_compiled("demo").schedules,
                         [{"job": "of-demo.old.main", "automation": "", "schedule": "0 2 * * *"}])

    def test_a_failed_clear_lists_every_surviving_job_that_shares_a_planned_name(self):
        root = _tree(self, _nightly())
        compiled, board, store, settings = apply_tree(self, root)
        board.crons["d1"] = {"name": "of-demo.nightly.main", "schedule": "every 30m", "script": "s"}

        def refuse(job_id):
            raise BoardError(f"`hermes cron remove` failed for {job_id}")

        board.cron_remove = refuse
        with self.assertRaisesRegex(BoardError, "cron remove"):
            compiler.apply(root, settings=settings, board=board, store=store)
        self.assertEqual(sorted(d["schedule"] for d in compiler.load_compiled("demo").schedules),
                         ["0 2 * * *", "every 30m"])
        self.assertEqual({d["automation"] for d in compiler.load_compiled("demo").schedules}, {"nightly"})

    def test_listed_schedules_fall_back_to_the_created_jobs_when_hermes_cannot_list(self):
        root = _tree(self, self.TWO)
        compiled, board, store, settings = apply_tree(self, _tree(self))
        board.cron_fail = {"0 3 * * *": "Invalid cron expression"}
        listed = []

        def cron_listing():
            listed.append(1)
            raise BoardError("`hermes cron list` failed")

        board.cron_listing = cron_listing
        with self.assertRaisesRegex(BoardError, "Invalid cron expression"):
            compiler.apply(root, settings=settings, board=board, store=store)
        self.assertEqual(len(listed), 1)
        self.assertEqual([d["job"] for d in compiler.load_compiled("demo").schedules], ["of-demo.nightly.a"])

    def test_remove_clears_jobs_and_scripts(self):
        compiled, board, store, settings = apply_tree(self, _tree(self, _nightly()))
        compiler.remove("demo", board=board, store=store)
        self.assertEqual([j for j in board.crons.values() if j["name"].startswith("of-demo.")], [])
        self.assertEqual(list(paths.scripts_dir().glob("of-demo.*.sh")), [])

    def test_old_compiled_json_without_schedules_loads(self):
        apply_tree(self, _tree(self, _nightly()))
        path = paths.factories_dir() / "demo" / "compiled.json"
        data = json.loads(path.read_text())
        del data["schedules"]
        path.write_text(json.dumps(data))
        self.assertEqual(compiler.load_compiled("demo").schedules, [])


class ApplyTests(TmpDirMixin, unittest.TestCase):
    def test_apply_writes_profile_files(self):
        compiled, board, store, settings = apply_tree(self, _tree(self))
        profile = paths.hermes_root() / "profiles" / "of-demo-foreman"
        self.assertEqual((profile / "SOUL.md").read_text(), FOREMAN_BODY)
        from ruamel.yaml import YAML
        cfg = YAML(typ="safe").load((profile / "config.yaml").read_text())
        self.assertEqual(cfg["model"]["default"], "local-model")
        self.assertEqual(cfg["compression"]["threshold"], 0.4)
        # Hermes defers plugin tools behind tool_search; workers must see the factory tools directly.
        self.assertEqual(cfg["tools"]["tool_search"]["enabled"], "off")
        self.assertIn("open-factory", cfg["plugins"]["enabled"])
        self.assertNotIn("dispatch_profiles", cfg.get("kanban", {}))
        self.assertEqual(oct((profile / "config.yaml").stat().st_mode & 0o777), "0o600")
        link = profile / "plugins" / "open-factory"
        self.assertTrue(link.is_symlink())
        self.assertEqual(os.readlink(link), str(paths.hermes_root() / "plugins" / "open-factory"))
        self.assertEqual(compiled.profiles, {"foreman": "of-demo-foreman"})
        self.assertEqual(compiled.models, {"foreman": "local-model"})

    def test_apply_creates_board_and_scratch_repo(self):
        compiled, board, store, settings = apply_tree(self, _tree(self))
        self.assertIn(("ensure_board", "of-demo", "demo"), board.calls)
        repo = Path(settings["workspaces_root"]) / "repos" / "acme" / "app"
        self.assertTrue((repo / ".git").exists())
        self.assertEqual(compiled.repos, {"acme/app": str(repo)})
        self.assertEqual(compiled.checkout, ["acme/app"])

    def test_repository_path_from_settings_wins(self):
        mine = self.tmp / "mine"
        compiled, *_ = apply_tree(self, _tree(self), settings={"repositories": {"acme/app": str(mine)}})
        self.assertEqual(compiled.repos, {"acme/app": str(mine)})
        self.assertTrue((mine / ".git").exists())

    def test_invalid_factory_writes_nothing(self):
        import compile as c
        from helpers import FakeBoard, make_hermes_root, plugin_env
        root = _tree(self, {"workers/foreman/worker.md": "---\nworkerRole: 5\n---\nx\n"})
        home = self.tmp / "h"
        with plugin_env(home, make_hermes_root(self.tmp)):
            v, compiled = c.apply(root, settings={"model_map": {"default": "m"}}, board=FakeBoard(), store=Store())
            self.assertFalse(v.ok)
            self.assertIsNone(compiled)
            self.assertFalse(paths.factories_dir().exists())
            self.assertFalse((paths.hermes_root() / "profiles").exists())

    def test_apply_twice_is_stable(self):
        root = _tree(self)
        compiled, board, store, settings = apply_tree(self, root)
        v, again = compiler.apply(root, settings=settings, board=board, store=store)
        self.assertTrue(v.ok)
        self.assertEqual(again.profiles, compiled.profiles)
        from ruamel.yaml import YAML
        cfg = YAML(typ="safe").load((paths.hermes_root() / "profiles" / "of-demo-foreman" / "config.yaml").read_text())
        self.assertEqual(cfg["plugins"]["enabled"].count("open-factory"), 1)

    def test_removed_worker_profile_is_deleted_on_reapply(self):
        root = _tree(self, {"workers/helper/worker.md": HELPER})
        compiled, board, store, settings = apply_tree(self, root)
        self.assertEqual(set(compiled.profiles.values()), {"of-demo-foreman", "of-demo-helper"})
        (root / "workers" / "helper" / "worker.md").unlink()
        (root / "workers" / "helper").rmdir()
        v, again = compiler.apply(root, settings=settings, board=board, store=store)
        self.assertTrue(v.ok)
        self.assertIn(("delete_profile", "of-demo-helper"), board.calls)
        self.assertEqual(again.profiles, {"foreman": "of-demo-foreman"})

    def test_existing_foreign_profile_is_refused(self):
        from helpers import FakeBoard, make_hermes_root, plugin_env
        root = _tree(self)
        hermes = make_hermes_root(self.tmp)
        mine = hermes / "profiles" / "of-demo-foreman"
        mine.mkdir(parents=True)
        (mine / "SOUL.md").write_text("mine")
        with plugin_env(self.tmp / "h", hermes):
            with self.assertRaises(compiler.ApplyRefused) as cm:
                compiler.apply(root, settings={"model_map": {"default": "m"}, "workspaces_root": str(self.tmp / "w")},
                               board=FakeBoard(), store=Store())
            self.assertEqual(cm.exception.code, "E_PROFILE_EXISTS")
            self.assertIn("of-demo-foreman", str(cm.exception))
            self.assertEqual((mine / "SOUL.md").read_text(), "mine")
            self.assertFalse((paths.factories_dir() / "demo" / "compiled.json").exists())

    def test_failed_apply_can_be_retried(self):
        from helpers import FakeBoard, make_hermes_root, plugin_env
        root = _tree(self)
        settings = {"model_map": {"default": "m"}, "workspaces_root": str(self.tmp / "w")}

        class Broken(FakeBoard):
            def ensure_board(self, slug, name):
                raise BoardError("boom")

        with plugin_env(self.tmp / "h", make_hermes_root(self.tmp)):
            with self.assertRaises(BoardError):
                compiler.apply(root, settings=settings, board=Broken(), store=Store())
            self.assertFalse((paths.factories_dir() / "demo" / "compiled.json").exists())
            v, compiled = compiler.apply(root, settings=settings, board=FakeBoard(), store=Store())
            self.assertTrue(v.ok)
            self.assertIsNotNone(compiled)

    def test_profile_marked_for_another_factory_is_refused(self):
        from helpers import FakeBoard, make_hermes_root, plugin_env
        hermes = make_hermes_root(self.tmp)
        mine = hermes / "profiles" / "of-demo-foreman"
        mine.mkdir(parents=True)
        (mine / ".open-factory").write_text("other\n")
        with plugin_env(self.tmp / "h", hermes):
            with self.assertRaises(compiler.ApplyRefused) as cm:
                compiler.apply(_tree(self), settings={"model_map": {"default": "m"}, "workspaces_root": str(self.tmp / "w")},
                               board=FakeBoard(), store=Store())
        self.assertEqual(cm.exception.code, "E_PROFILE_EXISTS")

    def test_stale_profile_removed_by_hand_is_not_deleted_again(self):
        import shutil
        root = _tree(self, {"workers/helper/worker.md": HELPER})
        compiled, board, store, settings = apply_tree(self, root)
        shutil.rmtree(root / "workers" / "helper")
        shutil.rmtree(paths.hermes_root() / "profiles" / "of-demo-helper")
        v, again = compiler.apply(root, settings=settings, board=board, store=store)
        self.assertTrue(v.ok)
        self.assertNotIn(("delete_profile", "of-demo-helper"), board.calls)

    def test_missing_root_config_is_refused(self):
        from helpers import FakeBoard, plugin_env
        empty = self.tmp / "empty-root"
        empty.mkdir()
        with plugin_env(self.tmp / "h", empty):
            with self.assertRaises(compiler.ApplyRefused) as cm:
                compiler.apply(_tree(self), settings={"model_map": {"default": "m"}}, board=FakeBoard(), store=Store())
            self.assertEqual(cm.exception.code, "E_ROOT_CONFIG")

    def test_skills_copied_worker_wins_and_stale_removed(self):
        root = _tree(self, {"skills/fmt/SKILL.md": "shared\n", "workers/foreman/skills/fmt/SKILL.md": "worker\n"})
        compiled, board, store, settings = apply_tree(self, root)
        skills = paths.hermes_root() / "profiles" / "of-demo-foreman" / "skills"
        self.assertEqual((skills / "fmt" / "SKILL.md").read_text(), "worker\n")
        self.assertEqual(compiled.skills, {"foreman": ["fmt"]})
        (skills / "mine").mkdir()
        import shutil
        shutil.rmtree(root / "skills")
        shutil.rmtree(root / "workers" / "foreman" / "skills")
        v, again = compiler.apply(root, settings=settings, board=board, store=store)
        self.assertTrue(v.ok)
        self.assertFalse((skills / "fmt").exists())
        self.assertTrue((skills / "mine").is_dir())

    def test_active_run_blocks_reapply_unless_forced(self):
        root = _tree(self)
        compiled, board, store, settings = apply_tree(self, root)
        with store.tx() as c:
            insert(c, "runs", id="r1", factory="demo", status="running")
        with self.assertRaises(compiler.ApplyRefused) as cm:
            compiler.apply(root, settings=settings, board=board, store=store)
        self.assertEqual(cm.exception.code, "E_ACTIVE_RUNS")
        v, again = compiler.apply(root, settings=settings, board=board, store=store, force=True)
        self.assertTrue(v.ok)

    def test_tree_copy_skips_dotfiles(self):
        root = _tree(self, {".hidden": "x", "notes/.secret": "y", "notes/ok.md": "z"})
        compiled, *_ = apply_tree(self, root)
        self.assertTrue((compiled.tree_dir / "notes" / "ok.md").is_file())
        self.assertFalse((compiled.tree_dir / ".hidden").exists())
        self.assertFalse((compiled.tree_dir / "notes" / ".secret").exists())

    def test_load_compiled_round_trip_and_unknown(self):
        compiled, *_ = apply_tree(self, _tree(self))
        loaded = compiler.load_compiled("demo")
        self.assertIsNotNone(loaded.resolved)
        self.assertEqual(loaded.profiles, compiled.profiles)
        self.assertEqual(loaded.repos, compiled.repos)
        self.assertEqual(loaded.tree_dir, compiled.tree_dir)
        with self.assertRaises(KeyError):
            compiler.load_compiled("nope")
        data = json.loads((paths.factories_dir() / "demo" / "compiled.json").read_text())
        self.assertNotIn("resolved", data)
        self.assertEqual([c["slug"] for c in compiler.list_compiled()], ["demo"])

    def test_compiled_carries_the_tree_and_compiled_json_does_not(self):
        scorer = "---\nname: S\nworkers: [foreman]\nlabels:\n  - {value: a, score: 1}\n  - {value: b, score: 0}\n" \
                 "passingScore: 0.5\n---\nrubric\n"
        compiled, *_ = apply_tree(self, make_tree(self.tmp, {"scorers/s/scorer.md": scorer}))
        self.assertIn("s", compiled.tree.scorers)
        self.assertIn("s", compiler.load_compiled("demo").tree.scorers)
        data = json.loads((paths.factories_dir() / "demo" / "compiled.json").read_text())
        self.assertNotIn("tree", data)

    def test_remove_deletes_profiles_board_and_folder(self):
        compiled, board, store, settings = apply_tree(self, _tree(self))
        compiler.remove("demo", board=board, store=store)
        self.assertIn(("delete_profile", "of-demo-foreman"), board.calls)
        self.assertIn(("remove_board", "of-demo"), board.calls)
        self.assertFalse((paths.factories_dir() / "demo").exists())
        with self.assertRaises(KeyError):
            compiler.remove("demo", board=board, store=store)

    def test_reapply_after_remove_brings_a_deleted_profile_name_back(self):
        # `hermes profile delete` leaves profiles/.deleted/<name>, and while that record exists Hermes
        # refuses to make the folder (an audit hook raises FileNotFoundError). Simulate both.
        compiled, board, store, settings = apply_tree(self, _tree(self))
        compiler.remove("demo", board=board, store=store)
        profiles = paths.hermes_root() / "profiles"
        profile, record = profiles / "of-demo-foreman", profiles / ".deleted" / "of-demo-foreman"
        import shutil
        shutil.rmtree(profile)
        record.parent.mkdir()
        record.write_text("deleted\n")
        real_mkdir = Path.mkdir

        def guarded(path, *args, **kwargs):
            if path == profile and record.exists() and not path.exists():
                raise FileNotFoundError(2, "Profile 'of-demo-foreman' was deleted or renamed", str(path))
            return real_mkdir(path, *args, **kwargs)

        with mock.patch.object(Path, "mkdir", guarded):
            compiler.apply(_tree(self), settings=settings, board=board, store=store, environ={})
        self.assertFalse(record.exists())
        self.assertEqual((profile / "SOUL.md").read_text(), FOREMAN_BODY)
        self.assertEqual(compiler.load_compiled("demo").profiles, {"foreman": "of-demo-foreman"})

    def test_refused_profile_folder_without_a_deletion_record_still_fails(self):
        profile = paths.hermes_root() / "profiles" / "of-demo-foreman"

        def refuse(path, *args, **kwargs):
            raise FileNotFoundError(2, "refused", str(path))

        with mock.patch.object(Path, "mkdir", refuse), self.assertRaises(FileNotFoundError):
            compiler._profile_home(profile)

    def test_remove_refuses_active_runs(self):
        compiled, board, store, settings = apply_tree(self, _tree(self))
        with store.tx() as c:
            insert(c, "runs", id="r1", factory="demo", status="paused")
        with self.assertRaises(compiler.ApplyRefused) as cm:
            compiler.remove("demo", board=board, store=store)
        self.assertEqual(cm.exception.code, "E_ACTIVE_RUNS")
        compiler.remove("demo", board=board, store=store, force=True)

    def test_every_example_applies(self):
        for d in example_dirs():
            with self.subTest(example=d.name):
                apply_tree(self, d, allow_unenforced=True)

    def test_secret_present_in_environment_is_not_warned_about(self):
        from helpers import FakeBoard, make_hermes_root, plugin_env
        root = _tree(self, {"factory.yaml": "schemaVersion: \"0.1\"\nname: demo\nsecrets: [A_TOKEN, B_TOKEN]\n"
                                            "repositories:\n  - owner: acme\n    name: app\n"
                                            "workerDefaults:\n  model: m1\n"})
        with plugin_env(self.tmp / "h", make_hermes_root(self.tmp)):
            v, compiled = compiler.apply(root, settings={"model_map": {"default": "m"}, "workspaces_root": str(self.tmp / "w")},
                                         board=FakeBoard(), store=Store(), environ={"A_TOKEN": "x"})
        self.assertTrue(v.ok, [f.message for f in v.findings if f.severity == 'error'])
        msgs = [f.message for f in v.findings if f.code == "W_NOT_ENFORCED" and "secret" in f.message]
        self.assertEqual(len(msgs), 1)
        self.assertIn("B_TOKEN", msgs[0])
        self.assertNotIn("A_TOKEN", msgs[0])
        self.assertIn("not set in this runtime's environment", msgs[0])


if __name__ == "__main__":
    unittest.main()


TOKEN_ENV = {"GH_TOKEN": "github_pat_x"}
GITHUB_SETTINGS = {"repositories": {"acme/app": {"github": True}}}


class GitHubApply(TmpDirMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        from github import RepoInfo
        self.remote = make_remote(self)
        self.gh = FakeGitHub()
        self.gh.remotes["acme/app"] = str(self.remote)
        self.gh.info["acme/app"] = RepoInfo("main", "protected")

    def apply(self, root=None, settings=None, **kw):
        return apply_tree(self, root or _tree(self), settings=settings or GITHUB_SETTINGS, github=self.gh,
                          environ=TOKEN_ENV, **kw)

    def test_apply_clones_a_github_repository(self):
        compiled, _, _, settings = self.apply()
        repo = Path(settings["workspaces_root"]) / "repos" / "acme" / "app"
        self.assertEqual(compiled.repos, {"acme/app": str(repo)})
        import repos
        self.assertEqual(repos.origin_url(repo), str(self.remote))
        want = {"acme/app": {"default_branch": "main", "protection": "protected", "cloned": True}}
        self.assertEqual(compiled.github, want)
        on_disk = json.loads((paths.factories_dir() / "demo" / "compiled.json").read_text())
        self.assertEqual(on_disk["github"], want)

    def test_apply_again_fetches_and_sees_new_commits(self):
        import compile as c
        import repos
        from helpers import FakeBoard
        root = _tree(self)
        compiled, board, store, settings = self.apply(root)
        commit_file(remote_seed[self.remote], "b.txt", "two")
        import subprocess
        subprocess.run(["git", "-C", str(remote_seed[self.remote]), "push", "origin", "HEAD:main"],
                       capture_output=True, check=True)
        _, again = c.apply(root, settings=settings, board=board, store=store, github=self.gh, environ=TOKEN_ENV)
        self.assertFalse(again.github["acme/app"]["cloned"])
        self.assertEqual(repos.rev(Path(again.repos["acme/app"]), "origin/main"), repos.rev(self.remote, "main"))

    def test_apply_refuses_a_scratch_repository_in_the_way(self):
        import repos
        base = self.tmp / "ws"
        path = base / "repos" / "acme" / "app"
        repos.ensure_repo(path)
        before = repos.rev(path, "HEAD")
        with self.assertRaises(compiler.ApplyRefused) as cm:
            self.apply(settings={**GITHUB_SETTINGS, "workspaces_root": str(base)})
        self.assertEqual(cm.exception.code, "E_REPO_CONFLICT")
        self.assertEqual(str(cm.exception), f"{path} already holds a repository that is not a clone of "
                                            "acme/app. Move or delete it, then apply again.")
        self.assertEqual(repos.rev(path, "HEAD"), before)

    def test_conflict_on_reapply_changes_nothing(self):
        import compile as c
        import shutil
        import repos
        root = _tree(self)
        compiled, board, store, settings = self.apply(root)
        path = Path(compiled.repos["acme/app"])
        shutil.rmtree(path)
        repos.ensure_repo(path)
        fdir = paths.factories_dir() / "demo"
        before = (fdir / "compiled.json").read_text()
        tree_before = sorted(p.name for p in (fdir / "tree").iterdir())
        calls = len(board.calls)
        (root / "workers" / "extra").mkdir()
        (root / "workers" / "extra" / "worker.md").write_text("---\nworkerRole: custom\n---\nx\n")
        with self.assertRaises(c.ApplyRefused) as cm:
            c.apply(root, settings=settings, board=board, store=store, github=self.gh, environ=TOKEN_ENV)
        self.assertEqual(cm.exception.code, "E_REPO_CONFLICT")
        self.assertEqual((fdir / "compiled.json").read_text(), before)
        self.assertEqual(sorted(p.name for p in (fdir / "tree").iterdir()), tree_before)
        self.assertFalse((paths.hermes_root() / "profiles" / "of-demo-extra").exists())
        self.assertEqual(len(board.calls), calls)

    def test_conflict_on_first_apply_creates_no_profile(self):
        base = self.tmp / "ws"
        import repos
        repos.ensure_repo(base / "repos" / "acme" / "app")
        with self.assertRaises(compiler.ApplyRefused):
            self.apply(settings={**GITHUB_SETTINGS, "workspaces_root": str(base)})
        self.assertFalse((paths.hermes_root() / "profiles" / "of-demo-foreman").exists())
        self.assertFalse((paths.factories_dir() / "demo").exists())

    def test_apply_recognises_a_clone_whose_origin_is_spelled_differently(self):
        import subprocess
        import repos
        path = self.tmp / "mine"
        repos.clone(str(self.remote), path)
        subprocess.run(["git", "-C", str(path), "remote", "set-url", "origin", "git@github.com:ACME/app"],
                       check=True)
        self.gh.remotes["acme/app"] = str(self.remote)
        # the fetch itself needs a reachable origin: point at the remote through the fake's URL
        subprocess.run(["git", "-C", str(path), "config", "url." + str(self.remote) + ".insteadOf",
                        "git@github.com:ACME/app"], check=True)
        compiled, *_ = self.apply(settings={"repositories": {"acme/app": {"github": True, "path": str(path)}}})
        self.assertFalse(compiled.github["acme/app"]["cloned"])

    def test_apply_clones_a_deferred_github_repository(self):
        factory = ('schemaVersion: "0.1"\nname: demo\nrepositories:\n  - owner: acme\n    name: app\n'
                   "    deferred: true\nworkerDefaults:\n  model: m1\n")
        compiled, _, _, settings = self.apply(_tree(self, {"factory.yaml": factory}))
        self.assertTrue((Path(compiled.repos["acme/app"]) / ".git").exists())
        self.assertEqual(compiled.checkout, [])
        self.assertTrue(compiled.github["acme/app"]["cloned"])

    def test_apply_reports_unreachable(self):
        self.gh.fail["repo_info"] = "not found"
        with self.assertRaises(compiler.ApplyRefused) as cm:
            self.apply()
        self.assertEqual(cm.exception.code, "E_REPO_UNREACHABLE")
        self.assertEqual(str(cm.exception), "acme/app: not found")

    def test_apply_reports_a_failed_clone_as_unreachable(self):
        self.gh.remotes["acme/app"] = str(self.tmp / "nowhere.git")
        with self.assertRaises(compiler.ApplyRefused) as cm:
            self.apply()
        self.assertEqual(cm.exception.code, "E_REPO_UNREACHABLE")
        self.assertTrue(str(cm.exception).startswith("acme/app: git clone"))

    def test_failed_reapply_changes_nothing(self):
        import compile as c
        root = _tree(self)
        compiled, board, store, settings = self.apply(root)
        fdir = paths.factories_dir() / "demo"
        before = (fdir / "compiled.json").read_text()
        tree_before = sorted(p.name for p in (fdir / "tree").iterdir())
        calls = len(board.calls)
        (root / "workers" / "extra").mkdir()
        (root / "workers" / "extra" / "worker.md").write_text("---\nworkerRole: custom\n---\nx\n")
        self.gh.fail["repo_info"] = "token expired"
        with self.assertRaises(c.ApplyRefused) as cm:
            c.apply(root, settings=settings, board=board, store=store, github=self.gh, environ=TOKEN_ENV)
        self.assertEqual(cm.exception.code, "E_REPO_UNREACHABLE")
        self.assertEqual((fdir / "compiled.json").read_text(), before)
        self.assertEqual(sorted(p.name for p in (fdir / "tree").iterdir()), tree_before)
        self.assertFalse((paths.hermes_root() / "profiles" / "of-demo-extra").exists())
        self.assertTrue((paths.hermes_root() / "profiles" / "of-demo-foreman").exists())
        self.assertEqual(len(board.calls), calls)

    def test_failed_first_apply_creates_no_profile(self):
        self.gh.remotes["acme/app"] = str(self.tmp / "nowhere.git")
        with self.assertRaises(compiler.ApplyRefused):
            self.apply()
        self.assertFalse((paths.hermes_root() / "profiles" / "of-demo-foreman").exists())
        self.assertFalse((paths.factories_dir() / "demo").exists())

    def test_empty_repository_is_refused_on_first_and_later_applies(self):
        import subprocess
        empty = self.tmp / "empty.git"
        subprocess.run(["git", "init", "--bare", "-b", "main", str(empty)], capture_output=True, check=True)
        self.gh.remotes["acme/app"] = str(empty)
        for _ in range(2):   # the first clones the empty repository; the second fetches that clone
            with self.assertRaises(compiler.ApplyRefused) as cm:
                self.apply(settings={**GITHUB_SETTINGS, "workspaces_root": str(self.tmp / "ws")})
            self.assertEqual(cm.exception.code, "E_REPO_EMPTY")
            self.assertEqual(str(cm.exception), "acme/app has no commits on its default branch main. "
                                                "Push a first commit, then apply again.")
            self.assertFalse((paths.hermes_root() / "profiles" / "of-demo-foreman").exists())

    def test_scratch_factory_makes_no_github_calls(self):
        apply_tree(self, _tree(self), github=self.gh)
        self.assertEqual(self.gh.calls, [])

    def test_old_compiled_json_loads_without_github(self):
        compiled, *_ = self.apply()
        f = paths.factories_dir() / "demo" / "compiled.json"
        data = json.loads(f.read_text())
        del data["github"]
        f.write_text(json.dumps(data))
        self.assertEqual(compiler.load_compiled("demo").github, {})

    def test_compiled_json_never_holds_the_token(self):
        self.apply()
        self.assertNotIn("github_pat_x", (paths.factories_dir() / "demo" / "compiled.json").read_text())

    def test_remove_leaves_the_clone_in_place(self):
        compiled, board, store, _ = self.apply()
        compiler.remove("demo", board=board, store=store)
        self.assertTrue((Path(compiled.repos["acme/app"]) / ".git").exists())
