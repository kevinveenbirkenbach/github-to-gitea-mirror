#!/usr/bin/env python3
"""Mirror every GitHub repository of one user to Gitea, public ones public and private ones private.

Args:
    mirror: create what is missing and correct the visibility (the default)
    check: change nothing, name everything that is wrong

Environment, also read from a file named .env:
    GITHUB_USER, GITEA_USER, GITEA_URL, GITEA_TOKEN
    GITHUB_TOKEN: reads the private repositories; needed unless --public-only is given

Exit codes:
    0 nothing is wrong, 1 something is wrong, 2 the settings are incomplete
"""

import argparse
import os
import sys
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from urllib.parse import quote, urlsplit

import requests
from dotenv import load_dotenv

GITHUB_API = "https://api.github.com"
GITHUB_PAGE = {"per_page": 100}
GITEA_PAGE = {"limit": 50}
SECONDS = 60
MIGRATE_SECONDS = 1800
LONGEST_MESSAGE = 400
NO_COMMIT = "0" * 40
CLOCKS_DIFFER = timedelta(minutes=5)
SAME_SECOND = timedelta(seconds=1)
KEYS = ("GITEA_TOKEN", "GITHUB_TOKEN")


class Problem(Exception):
    pass


def limited(answer):
    return answer.status_code in (403, 429) and answer.headers.get("X-RateLimit-Remaining") == "0"


class Api:
    def __init__(self, base, key):
        self.base = base
        self.key = key
        self.session = requests.Session()
        self.session.auth = self.sign
        self.proxies = {"no_proxy": "*"} if urlsplit(base).scheme == "http" else None

    def sign(self, request):
        if self.key:
            request.headers["Authorization"] = f"token {self.key}"
        return request

    def call(self, method, path, absent, **options):
        """Args:
            absent: the status codes that mean there is no such thing.

        Returns:
            The answer, None for a status in absent.
        """
        options = {"timeout": SECONDS, "proxies": self.proxies, **options}
        answer = self.session.request(method, self.base + path, allow_redirects=False, **options)
        if answer.status_code in absent:
            return None
        if self.base == GITHUB_API and limited(answer):
            raise Problem(
                "the rate limit of GitHub is reached for this GITHUB_TOKEN; run it again in an hour"
                if self.key
                else "the rate limit of GitHub is reached; a GITHUB_TOKEN that can only read raises it, so set one and leave --public-only out, or run it again in an hour"
            )
        if answer.status_code >= 300:
            raise Problem(f"{method} {path} answers {answer.status_code}: {answer.text}")
        return answer.json()

    def pages(self, path, params):
        found, page = [], 1
        while batch := self.call("GET", path, (), params={**params, "page": page}):
            found += batch
            page += 1
        return found


def address(url):
    """Returns: host and path of a repository, the same for every way to write them and without a key."""
    if "://" not in url:
        url = "ssh://" + url.replace(":", "/", 1)
    parts = urlsplit(url)
    host = (parts.hostname or "").removeprefix("www.").removeprefix("ssh.")
    return "/".join([host, *filter(None, parts.path.split("/"))]).lower().removesuffix(".git")


def moment(text):
    return datetime.fromisoformat(text)


def older(source, copy):
    return moment(copy["created_at"]) < moment(source["created_at"]) - CLOCKS_DIFFER


def foreign(source, copy):
    """Returns: why this repository on Gitea is not the mirror of source, or None."""
    if not copy["mirror"]:
        return "a repository with this name exists on Gitea and is no mirror; rename it there"
    if address(copy["original_url"]) != address(source["clone_url"]):
        return f"the mirror on Gitea copies {address(copy['original_url'])}; rename it there"
    if older(source, copy):
        return "the mirror on Gitea holds an older repository of the same name; rename it there"
    if copy["private"] and not source["private"]:
        return "is public on GitHub now, but the mirror may hold a key and private commits; delete it on Gitea and run mirror again"
    return None


def listed_by_github(github, user, private):
    """Args:
        private: how many private repositories there are at least, None to take the number GitHub names.

    Returns:
        The repositories of the user, without a key only the public ones, and what is missing in the list or None.
    """
    short = None
    if github.key:
        account = github.call("GET", "/user", ())
        if account["login"].lower() != user.lower():
            raise Problem(f"GITHUB_TOKEN belongs to {account['login']}, not to {user}; use a key of {user}")
        listed = github.pages("/user/repos", {**GITHUB_PAGE, "affiliation": "owner"})
        known = [number for number in (account.get("owned_private_repos"), private) if number is not None]
        found = sum(one["private"] for one in listed)
        if not known:
            short = "GITHUB_TOKEN does not tell how many private repositories there are; name the number with --private"
        elif found < max(known):
            short = f"GITHUB_TOKEN shows {found} of {max(known)} private repositories; allow it to read all of them"
    else:
        listed = github.pages(f"/users/{user}/repos", {**GITHUB_PAGE, "type": "owner"})
    expected = github.call("GET", f"/users/{user}", ())["public_repos"]
    found = sum(not one["private"] for one in listed)
    if found < expected:
        short = f"GitHub lists {found} of {expected} public repositories; run it again later"
    return listed, short


