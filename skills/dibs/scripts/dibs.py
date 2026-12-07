#!/usr/bin/env python3
"""dibs: is someone already working on this?

One set of facts, read from GitHub, used on both sides of a contribution:

  check   Before you start on an issue: open pull requests that already address it, people who
          said they would take it, assignees, and what the project's guides say about AI.
  pr      When a pull request arrives: does it duplicate an earlier one, or take an issue someone
          else claimed? Used by the GitHub Action; ``--dry-run`` prints instead of posting.

dibs reports facts from the issue and pull request history. It never guesses whether a person
or a model wrote something.

Standard library only. A token (GITHUB_TOKEN, GH_TOKEN, or a logged-in ``gh``) raises the API
limit from 60 to 5000 requests an hour; without one, ``check`` costs about 4 requests.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass, field

__version__ = "1.2.0"

API = os.environ.get("GITHUB_API_URL", "https://api.github.com").rstrip("/")
RAW = "https://raw.githubusercontent.com"
MARKER = "<!-- dibs -->"

GO, ASK, STOP = "GO", "ASK", "STOP"
EXIT = {GO: 0, ASK: 1, STOP: 2}

# Someone saying they will do the work. Questions count ("can I take this?"): the asker is
# waiting on an answer, and a second person starting meanwhile is exactly the collision.
_I_WOULD = r"""\b(?:i'?d|i\s+would|i'?ll|i\s+will|i\s+can(?!'?t|not)|i\s+could|i\s+want|i\s+wish|i\s+plan|
    (?:i'?m|i\s+am)\s+(?:(?!not\b)\w+\s+)?(?:going|happy|glad|willing|ready|keen|planning|hoping|interested)|
    let\s+me|(?:can|could|may|should|shall)\s+i|(?:mind|ok|okay)\s+if\s+i)\b"""
# Between "I" and the work, any words but those that leave it to someone else or put it off, as in
# "I'd love to see someone fix this", "can I ask who is working on this?" and "I'll wait until you fix it".
_GAP = r"""(?:(?!\b(?:see|some(?:one|body)|any(?:one|body)|you|they|we|who|how|if|whether|once|until|before|after|
    when|not|know|ask|hear|wait\w*|let|have|bet|suggest|recommend|prefer|rather|think|confirm|trouble|unable)\b)
    [^.?!\n]){0,80}?"""
_THIS = r"""(?:(?:this|it|that|these|the\s+(?:issue|bug|feature|task|change|problem|ticket)|issue\s+\#?\d+|\#\d+)\b
    (?!\s+(?:by|with|using|into|further|approach|opportunity|project|locally|in\s+my|for\s+my|as\s+(?:an\s+)?example)\b)
  | (?:item|part|task|step|phase)\s+\d)"""
_WORK = rf"""(?:work(?:ing)?\s+(?:up)?on\s+(?!my\b|our\b|your\b|an?other\b|something\s+else\b)
  | (?:tak(?:e|ing)(?:\s+(?:on|up|over))?|pick(?:ing)?(?:\s+up)?|tackl(?:e|ing)|grab(?:bing)?|handl(?:e|ing)|
       implement(?:ing)?|address(?:ing)?|(?:re)?solv(?:e|ing)|fix(?:ing)?|contribut(?:e|ing)\s+(?:to|on|in|for)|deal(?:ing)?\s+with|
       take\s+care\s+of|claim(?:ing)?(?!\s+that\b))\s+{_THIS}
  | claim(?:ing)?\s+(?:\d|the\b) | start(?:ing)?\s+on\s | contribut(?:e|ing)\s+an?\s | (?:take|have)\s+a\s+(?:stab|crack|shot|go|knock)\s+at\b
  | (?<=to\s)take\s+the\s+(?!opportunity|time|chance|lead\b|liberty))"""
_PR = r"""(?:(?:submit(?:ting)?|open(?:ing)?|send(?:ing)?|rais(?:e|ing)|creat(?:e|ing)|mak(?:e|ing)|fil(?:e|ing)|
    prepar(?:e|ing)|push(?:ing)?|put(?:ting)?\s+(?:up|together|in)|writ(?:e|ing)|contribut(?:e|ing))\s+(?:an?|the|my)\s+
    (?:[\w-]+\s+){0,3}?(?:prs?|pull\s+requests?|patch|fix)\b(?!\s+(?:body|description|title)))"""
_START = r"(?:^[ \t]{0,9}|[.!?:;,–—]\s{1,9}|\s-\s)"
CLAIM = re.compile(
    rf"""
    # I'd like to work on this; can I take it? I'm happy to open a PR
    {_I_WOULD} {_GAP} \b(?:{_WORK}|{_PR})
    # The same without "I": Happy to take this. Will open a PR
  | (?:{_START}|\band\s+) (?:(?:happy|glad|willing|would\s+(?:like|love))\s+to|will(?:\s+be)?(?:\s+\w+ly)?)\s+(?:{_WORK}|{_PR}|implement\b)
    # Claiming this; I'm already working on it
  | (?:{_START}(?:also\s+)?|\b(?:i'?m|i\s+am)\s+(?:(?:also|already|currently|now|still|actively|just)\s+){{0,2}})
    (?:working\s+(?:up)?on|taking|claiming|tackling|grabbing|picking(?:\s+up)?|starting(?:\s+work)?\s+on)
    \s+(?:{_THIS}|a\s+(?:fix|pr|patch)\b)(?!\s+(?:is|would|will|needs|requires|means|seems)\b)
  | {_START}(?:claiming\s+(?!that\b|to\b)|picked\s+(?:(?:this|it)\s+)?up\b|taking\s+(?:an?|the|one|\d+)\s+(?:[\w-]+\s+){{0,3}}?(?:batch|files?|part|portion|half|slice)\b)
  | \b(?:i'?m|i\s+am)\s+(?:\w+\s+)?(?:fixing\s+{_THIS}|working\s+on\s+(?:adding|fixing|implementing|improving|updating|removing)\b)
  | \b(?:i'?d|i\s+would|i\s+want|can\s+i|could\s+i|may\s+i)\b {_GAP} \bgive\s+(?:this|it)(?:\s+\w+)?\s+a\s+(?:try|shot|go)\b
    # I've started on this; I have a fix ready; PR coming
  | \bi(?:'ve|\s+have)?\s+(?:already\s+|just\s+)?started\s+(?:work(?:ing)?\s+)?on\s+(?:{_THIS}|a\s+(?:fix|pr|patch)\b)
  | \bi(?:'ve|\s+have)\s+(?:(?:got|already)\s+)?(?:prepared\s+a\s+(?:fix|patch|pr)\b
      |a\s+(?:\w+\s+){{0,2}}?(?:fix|patch|pr|pull\s+request|branch)\s+(?:ready|locally|almost|in\s+progress|coming)\b)
  | \bprs?\s+(?:is\s+)?(?:incoming|coming|shortly|on\s+the\s+way|to\s+follow)\b
    # Please assign this issue to me; can I be assigned?
  | \bassign(?:ed)?\b[^.?!\n]{{0,40}}?\bto\s+me\b | \bassign\s+(?:it\s+|this\s+)?me\b
  | \bi(?:'ve|'ll|\s+have|\s+will)?\s+(?:just\s+)?assign(?:ed)?\s+myself\b
  | \b(?:can|could|may)\s+i\b[^.?!\n]{{0,20}}?\b(?:be|get)\b[^.?!\n]{{0,20}}?\bassigned\b
  | \bhas\s+applied\s+to\s+work\s+on\s+this\b
    # Commands that some projects' bots understand, and short answers
  | ^[ \t]{{0,9}}/(?:assign|take|claim|attempt)\b(?!\s+@) | ^[ \t]{{0,9}}@rustbot\s+claim\b | \A\W*(?:take|claim|dibs)\W*\Z
  | (?:{_START}|\b(?:i'?m|i\s+am)\s+)on\s+it\b | \b(?:call(?:ing)?\s+dibs|dibs\s+on)\b
    """,
    re.IGNORECASE | re.VERBOSE | re.MULTILINE,
)
# The same person later letting it go.
RELEASE = re.compile(
    r"""
    \bunassign\s+me\b | ^[ \t]{0,9}/(?:unassign|unclaim|release)\b | \breleas(?:e|ing)\s+(?:this|my)\s+claim\b
  | \bleav(?:e|ing)\s+(?:this|it)\s+(?:to|for)\s+(?:some(?:one|body)|others?|another)\b
  | \b(?:can'?t|cannot|won'?t|will\s+not|no\s+longer|(?:not\s+|un)able\s+to)\b[^.\n]{0,30}\b(?:work\s+on|continue|finish|take|do)\b
  | \bfeel\s+free\s+to\s+(?:take|pick|work)
  | \bdropping\s+(?:this|it)\b
  | \b(?:i'?m|i\s+am)\s+not\s+working\s+on\s+(?:this|it)
  | \bsomeone\s+else\s+can\s+(?:take|pick)
    """,
    re.IGNORECASE | re.VERBOSE | re.MULTILINE,
)
# Closing keywords GitHub itself understands, and plain references.
CLOSING = re.compile(r"\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\b\s*:?\s*(?:([\w.-]+/[\w.-]+))?#(\d+)", re.I)
HASH_REF = re.compile(r"(?<![\w/])(?:([\w.-]+/[\w.-]+))?#(\d+)\b")
URL_REF = re.compile(r"https://github\.com/([\w.-]+/[\w.-]+)/(?:issues|pull)/(\d+)")

# Words that mark a passage about AI in a project's guides. "AI" and "LLM" are matched with
# their case, so "ai" inside other words never counts.
AI_WORDS_CASED = re.compile(r"\b(?:AI|A\.I\.|LLMs?|GenAI|GPT(?:-\d+)?)\b")
AI_WORDS = re.compile(
    r"\b(?:artificial\s+intelligence|large\s+language\s+models?|generative|machine[- ]generated|"
    r"ai[- ](?:generated|assisted|written|tools?)|copilot|chatgpt|claude|gemini|cursor|"
    r"coding\s+agents?|autonomous\s+agents?|vibe[- ]cod\w*|generated[- ]by|assisted[- ]by)\b",
    re.I,
)
GUIDE_PATHS = [
    "AI_POLICY.md", ".github/AI_POLICY.md", "docs/AI_POLICY.md", "AI_CONTRIBUTING.md",
    "CONTRIBUTING.md", ".github/CONTRIBUTING.md", "docs/CONTRIBUTING.md", "CONTRIBUTING.rst",
]
TEMPLATE_PATHS = [
    ".github/pull_request_template.md", ".github/PULL_REQUEST_TEMPLATE.md",
    "PULL_REQUEST_TEMPLATE.md", "docs/pull_request_template.md",
]
STOP_LABELS = {"wontfix", "won't fix", "invalid", "duplicate", "not planned"}
ASK_LABELS = {"needs triage", "needs-triage", "triage", "needs discussion", "needs design",
              "blocked", "on hold", "awaiting decision", "question"}
WELCOME_LABELS = {"good first issue", "help wanted", "contributions welcome", "up for grabs"}
# Signals about the author rather than the work. They are never posted on the pull request: they go
# to the run's log and job summary, and the `signals` output, for maintainers who turned them on.
PRIVATE_KINDS = {"burst"}


# ---------------------------------------------------------------------------------- GitHub API

class GitHubError(RuntimeError):
    pass


def find_token() -> str | None:
    for name in ("GITHUB_TOKEN", "GH_TOKEN"):
        if os.environ.get(name):
            return os.environ[name]
    gh = shutil.which("gh")
    if gh:
        try:
            out = subprocess.run([gh, "auth", "token"], capture_output=True, text=True, timeout=10)
            if out.returncode == 0 and out.stdout.strip():
                return out.stdout.strip()
        except (OSError, subprocess.SubprocessError):
            pass
    return None


class GitHub:
    def __init__(self, token: str | None = None):
        self.token = token
        self.calls = 0

    def request(self, method: str, url: str, body: dict | None = None):
        if not url.startswith("http"):
            url = API + url
        headers = {"Accept": "application/vnd.github+json", "User-Agent": f"dibs/{__version__}",
                   "X-GitHub-Api-Version": "2022-11-28"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        data = json.dumps(body).encode() if body is not None else None
        if data is not None:
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        self.calls += 1
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                raw = resp.read()
                return (json.loads(raw) if raw else None), resp.headers
        except urllib.error.HTTPError as err:
            if err.code in (403, 429) and err.headers.get("X-RateLimit-Remaining") == "0":
                reset = dt.datetime.fromtimestamp(int(err.headers.get("X-RateLimit-Reset", "0")))
                hint = "" if self.token else (" Without a token GitHub allows 60 requests an hour; set GITHUB_TOKEN "
                                              "or run `gh auth login`.")
                raise GitHubError(f"GitHub API rate limit reached; it resets at {reset:%H:%M}.{hint}") from None
            if err.code == 404:
                raise GitHubError(f"not found: {url}") from None
            detail = err.read().decode(errors="replace")[:300]
            raise GitHubError(f"GitHub API {err.code} for {method} {url}: {detail}") from None
        except urllib.error.URLError as err:
            raise GitHubError(f"could not reach GitHub: {err.reason}") from None

    def get(self, path: str, params: dict | None = None):
        url = path + ("?" + urllib.parse.urlencode(params) if params else "")
        return self.request("GET", url)[0]

    def paged(self, path: str, params: dict | None = None, limit: int = 500) -> list:
        params = dict(params or {}, per_page=100)
        url = path + "?" + urllib.parse.urlencode(params)
        items: list = []
        while url and len(items) < limit:
            data, headers = self.request("GET", url)
            items.extend(data if isinstance(data, list) else data.get("items", []))
            url = _next_link(headers.get("Link", ""))
        return items[:limit]

    def raw(self, repo: str, path: str) -> str | None:
        """A file from the default branch, without spending API quota."""
        url = f"{RAW}/{repo}/HEAD/{urllib.parse.quote(path)}"
        req = urllib.request.Request(url, headers={"User-Agent": f"dibs/{__version__}"})
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                return resp.read().decode("utf-8", errors="replace")
        except (urllib.error.HTTPError, urllib.error.URLError):
            return None


def _next_link(link: str) -> str | None:
    for part in link.split(","):
        if 'rel="next"' in part:
            return part[part.index("<") + 1:part.index(">")]
    return None


# --------------------------------------------------------------------------------------- facts

def parse_time(text: str | None) -> dt.datetime | None:
    if not text:
        return None
    return dt.datetime.fromisoformat(text.replace("Z", "+00:00"))


def now() -> dt.datetime:
    fixed = os.environ.get("DIBS_NOW")  # tests pin the clock
    return parse_time(fixed) if fixed else dt.datetime.now(dt.timezone.utc)


def days_between(a: dt.datetime, b: dt.datetime) -> float:
    return abs((b - a).total_seconds()) / 86400


def is_bot(user: dict | None) -> bool:
    if not user:
        return True
    return user.get("type") == "Bot" or user.get("login", "").endswith("[bot]")


def readable(text: str | None) -> str:
    """Comment text as people read it: no HTML comments (templates hide example lines there) or quotes."""
    text = re.sub(r"<!--.*?-->", "", text or "", flags=re.S)
    return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith(">"))


def strip_noise(text: str | None) -> str:
    """``readable`` text without code, so names in code (``.claude/``, ``fix_it()``) never match a phrase.

    Curly apostrophes become straight ones, so "I’d" typed on a phone reads like "I'd".
    """
    text = re.sub(r"```.*?```", "", readable(text), flags=re.S)
    return re.sub(r"`[^`\n]*`", "", text).replace("’", "'")


def snippet(text: str, width: int = 140) -> str:
    flat = re.sub(r"\s+", " ", text).strip()
    return flat if len(flat) <= width else flat[:width - 1].rstrip() + "…"


def quote(text: str) -> str:
    """Someone's words as inline code, where GitHub notifies nobody they name and links no number they mention."""
    return "`" + snippet(text).replace("`", "'") + "`"


@dataclass
class Claim:
    login: str
    at: str
    text: str
    url: str
    released: bool = False


@dataclass
class LinkedPR:
    number: int
    login: str
    state: str          # open, closed or merged
    draft: bool
    created_at: str
    title: str
    url: str
    repo: str


@dataclass
class IssueFacts:
    repo: str
    number: int
    title: str
    state: str
    author: str
    url: str
    labels: list[str] = field(default_factory=list)
    assignees: list[str] = field(default_factory=list)
    claims: list[Claim] = field(default_factory=list)
    prs: list[LinkedPR] = field(default_factory=list)


def find_claims(comments: list[dict]) -> list[Claim]:
    """Claims in comment order; a later release by the same person marks their claim released."""
    claims: list[Claim] = []
    for c in comments:
        if is_bot(c.get("user")):
            continue
        login = c["user"]["login"]
        body = strip_noise(c.get("body"))
        if RELEASE.search(body):
            for claim in claims:
                if claim.login == login:
                    claim.released = True
            continue
        m = CLAIM.search(body)
        if m:
            claims.append(Claim(login, c["created_at"], snippet(readable(c.get("body"))), c.get("html_url", "")))
    return claims


def standing_claims(claims: list[Claim], before: dt.datetime | None = None) -> list[Claim]:
    """Each person's latest claim that they have not let go, made by ``before`` if given."""
    return list({c.login: c for c in claims
                 if not c.released and (before is None or parse_time(c.at) <= before)}.values())


def linked_prs(timeline: list[dict], repo: str) -> list[LinkedPR]:
    """Pull requests that mention the issue, from its timeline's cross-reference events."""
    seen: dict[str, LinkedPR] = {}
    for event in timeline:
        if event.get("event") != "cross-referenced":
            continue
        src = (event.get("source") or {}).get("issue") or {}
        if "pull_request" not in src:
            continue
        src_repo = src.get("repository", {}).get("full_name") or _repo_from_url(src.get("html_url", "")) or repo
        merged = bool((src.get("pull_request") or {}).get("merged_at"))
        state = "merged" if merged else src.get("state", "open")
        key = f"{src_repo}#{src['number']}"
        seen[key] = LinkedPR(src["number"], (src.get("user") or {}).get("login", "?"), state,
                             bool(src.get("draft")), src.get("created_at", ""), src.get("title", ""),
                             src.get("html_url", ""), src_repo)
    return sorted(seen.values(), key=lambda p: p.created_at)


def _repo_from_url(url: str) -> str | None:
    m = re.match(r"https://github\.com/([\w.-]+/[\w.-]+)/", url)
    return m.group(1) if m else None


def issue_facts(gh: GitHub, repo: str, number: int) -> IssueFacts:
    issue = gh.get(f"/repos/{repo}/issues/{number}")
    if "pull_request" in issue:
        raise GitHubError(f"{repo}#{number} is a pull request, not an issue")
    comments = gh.paged(f"/repos/{repo}/issues/{number}/comments", limit=300) if issue.get("comments") else []
    timeline = gh.paged(f"/repos/{repo}/issues/{number}/timeline", limit=500)
    return IssueFacts(
        repo=repo, number=number, title=issue.get("title", ""), state=issue.get("state", "open"),
        author=(issue.get("user") or {}).get("login", "?"), url=issue.get("html_url", ""),
        labels=[l["name"] for l in issue.get("labels", [])],
        assignees=[a["login"] for a in issue.get("assignees", [])],
        claims=find_claims(comments), prs=linked_prs(timeline, repo),
    )


def ai_passages(text: str, limit: int = 6) -> list[dict]:
    """Passages of a guide that talk about AI: whole sections whose heading does, else paragraphs."""
    lines = text.splitlines()
    out: list[dict] = []
    heading = ""
    i = 0
    while i < len(lines) and len(out) < limit:
        line = lines[i]
        h = re.match(r"^(#{1,6})\s+(.*)", line)
        if h:
            heading = h.group(2).strip()
            if _mentions_ai(heading):
                level = len(h.group(1))
                j = i + 1
                while j < len(lines) and not re.match(rf"^#{{1,{level}}}\s", lines[j]):
                    j += 1
                body = "\n".join(lines[i + 1:j]).strip()
                out.append({"heading": heading, "line": i + 1, "text": _trim(body, 1500)})
                i = j
                continue
        if line.strip() and _mentions_ai(line):
            j = i
            while j > 0 and lines[j - 1].strip() and not lines[j - 1].startswith("#"):
                j -= 1
            k = i
            while k + 1 < len(lines) and lines[k + 1].strip() and not lines[k + 1].startswith("#"):
                k += 1
            out.append({"heading": heading, "line": j + 1, "text": _trim("\n".join(lines[j:k + 1]), 700)})
            i = k + 1
            continue
        i += 1
    return out


def _mentions_ai(text: str) -> bool:
    text = re.sub(r"`[^`\n]*`", "", text)  # a path like `.claude/skills/` is not a passage about AI
    return bool(AI_WORDS_CASED.search(text) or AI_WORDS.search(text))


def _trim(text: str, width: int) -> str:
    text = text.strip()
    return text if len(text) <= width else text[:width].rstrip() + " …"


def project_guides(gh: GitHub, repo: str) -> dict:
    guides = []
    for path in GUIDE_PATHS:
        text = gh.raw(repo, path)
        if text:
            guides.append({"path": path, "url": f"https://github.com/{repo}/blob/HEAD/{path}",
                           "ai": ai_passages(text)})
    template = next((p for p in TEMPLATE_PATHS if gh.raw(repo, p)), None)
    return {"guides": guides, "pr_template": template}


# ------------------------------------------------------------------------------------ verdicts

def check_verdict(facts: IssueFacts, me: str | None, claim_days: float, at: dt.datetime) -> tuple[str, list[str], list[str]]:
    """(verdict, reasons to stop or ask, notes) for someone about to start on the issue."""
    stop: list[str] = []
    ask: list[str] = []
    notes: list[str] = []
    others = lambda login: (me is None) or (login.lower() != me.lower())  # noqa: E731

    if facts.state != "open":
        stop.append(f"the issue is {facts.state}")
    for pr in facts.prs:
        if pr.repo.lower() != facts.repo.lower():
            notes.append(f"{pr.repo}#{pr.number} in another repository mentions this issue ({pr.state})")
            continue
        if pr.state == "open" and others(pr.login):
            kind = "draft PR" if pr.draft else "open PR"
            stop.append(f"{kind} #{pr.number} by {pr.login} ({pr.created_at[:10]}): {pr.title}")
        elif pr.state == "merged":
            ask.append(f"PR #{pr.number} by {pr.login} was merged and mentions this issue; check whether "
                       f"anything is left to do: {pr.title}")
        elif pr.state == "closed" and others(pr.login):
            ask.append(f"PR #{pr.number} by {pr.login} was closed without merging; read why first: {pr.url}")
    for login in facts.assignees:
        if others(login):
            stop.append(f"assigned to {login}")
    open_pr_authors = {p.login for p in facts.prs if p.state == "open" and p.repo.lower() == facts.repo.lower()}
    ended = finished_claimants(facts, facts.repo)
    for claim in standing_claims(facts.claims):
        if not others(claim.login) or claim.login in ended:
            continue
        age = days_between(parse_time(claim.at), at)
        if age <= claim_days or claim.login in open_pr_authors:
            stop.append(f"{claim.login} said they would take it {age:.0f} days ago: \"{claim.text}\"")
        else:
            ask.append(f"{claim.login} claimed it {age:.0f} days ago and has not opened a PR; ask before starting: \"{claim.text}\"")
    labels = {l.lower() for l in facts.labels}
    for label in sorted(labels & STOP_LABELS):
        stop.append(f"labelled \"{label}\"")
    for label in sorted(labels & ASK_LABELS):
        ask.append(f"labelled \"{label}\": a maintainer has not settled the approach yet")
    verdict = STOP if stop else ASK if ask else GO
    if labels & WELCOME_LABELS:
        note = "maintainers marked this open for contributors: " + ", ".join(sorted(labels & WELCOME_LABELS))
        if verdict != GO:
            note += " (such labels often stay on after someone has taken the issue)"
        notes.append(note)
    # Under STOP, the ASK reasons still help: a PR closed as a duplicate says how the maintainers decide.
    return verdict, stop + ask, notes


def finished_claimants(facts: IssueFacts, repo: str) -> set[str]:
    """People whose own pull request for the issue was closed or merged, with none still open.

    Their claim ended with that pull request, which is reported on its own; counting the claim as
    well would say they are still on it."""
    here = [p for p in facts.prs if p.repo.lower() == repo.lower()]
    return {p.login for p in here if p.state in ("closed", "merged")} - {p.login for p in here if p.state == "open"}


@dataclass
class Signal:
    kind: str           # duplicate, claimed, assigned, already-fixed, burst, disclosure
    text: str


def pr_signals(gh: GitHub, repo: str, pr: dict, claim_days: float, burst_threshold: int,
               disclosure: str | None) -> tuple[list[Signal], list[int]]:
    """Facts a maintainer wants before reviewing ``pr``; also the issue numbers it refers to."""
    author = pr["user"]["login"]
    created = parse_time(pr["created_at"])
    issues = referenced_issues(pr.get("title", ""), pr.get("body"), repo)
    signals: list[Signal] = []
    checked: list[int] = []
    for number in issues:
        try:
            facts = issue_facts(gh, repo, number)
        except GitHubError as err:
            if "is a pull request" in str(err) or "not found" in str(err):
                continue
            raise
        checked.append(number)
        for other in facts.prs:
            if other.repo.lower() != repo.lower() or other.number == pr["number"]:
                continue
            if other.state == "merged":
                signals.append(Signal("already-fixed", f"#{number} was already addressed by #{other.number} "
                                      f"(`{other.login}`, merged): {quote(other.title)}"))
            elif other.state == "open" and other.login != author and parse_time(other.created_at) < created:
                signals.append(Signal("duplicate", f"#{other.number} by `{other.login}` also refers to #{number} and was "
                                      f"opened {_ago(parse_time(other.created_at), created)} earlier: {quote(other.title)}"))
        for login in facts.assignees:
            if login != author:
                signals.append(Signal("assigned", f"#{number} is assigned to `{login}`."))
        open_pr_authors = {p.login for p in facts.prs if p.state == "open"}
        ended = finished_claimants(facts, repo)
        for claim in standing_claims(facts.claims, before=created):
            claimed = parse_time(claim.at)
            if claim.login == author or claim.login in ended:
                continue
            if days_between(claimed, created) <= claim_days or claim.login in open_pr_authors:
                signals.append(Signal("claimed", f"`{claim.login}` said they would take #{number} "
                                      f"{_ago(claimed, created)} before this PR: {quote(claim.text)}"))
    if burst_threshold > 0:
        # The day before this PR, not before now, so a later run on the same PR finds the same count.
        window = f"{created - dt.timedelta(hours=24):%Y-%m-%dT%H:%M:%SZ}..{created:%Y-%m-%dT%H:%M:%SZ}"
        try:
            found = gh.get("/search/issues", {"q": f"type:pr author:{author} created:{window}", "per_page": 100})
        except GitHubError as err:
            # An optional note: losing it must not lose the overlap found above. Search has its own,
            # smaller rate limit.
            print(f"dibs: skipped the burst note: {err}", file=sys.stderr)
            found = {}
        items = found.get("items", [])
        # Only other repositories count: a change split into several small PRs to one project is
        # good practice, not a burst.
        elsewhere = {i.get("repository_url", "").rsplit("/repos/", 1)[-1].lower() for i in items} - {repo.lower()}
        if len(elsewhere) >= burst_threshold:
            total = found.get("total_count", 0)
            more = "at least " if total > len(items) else ""
            signals.append(Signal("burst", f"`{author}` opened {total} pull requests in the 24 hours up to and "
                                  f"including this one, in {more}{len(elsewhere)} other repositories."))
    if disclosure and not re.search(disclosure, pr.get("body") or "", re.I | re.M):
        signals.append(Signal("disclosure", "The description has no AI-use disclosure line, which this "
                              "project's contributing guide asks for."))
    return signals, checked


def referenced_issues(title: str, body: str | None, repo: str) -> list[int]:
    """Issue numbers in this repository that the title or description refers to, closing ones first."""
    text = strip_noise((title or "") + "\n" + (body or ""))
    ordered: list[int] = []

    def add(r: str | None, n: str):
        if (r is None or r.lower() == repo.lower()) and int(n) not in ordered:
            ordered.append(int(n))

    for m in CLOSING.finditer(text):
        add(m.group(1), m.group(2))
    for m in URL_REF.finditer(text):
        add(m.group(1), m.group(2))
    for m in HASH_REF.finditer(text):
        add(m.group(1), m.group(2))
    return ordered[:10]


def _ago(a: dt.datetime, b: dt.datetime) -> str:
    hours = abs((b - a).total_seconds()) / 3600
    if hours < 1:
        return "less than an hour"
    if hours < 48:
        return f"{hours:.0f} hours"
    return f"{hours / 24:.0f} days"


def render_comment(signals: list[Signal], pr_number: int) -> str:
    lines = [MARKER, "Thanks for the pull request. Before review, here is some overlap a maintainer will want to know about:", ""]
    titles = {"duplicate": "Earlier pull request", "claimed": "Claimed issue", "assigned": "Assigned issue",
              "already-fixed": "Already fixed", "burst": "Pull requests in many repositories", "disclosure": "AI-use disclosure"}
    for kind in dict.fromkeys(s.kind for s in signals):
        found = [s.text for s in signals if s.kind == kind]
        if len(found) > 4:
            found[3:] = [f"and {len(found) - 3} more"]
        lines += [f"- **{titles.get(kind, kind)}:** {text}" for text in found]
    lines += ["", "If this PR takes a different approach, say how in the description. If it overlaps, consider "
              "reviewing or testing the earlier work instead.", "",
              "<sub>Checked by [dibs](https://github.com/CokeRoach/dibs) from the issue and pull request history. "
              "It does not judge the code or guess who wrote it.</sub>"]
    return "\n".join(lines)


# ------------------------------------------------------------------------------------- commands

def parse_target(text: str) -> tuple[str, int]:
    m = URL_REF.match(text) or re.match(r"^([\w.-]+/[\w.-]+)#(\d+)$", text.strip())
    if not m:
        raise ValueError(f"expected an issue URL or owner/repo#number, got {text!r}")
    return m.group(1), int(m.group(2))


def cmd_check(args) -> int:
    repo, number = parse_target(args.issue)
    gh = GitHub(find_token())
    me = args.me
    if me is None and gh.token:
        try:
            me = gh.get("/user").get("login")
        except GitHubError:
            me = None
    facts = issue_facts(gh, repo, number)
    verdict, reasons, notes = check_verdict(facts, me, args.claim_days, now())
    guides = project_guides(gh, repo)
    if args.json:
        print(json.dumps({"verdict": verdict, "reasons": reasons, "notes": notes, "issue": asdict(facts),
                          "guides": guides, "api_calls": gh.calls}, indent=2, ensure_ascii=False))
        return EXIT[verdict]
    print(f"dibs: {repo}#{number} \"{facts.title}\" ({facts.state})\n{facts.url}\n")
    headline = {GO: "GO    nobody else is on this", ASK: "ASK   check with the maintainers or the claimant first",
                STOP: "STOP  someone is already on this, or it is settled"}[verdict]
    print(headline)
    for r in reasons:
        print(f"  - {r}")
    for n in notes:
        print(f"  · {n}")
    print("\nRead before contributing")
    if not guides["guides"]:
        print("  - no CONTRIBUTING or AI policy file found at the usual paths; check the README")
    for g in guides["guides"]:
        print(f"  - {g['path']}  {g['url']}")
        for p in g["ai"]:
            where = f" › {p['heading']}" if p["heading"] else ""
            print(f"      line {p['line']}{where}:")
            for line in p["text"].splitlines()[:12]:
                print(f"        {line}")
    if guides["pr_template"]:
        print(f"  - pull request template: {guides['pr_template']}")
    print(f"\n({gh.calls} API requests{'' if gh.token else ', no token'})")
    return EXIT[verdict]


def recent_prs(gh: GitHub, repo: str, hours: float) -> list[dict]:
    """Open pull requests updated in the last ``hours`` (at most 100), the longest waiting first."""
    since = now() - dt.timedelta(hours=hours)
    newest = gh.paged(f"/repos/{repo}/pulls", {"state": "open", "sort": "updated", "direction": "desc"}, limit=100)
    return [pr for pr in reversed(newest) if parse_time(pr["updated_at"]) >= since]


def cmd_pr(args) -> int:
    """One pull request (--repo and --number, or the GitHub Action's event), or the open ones updated in the
    last --hours (--repo alone, or the Action on a schedule)."""
    gh = GitHub(args.token or find_token())
    repo, prs = args.repo, None
    if repo and args.number:
        prs = [gh.get(f"/repos/{repo}/pulls/{args.number}")]
    elif not repo:
        if not os.environ.get("GITHUB_EVENT_PATH"):
            raise ValueError("no pull request given: pass --repo and --number, or run it from a GitHub Action")
        with open(os.environ["GITHUB_EVENT_PATH"], encoding="utf-8") as f:
            event = json.load(f)
        if "pull_request" in event:
            repo, prs = event["repository"]["full_name"], [event["pull_request"]]
        elif os.environ.get("GITHUB_EVENT_NAME") in ("schedule", "workflow_dispatch"):
            repo = os.environ["GITHUB_REPOSITORY"]
        else:
            raise ValueError("this workflow event has no pull request; run dibs on a schedule (see the README)")
    several = prs is None
    if several:
        prs = recent_prs(gh, repo, args.hours)
    kinds: set[str] = set()
    for pr in prs:
        try:
            kinds |= check_pr(gh, repo, pr, args, several)
        except GitHubError as err:
            if not several:
                raise
            print(f"::warning title=dibs could not check #{pr['number']}::{err}")
    _set_output("signals", ",".join(sorted(kinds)))
    if several:
        done = f"checked {len(prs)} open pull request(s) updated in the last {args.hours:g} hours"
        print(f"dibs: {repo}: {done}")
        _add_summary([f"dibs {done}."])
        return 0  # fail-on is about one pull request's own check
    fail = kinds & {k.strip() for k in args.fail_on.split(",")}
    if fail and not args.dry_run:
        print(f"dibs: failing on {', '.join(sorted(fail))}")
        return 1
    return 0


def check_pr(gh: GitHub, repo: str, pr: dict, args, several: bool) -> set[str]:
    """Report the overlap found for one pull request on it, and return the kinds found."""
    number = pr["number"]
    exempt = {a.strip().upper() for a in args.exempt.split(",") if a.strip()}
    if pr.get("author_association", "").upper() in exempt or is_bot(pr.get("user")):
        print(f"dibs: {repo}#{number}: skipped, {(pr.get('user') or {}).get('login')} is {pr.get('author_association')} here")
        return set()
    signals, issues = pr_signals(gh, repo, pr, args.claim_days, args.burst, args.disclosure or None)
    kinds = sorted({s.kind for s in signals})
    public = [s for s in signals if s.kind not in PRIVATE_KINDS]
    private = [s for s in signals if s.kind in PRIVATE_KINDS]
    body = render_comment(public, number) if public else ""
    if signals or not several:
        _write_summary(repo, number, public, private)
    for s in private:
        print(f"dibs: for maintainers, not posted on the pull request: {s.text.replace('`', '')}")
    if args.dry_run:
        print(f"dibs: {repo}#{number} refers to issues {issues or 'none'}; signals: {kinds or 'none'}")
        if body:
            print("\n" + body)
        return set(kinds)
    try:
        # A comment that already says this means nothing new was found, so a label a maintainer took off stays off.
        news = not args.comment or _sync_comment(gh, repo, number, body)
        if args.labels and news:
            _sync_labels(gh, repo, number, sorted({s.kind for s in public}), [l["name"] for l in pr.get("labels", [])])
    except GitHubError as err:
        # Usually a read-only token: the `pull_request` event gives one for pull requests from forks.
        print(f"::warning title=dibs could not write to the pull request::{err}. Run dibs on a schedule, "
              "with issues and pull-requests write permission (see the README).")
        if body:
            print("\n" + body)
    print(f"dibs: {repo}#{number}: {', '.join(kinds) or 'no overlap found'}")
    return set(kinds)


def _sync_comment(gh: GitHub, repo: str, number: int, body: str) -> bool:
    """Post, update or retire dibs' one comment. False when there is nothing to change."""
    mine = [c for c in gh.paged(f"/repos/{repo}/issues/{number}/comments", limit=300)
            if MARKER in (c.get("body") or "") and is_bot(c.get("user"))]
    if not mine:
        if body:
            gh.request("POST", f"/repos/{repo}/issues/{number}/comments", {"body": body})
        return bool(body)
    body = body or MARKER + "\nThe overlap dibs found earlier is gone. Thanks!"
    if mine[0]["body"].replace("\r\n", "\n").strip() == body.strip():
        return False
    gh.request("PATCH", f"/repos/{repo}/issues/comments/{mine[0]['id']}", {"body": body})
    return True


def _sync_labels(gh: GitHub, repo: str, number: int, kinds: list[str], current: list[str]) -> None:
    wanted = {f"dibs: {k}" for k in kinds}
    have = {l for l in current if l.startswith("dibs: ")}
    if wanted - have:
        gh.request("POST", f"/repos/{repo}/issues/{number}/labels", {"labels": sorted(wanted - have)})
    for label in have - wanted:
        gh.request("DELETE", f"/repos/{repo}/issues/{number}/labels/{urllib.parse.quote(label)}")


def _write_summary(repo: str, number: int, public: list[Signal], private: list[Signal]) -> None:
    """The job summary on the workflow run's page, which maintainers read and the PR does not show."""
    lines = [f"### dibs: {repo}#{number}", ""]
    titles = {"duplicate": "Earlier pull request", "claimed": "Claimed issue", "assigned": "Assigned issue",
              "already-fixed": "Already fixed", "disclosure": "AI-use disclosure", "burst": "Pull requests in many repositories"}
    for s in public:
        lines.append(f"- **{titles.get(s.kind, s.kind)}:** {s.text}")
    for s in private:
        lines.append(f"- **{titles.get(s.kind, s.kind)}** (not posted on the pull request): {s.text}")
    if not public and not private:
        lines.append("No overlap with earlier work found.")
    _add_summary(lines)


def _add_summary(lines: list[str]) -> None:
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")


def _set_output(name: str, value: str) -> None:
    path = os.environ.get("GITHUB_OUTPUT")
    if path:
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"{name}={value}\n")


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(prog="dibs", description=__doc__.split("\n\n")[0])
    ap.add_argument("--version", action="version", version=f"dibs {__version__}")
    sub = ap.add_subparsers(dest="command", required=True)

    c = sub.add_parser("check", help="before starting on an issue: is someone already on it?")
    c.add_argument("issue", help="issue URL or owner/repo#number")
    c.add_argument("--me", help="your GitHub login, so your own claims and PRs are not counted (read from the token if left out)")
    c.add_argument("--claim-days", type=float, default=21, help="a claim older than this, with no PR, is stale (default 21)")
    c.add_argument("--json", action="store_true")
    c.set_defaults(func=cmd_check)

    p = sub.add_parser("pr", help="for maintainers: does this pull request overlap earlier work?")
    p.add_argument("--repo", help="owner/repo, with --number, to check any pull request by hand")
    p.add_argument("--number", type=int)
    p.add_argument("--hours", type=float, default=float(os.environ.get("INPUT_HOURS") or 3),
                   help="with --repo alone, or on a schedule: check the open pull requests updated in this many hours (default 3)")
    p.add_argument("--token", default=os.environ.get("INPUT_TOKEN"))
    p.add_argument("--claim-days", type=float, default=float(os.environ.get("INPUT_CLAIM_DAYS") or 21))
    p.add_argument("--burst", type=int, default=int(os.environ.get("INPUT_BURST_THRESHOLD") or 0),
                   help="note, for maintainers only, authors who opened PRs in at least this many other "
                        "repositories in the 24 hours up to this one (default 0 = off)")
    p.add_argument("--disclosure", default=os.environ.get("INPUT_REQUIRE_DISCLOSURE", ""),
                   help="regular expression the description must contain, e.g. 'Assisted-by:|Generated-by:'")
    p.add_argument("--exempt", default=os.environ.get("INPUT_EXEMPT_ASSOCIATIONS") or "OWNER,MEMBER,COLLABORATOR")
    p.add_argument("--fail-on", default=os.environ.get("INPUT_FAIL_ON", ""))
    p.add_argument("--no-comment", dest="comment", action="store_false",
                   default=os.environ.get("INPUT_COMMENT", "true").lower() != "false")
    p.add_argument("--no-labels", dest="labels", action="store_false",
                   default=os.environ.get("INPUT_LABELS", "true").lower() != "false")
    p.add_argument("--dry-run", action="store_true", help="print what would be posted")
    p.set_defaults(func=cmd_pr)

    args = ap.parse_args(argv)
    try:
        return args.func(args)
    except (GitHubError, ValueError, KeyError) as err:
        print(f"dibs: {err}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
