import json
import os
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import StringIO
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, unquote, urlsplit

import main

HUB_KEY = "hub-key"
TEA_KEY = "tea-key"
LONG_AGO = "2020-01-01T00:00:00Z"
LATER = "2021-01-01T00:00:00Z"


def hours_ago(number):
    return (datetime.now(UTC) - timedelta(hours=number)).isoformat()


def source(name, **changes):
    return {
        "name": name,
        "full_name": f"robot/{name}",
        "private": False,
        "clone_url": f"https://github.com/robot/{name}.git",
        "default_branch": "main",
        "created_at": LONG_AGO,
        **changes,
    }


def copy(name, **changes):
    return {
        "name": name,
        "private": False,
        "mirror": True,
        "empty": False,
        "original_url": f"https://github.com/robot/{name}.git",
        "created_at": LATER,
        **changes,
    }


class Servers(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def answer(self, status, body):
        self.send_response(status)
        self.send_header("X-RateLimit-Remaining", "0" if self.server.world["limited"] or status == 429 else "59")
        if status == 307:
            self.send_header("Location", "/elsewhere")
        self.end_headers()
        self.wfile.write(json.dumps(body).encode())

    def body(self):
        return json.loads(self.rfile.read(int(self.headers["Content-Length"])))

    def route(self):
        """Returns: the path, None after a refusal because the wrong key came along."""
        world, path = self.server.world, unquote(urlsplit(self.path).path)
        world["seen"].append(path)
        if world["limited"] and not path.startswith("/api/v1/"):
            self.answer(world["limited"], {"message": "API rate limit exceeded"})
            return None
        wanted = f"token {TEA_KEY}" if path.startswith("/api/v1/") else world["hub_header"]
        if self.headers["Authorization"] == wanted:
            return path
        self.answer(401, {"message": "wrong key"})
        return None

    def page(self, items, size):
        start = (int(parse_qs(urlsplit(self.path).query)["page"][0]) - 1) * size
        self.answer(200, items[start : start + size])

    def do_GET(self):
        world, path = self.server.world, self.route()
        if path is None:
            return
        public = [one for one in world["hub"] if not one["private"]]
        query = parse_qs(urlsplit(self.path).query)
        if path == "/user":
            self.answer(200, world["account"])
        elif path.lower() == "/users/robot":
            self.answer(200, {"public_repos": world["public"]})
        elif path.lower() in ("/user/repos", "/users/robot/repos"):
            others = [] if query.get("affiliation") == ["owner"] else [source("of-a-friend")]
            self.page(world["hub"] + others if path == "/user/repos" else public, 100)
        elif path == "/api/v1/users/robot/repos":
            self.page(world["tea"], 50)
        elif path.endswith("/activity"):
            self.answer(200, world["pushes"] if query["ref"] == ["refs/heads/main"] else [])
        else:
            status, body = world["paths"].get(path, (404, {}))
            self.answer(status, body)

    def do_POST(self):
        world, wanted = self.server.world, self.body()
        if self.route() is None:
            return
        world["calls"].append(("POST", wanted["repo_name"], wanted))
        if wanted["repo_name"] == "refused":
            self.answer(422, {"message": "x" * (main.LONGEST_MESSAGE - 60) + f" {wanted['auth_password']}"})
        elif wanted["repo_name"] == "echo":
            self.answer(422, {"message": f"{self.headers['Authorization']} {wanted['auth_password']}"})
        elif wanted["repo_name"] == "silent":
            self.close_connection = True
        elif wanted["repo_name"] == "moved":
            self.answer(307, {})
        else:
            private = wanted["private"] and not world["stubborn"] and wanted["repo_name"] != "leaky"
            self.answer(201, copy(wanted["repo_name"], private=private))

    def do_PATCH(self):
        world, wanted = self.server.world, self.body()
        path = self.route()
        if path is None:
            return
        world["calls"].append(("PATCH", path.rsplit("/", 1)[1], wanted))
        changed = copy("any", private=wanted["private"] and not world["stubborn"])
        self.answer(200, None if path.endswith("/null") else changed)


def heads(name, hub_head, tea_head):
    """Returns: the answers for the newest commit of a repository, None for an empty one."""
    return {
        f"/repos/robot/{name}/commits/main": (200, {"sha": hub_head}) if hub_head else (409, {}),
        f"/api/v1/repos/robot/{name}/branches/main": (200, {"commit": {"id": tea_head}}) if tea_head else (404, {}),
    }


class MirrorTest(unittest.TestCase):
    def setUp(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Servers)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def start(self, arguments, hub, tea, **changes):
        """Args:
            changes: entries of the fake world, or settings when their name is in capitals.

        Returns:
            The exit code and everything that was printed.
        """
        self.server.world = {
            "hub": hub,
            "tea": tea,
            "paths": {},
            "pushes": [],
            "account": {"login": "robot", "owned_private_repos": sum(one["private"] for one in hub)},
            "public": sum(not one["private"] for one in hub),
            "hub_header": None if "--public-only" in arguments else f"token {HUB_KEY}",
            "stubborn": False,
            "limited": None,
            "calls": [],
            "seen": [],
            **{name: value for name, value in changes.items() if name.islower()},
        }
        settings = {
            "GITHUB_USER": "robot",
            "GITHUB_TOKEN": HUB_KEY,
            "GITEA_USER": "robot",
            "GITEA_URL": self.url,
            "GITEA_TOKEN": TEA_KEY,
            **{name: value for name, value in changes.items() if name.isupper()},
        }
        printed = StringIO()
        with (
            mock.patch.object(main, "GITHUB_API", self.url),
            mock.patch.object(main, "load_dotenv"),
            mock.patch.dict(os.environ, settings, clear=True),
            redirect_stdout(printed),
            redirect_stderr(printed),
        ):
            code = main.main(arguments)
        return code, printed.getvalue()

    def calls(self):
        return [(method, name, wanted["private"]) for method, name, wanted in self.server.world["calls"]]


class VisibilityTest(MirrorTest):
    def test_public_becomes_public_and_private_becomes_private(self):
        code, _ = self.start(["mirror"], [source("open"), source("closed", private=True)], [])
        self.assertEqual((0, [("POST", "closed", True), ("POST", "open", False)]), (code, self.calls()))
        self.assertTrue(all(wanted["mirror"] for _, _, wanted in self.server.world["calls"]))

    def test_the_key_goes_to_gitea_only_for_private_repositories(self):
        self.start(["mirror"], [source("open"), source("closed", private=True)], [])
        closed, opened = (wanted for _, _, wanted in self.server.world["calls"])
        self.assertEqual(("robot", HUB_KEY), (closed["auth_username"], closed["auth_password"]))
        self.assertNotIn(HUB_KEY, json.dumps(opened))

    def test_what_became_private_is_hidden_before_anything_else(self):
        hub = [source("a"), source("z", private=True)]
        code, _ = self.start(["mirror"], hub, [copy("z")])
        self.assertEqual((0, [("PATCH", "z", True), ("POST", "a", False)]), (code, self.calls()))
        sent = self.server.world["calls"][0][2]
        self.assertEqual(("robot", HUB_KEY), (sent["mirror_username"], sent["mirror_password"]))

    def test_every_way_to_write_the_address_counts(self):
        for start in ("http://github.com/", "https://www.github.com/", "https://me:key@github.com:443/", "git@github.com:", "ssh://git@ssh.github.com:443/", "https://github.com//"):
            for private in (True, False):
                with self.subTest(start=start, private=private):
                    hub = [source("a", private=True)] if private else []
                    found = [copy("a-copy", original_url=f"{start}robot/a.git")]
                    self.start(["mirror"], hub, found)
                    self.assertIn(("PATCH", "a-copy", True), self.calls())

    def test_a_public_copy_that_is_no_mirror_is_named_and_not_touched(self):
        for action in ("mirror", "check"):
            for hub, wanted in (([], 1), ([source("b")], 0)):
                with self.subTest(action=action, hub=hub):
                    mirrors = [copy("b")] if hub else []
                    once = copy("once", mirror=False, original_url="https://github.com/robot/b")
                    code, printed = self.start([action], hub, [once, *mirrors], paths=heads("b", "1", "1"))
                    self.assertEqual((wanted, []), (code, self.calls()))
                    self.assertEqual(bool(wanted), "once: is a public copy" in printed)

    def test_a_public_mirror_of_an_older_repository_is_hidden(self):
        for age, wanted in ((hours_ago(1), (1, [("PATCH", "a", True)])), (hours_ago(2), (0, []))):
            with self.subTest(age):
                code, _ = self.start(["mirror"], [source("a", created_at=age)], [copy("a", created_at=hours_ago(2.01))])
                self.assertEqual(wanted, (code, self.calls()))

    def test_a_copy_without_a_public_original_is_hidden(self):
        for arguments in (["mirror"], ["mirror", "--public-only"]):
            with self.subTest(arguments):
                code, _ = self.start(arguments, [], [copy("gone")], GITHUB_USER="Robot")
                self.assertEqual((0, [("PATCH", "gone", True)]), (code, self.calls()))
                self.assertNotIn("mirror_password", self.server.world["calls"][0][2])
        code, printed = self.start(["check"], [], [copy("gone")])
        self.assertEqual((1, []), (code, self.calls()))
        self.assertIn("gone: is public on Gitea", printed)

    def test_mirrors_of_others_are_left_alone(self):
        others = [copy("x", original_url="https://github.com/someone/x.git"), copy("own", mirror=False, original_url="")]
        for action in ("mirror", "check"):
            with self.subTest(action):
                code, _ = self.start([action], [], others)
                self.assertEqual((0, []), (code, self.calls()))

    def test_a_new_repository_never_publishes_the_old_one_of_the_same_name(self):
        renamed = [source("a", created_at=hours_ago(1)), source("a-old", private=True)]
        code, printed = self.start(["mirror"], renamed, [copy("a", private=True)], paths=heads("a", "1", "1"))
        self.assertEqual((1, [("POST", "a-old", True)]), (code, self.calls()))
        self.assertIn("older repository", printed)

    def test_a_private_mirror_never_becomes_public(self):
        for action in ("mirror", "check"):
            with self.subTest(action):
                code, printed = self.start([action], [source("a")], [copy("a", private=True)], paths=heads("a", "1", "1"))
                self.assertEqual((1, []), (code, self.calls()))
                self.assertIn("delete it on Gitea", printed)

    def test_a_list_with_gaps_hides_what_is_surely_private_and_nothing_else(self):
        hub = [source("a", private=True), source("new")]
        found = [copy("a"), copy("not-listed")]
        for gap in ({"public": 2}, {"account": {"login": "robot", "owned_private_repos": 2}}, {"account": {"login": "robot"}}):
            with self.subTest(gap):
                code, printed = self.start(["mirror"], hub, [dict(one) for one in found], **gap)
                self.assertEqual((1, [("PATCH", "a", True)]), (code, self.calls()))
                self.assertIn("not-listed: is public on Gitea", printed)

    def test_no_key_for_a_mirror_that_is_fetched_without_https(self):
        found = [copy("a", original_url="http://github.com/robot/a.git")]
        code, printed = self.start(["mirror"], [source("a", private=True)], found)
        self.assertEqual((1, [("PATCH", "a", {"private": True})]), (code, self.server.world["calls"]))
        self.assertIn("without https", printed)

    def test_a_new_mirror_that_came_out_public_is_hidden_at_once(self):
        code, _ = self.start(["mirror"], [source("leaky", private=True)], [])
        self.assertEqual((0, [("POST", "leaky", True), ("PATCH", "leaky", True)]), (code, self.calls()))

    def test_what_could_not_be_hidden_is_never_called_private(self):
        code, printed = self.start(["mirror"], [source("null", private=True)], [copy("null")], paths=heads("null", "1", "0"))
        self.assertEqual(1, code)
        self.assertNotIn("stays private", printed)

    def test_a_server_that_ignores_the_wish_is_reported(self):
        code, _ = self.start(["mirror"], [source("a", private=True)], [], stubborn=True)
        self.assertEqual(1, code)
        code, _ = self.start(["mirror"], [source("a", private=True)], [copy("a")], stubborn=True)
        self.assertEqual(1, code)


class CompleteTest(MirrorTest):
    def test_more_repositories_than_one_page(self):
        hub = [source(f"r{number}") for number in range(230)]
        code, _ = self.start(["mirror"], hub, [copy(f"R{number}", original_url=hub[number]["clone_url"]) for number in range(120)])
        self.assertEqual((0, {f"r{number}" for number in range(120, 230)}), (code, {name for _, name, _ in self.calls()}))

    def test_a_second_run_changes_nothing(self):
        code, _ = self.start(["mirror"], [source("a")], [copy("a")])
        self.assertEqual((0, []), (code, self.calls()))

    def test_another_repository_with_the_name_is_left_alone(self):
        for changes in ({"mirror": False}, {"original_url": "https://me:secret@example.org/a"}):
            for private in (True, False):
                for action in ("mirror", "check"):
                    with self.subTest(changes=changes, private=private, action=action):
                        existing = copy("a", private=private, **changes)
                        code, printed = self.start([action], [source("a")], [existing], paths=heads("a", "1", "1"))
                        self.assertEqual((1, []), (code, self.calls()))
                        self.assertNotIn("secret", printed)

    def test_one_failure_stops_no_other_repository(self):
        hub = [source("moved"), source("refused", private=True), source("silent"), source("z")]
        code, _ = self.start(["mirror"], hub, [])
        self.assertEqual((1, ["moved", "refused", "silent", "z"]), (code, [name for _, name, _ in self.calls()]))
        self.assertNotIn("/elsewhere", self.server.world["seen"])

    def test_repositories_the_key_does_not_show_are_reported(self):
        shown = [source("a", private=True)]
        for account, arguments, wanted in (
            ({"login": "robot", "owned_private_repos": 2}, [], 1),
            ({"login": "robot"}, [], 1),
            ({"login": "robot"}, ["--private", "2"], 1),
            ({"login": "Robot"}, ["--private", "1"], 0),
            ({"login": "robot", "owned_private_repos": 2}, ["--private", "1"], 1),
            ({"login": "someone", "owned_private_repos": 1}, [], 1),
        ):
            with self.subTest(account=account, arguments=arguments):
                paths = heads("a", "1", "1")
                code, _ = self.start(["check", *arguments], shown, [copy("a", private=True)], paths=paths, account=account)
                self.assertEqual(wanted, code)
        code, _ = self.start(["check"], [], [], public=1)
        self.assertEqual(1, code)

    def test_public_only_says_what_it_left_out(self):
        code, printed = self.start(["check", "--public-only"], [], [], GITHUB_TOKEN="")
        self.assertEqual(0, code)
        self.assertIn("private repositories not looked at", printed)


class EmptyTest(MirrorTest):
    def named(self, action, hub_head, pushes):
        empty = copy("a", empty=True)
        code, printed = self.start([action], [source("a")], [empty], paths=heads("a", hub_head, None), pushes=pushes)
        self.assertEqual([], self.calls())
        return code, "raise MIGRATE under [git.timeout]" in printed and "delete the empty mirror" in printed

    def test_an_empty_mirror_of_a_repository_with_commits_is_named_and_not_touched(self):
        early = [{"timestamp": LONG_AGO, "before": main.NO_COMMIT}, {"timestamp": hours_ago(1), "before": "1"}]
        for action in ("mirror", "check"):
            with self.subTest(action):
                self.assertEqual((1, True), self.named(action, "2", early))

    def test_an_empty_mirror_of_an_empty_repository_is_right(self):
        for action in ("mirror", "check"):
            with self.subTest(action):
                self.assertEqual((0, False), self.named(action, None, []))

    def test_a_mirror_that_is_older_than_the_first_commit_only_waits_for_its_next_update(self):
        for action in ("mirror", "check"):
            with self.subTest(action):
                first = [{"timestamp": hours_ago(1), "before": main.NO_COMMIT}]
                self.assertEqual((0, False), self.named(action, "1", first))

    def test_a_first_push_in_the_second_the_mirror_was_made_only_waits(self):
        moment = (datetime.now(UTC) - timedelta(hours=1)).replace(microsecond=0)
        for action in ("mirror", "check"):
            for apart, wanted in ((0, 0), (1, 1)):
                with self.subTest(action=action, apart=apart):
                    empty = copy("a", empty=True, created_at=(moment + timedelta(seconds=apart)).isoformat())
                    first = [{"timestamp": moment.isoformat(), "before": main.NO_COMMIT}]
                    code, _ = self.start([action], [source("a")], [empty], paths=heads("a", "1", None), pushes=first)
                    self.assertEqual(wanted, code)

    def test_a_check_asks_github_only_twice_about_an_empty_mirror(self):
        self.named("check", "1", [{"timestamp": hours_ago(1), "before": main.NO_COMMIT}])
        asked = [path for path in self.server.world["seen"] if path.startswith("/repos/robot/a/")]
        self.assertEqual(["/repos/robot/a/commits/main", "/repos/robot/a/activity"], asked)

    def test_a_mirror_that_stays_empty_after_the_branch_was_made_anew_is_named(self):
        for action in ("mirror", "check"):
            with self.subTest(action):
                anew = [{"timestamp": hours_ago(72), "before": main.NO_COMMIT}]
                self.assertEqual((1, True), self.named(action, "1", anew))


class LimitTest(MirrorTest):
    def test_a_limit_of_gitea_is_not_told_as_the_one_of_github(self):
        paths = heads("a", "1", "1") | {"/api/v1/repos/robot/a/branches/main": (429, {"message": "slow down"})}
        code, printed = self.start(["check"], [source("a")], [copy("a")], paths=paths)
        self.assertEqual(1, code)
        self.assertIn("slow down", printed)
        self.assertNotIn("rate limit of GitHub", printed)

    def test_a_rate_limit_is_told_with_what_raises_it(self):
        for status in (403, 429):
            for arguments, wanted in (([], "for this GITHUB_TOKEN"), (["--public-only"], "a GITHUB_TOKEN that can only read raises it")):
                with self.subTest(status=status, arguments=arguments):
                    code, printed = self.start(["check", *arguments], [source("a")], [copy("a")], limited=status)
                    self.assertEqual((1, []), (code, self.calls()))
                    self.assertIn(wanted, printed)

    def test_another_refusal_is_no_rate_limit(self):
        paths = heads("a", "1", "1") | {"/repos/robot/a/commits/main": (403, {"message": "Resource not accessible"})}
        code, printed = self.start(["check"], [source("a")], [copy("a")], paths=paths)
        self.assertEqual(1, code)
        self.assertIn("Resource not accessible", printed)
        self.assertNotIn("rate limit", printed)


class CheckTest(MirrorTest):
    def check(self, tea, paths, pushes, *arguments):
        code, _ = self.start(["check", *arguments], [source("a")], tea, paths=paths, pushes=pushes)
        self.assertEqual([], self.calls())
        return code

    def test_only_a_right_mirror_passes(self):
        for name, tea, paths, wanted in (
            ("equal", [copy("a")], heads("a", "1", "1"), 0),
            ("both empty", [copy("a")], heads("a", None, None), 0),
            ("missing", [], heads("a", "1", "1"), 1),
            ("private", [copy("a", private=True)], heads("a", "1", "1"), 1),
            ("never fetched", [copy("a")], heads("a", "1", None), 1),
            ("old", [copy("a")], heads("a", "1", "0"), 1),
            ("GitHub hides it", [copy("a")], {}, 1),
        ):
            with self.subTest(name):
                self.assertEqual(wanted, self.check(tea, paths, []))

    def test_only_pushes_of_the_last_day_may_be_missing(self):
        pushes = [
            {"timestamp": hours_ago(1), "before": "new"},
            {"timestamp": hours_ago(20), "before": "yesterday"},
            {"timestamp": hours_ago(30), "before": "old"},
        ]
        for held, wanted in (("new", 0), ("yesterday", 0), ("old", 1), ("another", 1), (None, 1)):
            with self.subTest(held):
                self.assertEqual(wanted, self.check([copy("a")], heads("a", "2", held), pushes))
        self.assertEqual(0, self.check([copy("a")], heads("a", "2", "old"), pushes, "--max-age", "40"))
        first = [{"timestamp": hours_ago(1), "before": main.NO_COMMIT}]
        self.assertEqual(0, self.check([copy("a")], heads("a", "2", None), first))
        self.assertEqual(1, self.check([copy("a")], heads("a", "2", "old"), first))

    def test_the_real_default_branch_is_compared(self):
        for held, wanted in (("1", 0), ("0", 1)):
            with self.subTest(held):
                paths = {
                    "/repos/robot/a/commits/feat/x#2": (200, {"sha": "1"}),
                    "/api/v1/repos/robot/a/branches/feat/x#2": (200, {"commit": {"id": held}}),
                }
                code, _ = self.start(["check"], [source("a", default_branch="feat/x#2")], [copy("a")], paths=paths)
                self.assertEqual(wanted, code)


class KeyTest(MirrorTest):
    def test_no_message_shows_a_key_or_a_part_of_it(self):
        _, printed = self.start(["mirror"], [source("refused", private=True)], [])
        self.assertIn("***", printed)
        self.assertNotIn("hub", printed.replace("GitHub", ""))

    def test_an_answer_that_repeats_both_keys_is_masked(self):
        _, printed = self.start(["mirror"], [source("echo", private=True)], [])
        self.assertIn("***", printed)
        self.assertNotIn(HUB_KEY, printed)
        self.assertNotIn(TEA_KEY, printed)

    def test_a_password_file_of_the_computer_never_replaces_the_key(self):
        with tempfile.TemporaryDirectory() as folder:
            file = Path(folder, "netrc")
            file.write_text("machine 127.0.0.1 login other password other\n", encoding="utf-8")
            code, _ = self.start(["check"], [source("a")], [copy("a")], paths=heads("a", "1", "1"), NETRC=str(file))
        self.assertEqual(0, code)

    def test_a_proxy_never_sees_the_key_for_this_computer(self):
        for address in (self.url, self.url.upper()):
            with self.subTest(address):
                code, output = self.start([], [source("box")], [], GITEA_URL=address, HTTP_PROXY="http://127.0.0.1:1")
                self.assertEqual(0, code, output)

    def test_a_key_with_a_line_break_is_cleaned_or_refused_unseen(self):
        code, _ = self.start(["mirror"], [], [], GITEA_TOKEN=f"{TEA_KEY}\n")
        self.assertEqual(0, code)
        code, printed = self.start(["mirror"], [], [], GITHUB_TOKEN=f"{HUB_KEY}\nmore")
        self.assertEqual(2, code)
        self.assertIn("GITHUB_TOKEN", printed)
        self.assertNotIn(HUB_KEY, printed)

    def test_settings_that_are_missing_or_unsafe_are_refused(self):
        addresses = ("", "http://git.example.org", "https://me:secret@git.example.org", "https://git:secret", "https://[::1", "git")
        for changes in ({"GITHUB_TOKEN": ""}, *({"GITEA_URL": address} for address in addresses)):
            with self.subTest(changes):
                code, printed = self.start(["check"], [], [], **changes)
                self.assertEqual(2, code)
                self.assertIn(next(iter(changes)), printed)
                self.assertNotIn("secret", printed)

    def test_a_server_that_does_not_answer_is_no_success(self):
        code, _ = self.start(["check"], [], [], GITEA_URL="http://127.0.0.1:1")
        self.assertEqual(1, code)


if __name__ == "__main__":
    unittest.main()