@dataclass
class Sync:
    """Args:
        user: the owner on Gitea.
        login: the user name and the key with which Gitea reads private repositories from GitHub.
        oldest: a mirror may lack only what was pushed to GitHub after this moment.
        sources: the repositories on GitHub.
        copies: the repositories on Gitea.
    """

    github: Api
    gitea: Api
    user: str
    login: tuple
    oldest: datetime
    sources: list
    copies: list

    def exposed(self, copy):
        """Returns: whether the whole world can read here what GitHub does not show to it."""
        if copy["private"] or not address(copy["original_url"]).startswith(f"github.com/{self.login[0].lower()}/"):
            return False
        source = self.source_of(copy)
        return source is None or source["private"] or older(source, copy)

    def source_of(self, copy):
        wanted = address(copy["original_url"])
        return next((one for one in self.sources if address(one["clone_url"]) == wanted), None)

    def copy_of(self, source):
        return next((one for one in self.copies if one["name"].lower() == source["name"].lower()), None)

    def hide(self, copy):
        """Returns: what was done. Gitea gets the key only for a private repository that it fetches over https."""
        source = self.source_of(copy)
        needs_key = source is not None and source["private"]
        is_safe = urlsplit(copy["original_url"]).scheme == "https"
        key = {"mirror_username": self.login[0], "mirror_password": self.login[1]} if needs_key and is_safe else {}
        changed = self.gitea.call("PATCH", f"/repos/{self.user}/{copy['name']}", (), json={"private": True, **key})
        if not changed or not changed["private"]:
            raise Problem("Gitea did not make it private; do it there by hand")
        copy["private"] = True
        if needs_key and not is_safe:
            raise Problem("is private now, but Gitea fetches it without https and gets no key; delete it there and run it again")
        return "is private now"

    def create(self, source):
        wanted = {
            "clone_addr": source["clone_url"],
            "mirror": True,
            "private": source["private"],
            "repo_name": source["name"],
            "repo_owner": self.user,
            "service": "git",
        }
        if source["private"]:
            wanted |= {"auth_username": self.login[0], "auth_password": self.login[1]}
        made = self.gitea.call("POST", "/repos/migrate", (), timeout=MIGRATE_SECONDS, json=wanted)
        if source["private"] and not made["private"]:
            self.hide(made)
        elif made["private"] != source["private"]:
            raise Problem("Gitea made the new mirror private; its settings seem to forbid public ones")
        return f"is mirrored now, {'private' if source['private'] else 'public'}"

    def mirror(self, source):
        """Returns: what was done, or None when nothing was to do."""
        copy = self.copy_of(source)
        if copy is None:
            return self.create(source)
        if reason := foreign(source, copy) or self.cut_short(source, copy):
            raise Problem(reason)
        return None

    def head(self, source):
        path = f"/repos/{source['full_name']}/commits/{quote(source['default_branch'], safe='/')}"
        found = self.github.call("GET", path, (409,))
        return found and found["sha"]

    def held(self, source, copy):
        path = f"/repos/{self.user}/{copy['name']}/branches/{quote(source['default_branch'], safe='/')}"
        found = self.gitea.call("GET", path, (404, 409))
        return found and found["commit"]["id"]

    def check(self, source):
        copy = self.copy_of(source)
        if copy is None:
            raise Problem("has no mirror; run mirror")
        if reason := foreign(source, copy) or self.cut_short(source, copy):
            raise Problem(reason)
        if copy["empty"]:
            return
        held = self.held(source, copy)
        if self.head(source) != held and not self.late(source, held):
            raise Problem("is out of date; look at its mirror settings on Gitea, the key for GitHub may have expired")

    def stood_before(self, source, since):
        params = {**GITHUB_PAGE, "ref": f"refs/heads/{source['default_branch']}"}
        pushes = self.github.call("GET", f"/repos/{source['full_name']}/activity", (), params=params)
        return [one["before"] for one in pushes if moment(one["timestamp"]) > since]

    def late(self, source, held):
        """Returns: whether the mirror stands where the branch stood before a push that is newer than oldest."""
        return (held or NO_COMMIT) in self.stood_before(source, self.oldest)

    def cut_short(self, source, copy):
        since = max(moment(copy["created_at"]) - SAME_SECOND, self.oldest)
        if not copy["empty"] or self.head(source) is None or NO_COMMIT in self.stood_before(source, since):
            return None
        return (
            "is empty on Gitea and has commits on GitHub, so its first copy was cut short; when Gitea copies it no more, "
            "raise MIGRATE under [git.timeout] in app.ini of the server, delete the empty mirror on Gitea and run mirror again"
        )


def run(options, settings, say):
    """Returns: the number of problems."""
    key = None if options.public_only else settings["GITHUB_TOKEN"]
    github = Api(GITHUB_API, key)
    gitea = Api(settings["GITEA_URL"].rstrip("/") + "/api/v1", settings["GITEA_TOKEN"])
    user, owner = settings["GITHUB_USER"], settings["GITEA_USER"]
    sources, short = listed_by_github(github, user, options.private)
    copies = gitea.pages(f"/users/{owner}/repos", GITEA_PAGE)
    oldest = datetime.now(UTC) - timedelta(hours=options.max_age)
    sync = Sync(github, gitea, owner, (user, key), oldest, sources, copies)
    wrong = set()

    def report(name, problem):
        wrong.add(name)
        say(f"{name}: {problem}", sys.stderr)

    def step(name, action, thing):
        try:
            if done := action(thing):
                say(f"{name}: {done}", sys.stdout)
        except (Problem, requests.RequestException) as problem:
            report(name, problem)

    for copy in filter(sync.exposed, copies):
        if short and sync.source_of(copy) is None:
            report(copy["name"], "is public on Gitea and missing in the incomplete list from GitHub; look whether it may stay public")
        elif not copy["mirror"]:
            report(copy["name"], "is a public copy on Gitea of what is not public on GitHub; make it private there")
        elif options.action == "mirror":
            step(copy["name"], sync.hide, copy)
        else:
            report(copy["name"], "is public on Gitea and not on GitHub; run mirror")
    if short:
        raise Problem(short)
    for source in sorted(sources, key=lambda one: one["name"]):
        step(source["name"], sync.mirror if options.action == "mirror" else sync.check, source)
    left_out = ", private repositories not looked at" if options.public_only else ""
    say(f"{len(sources)} repositories on GitHub, {len(wrong)} with a problem{left_out}", sys.stdout)
    return len(wrong)


def unsafe(gitea_url):
    """Returns: why no key may be sent to this address, or None."""
    try:
        url = urlsplit(gitea_url)
        named = url.hostname and (url.port or True)
    except ValueError:
        named = False
    if not named or "@" in url.netloc:
        return "GITEA_URL is no plain address; write it like https://git.example.org, without a user name or a password"
    if url.scheme != "https" and url.hostname not in ("localhost", "127.0.0.1", "::1"):
        return "GITEA_URL does not start with https://, so the keys could be read on the way; use the https address"
    return None


def refusal(settings, needed):
    """Returns: what is wrong with the settings, or None."""
    if missing := [name for name in needed if not settings[name]]:
        return f"not set: {', '.join(missing)}; set it in the environment or in .env"
    if broken := [name for name in needed if not settings[name].isascii() or len(settings[name].split()) != 1]:
        return f"not one word of plain letters: {', '.join(broken)}; copy it again"
    return unsafe(settings["GITEA_URL"])


def main(arguments):
    parser = argparse.ArgumentParser(description="Mirror the GitHub repositories of one user to Gitea.")
    parser.add_argument("action", nargs="?", choices=("mirror", "check"), default="mirror")
    parser.add_argument("--public-only", action="store_true", help="leave the private repositories out")
    parser.add_argument("--private", type=int, help="how many private repositories there are at least, when the key does not tell")
    parser.add_argument("--max-age", type=int, default=24, help="hours a mirror may lag behind GitHub (check)")
    options = parser.parse_args(arguments)
    load_dotenv()
    needed = ["GITHUB_USER", "GITEA_USER", "GITEA_URL", "GITEA_TOKEN"] + ([] if options.public_only else ["GITHUB_TOKEN"])
    settings = {name: os.environ[name].strip() if name in os.environ else "" for name in needed}
    keys = [settings[name] for name in KEYS if name in needed and settings[name]]

    def say(text, stream):
        for key in keys:
            text = text.replace(key, "***")
        print(text[:LONGEST_MESSAGE], file=stream)

    if reason := refusal(settings, needed):
        say(reason, sys.stderr)
        return 2
    try:
        return 1 if run(options, settings, say) else 0
    except (Problem, requests.RequestException) as problem:
        say(str(problem), sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
