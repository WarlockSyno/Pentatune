"""Manual update check against GitHub releases (Help > Check for updates...).

The app's only outbound web request: one plain GET to the GitHub API, sent only
when the user clicks the menu item, carrying nothing but a User-Agent with the
app version (GitHub requires one) and an Accept header. Every failure — no
releases yet, rate limit, dead network, timeout, bad JSON, a tag that is not a
stable version — ends quietly as an `Unavailable`/`unknown` result for the
caller to show as plain text. No start-up check, no settings, no download, no
self-update. Forks change one line: `REPO_SLUG`.
"""
from __future__ import annotations

import json
import socket
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Callable, Optional, Tuple, Union

from . import __version__

REPO_SLUG = "WarlockSyno/Pentatune"
RELEASES_LATEST_URL = f"https://api.github.com/repos/{REPO_SLUG}/releases/latest"
RELEASES_PAGE_URL = f"https://github.com/{REPO_SLUG}/releases"
USER_AGENT = f"Pentatune/{__version__}"
ACCEPT = "application/vnd.github+json"
EXCERPT_CHARS = 400          # release notes shown in the dialog, trimmed to this


@dataclass(frozen=True)
class LatestRelease:
    """What the /releases/latest endpoint told us about the newest stable release."""
    tag: str
    name: str
    html_url: str
    body_excerpt: str


@dataclass(frozen=True)
class Unavailable:
    """The check could not produce a verdict; `reason` is user-presentable plain text."""
    reason: str


@dataclass(frozen=True)
class CheckResult:
    """The user-visible verdict. `state` is one of newer / up_to_date / ahead / unknown."""
    state: str
    tag: str = ""
    html_url: str = ""
    excerpt: str = ""
    reason: str = ""


def parse_version(tag) -> Optional[Tuple[int, ...]]:
    """`v0.1.2+build.5` -> (0, 1, 2); X.Y accepted; prerelease (-rc1/-a1/-b2) or junk -> None.

    A prerelease suffix means "not a stable tag", so it never parses: the latest-release
    endpoint should not send one, but if it does we must not offer it.
    """
    if not isinstance(tag, str):
        return None
    t = tag.strip()
    if t[:1] in ("v", "V"):
        t = t[1:]
    t = t.split("+", 1)[0]                     # build metadata: ignored
    if "-" in t:                               # prerelease: rc1 / a1 / b2 / anything after '-'
        return None
    parts = t.split(".")
    if not all(p.isdigit() for p in parts):
        return None
    return tuple(int(p) for p in parts)


def compare(current: Tuple[int, ...], latest: Tuple[int, ...]) -> int:
    """Numeric tuple compare, zero-padded so (0,1) equals (0,1,0). Returns -1/0/1."""
    n = max(len(current), len(latest))
    a = current + (0,) * (n - len(current))
    b = latest + (0,) * (n - len(latest))
    return (a > b) - (a < b)


def excerpt(body, limit: int = EXCERPT_CHARS) -> str:
    """Release notes squeezed to single-spaced plain text and trimmed for the dialog."""
    text = " ".join(str(body or "").split())
    if len(text) > limit:
        text = text[:limit].rstrip() + "…"
    return text


def fetch_latest(opener: Callable[..., object] = urllib.request.urlopen, timeout: float = 5
                 ) -> Union[LatestRelease, Unavailable]:
    """One plain GET to the GitHub releases/latest endpoint; never raises.

    Sends exactly two headers: `User-Agent: Pentatune/<version>` (GitHub requires a UA)
    and `Accept: application/vnd.github+json`. No tune data, no machine ids, no auth.
    Every failure returns `Unavailable` with a plain reason; nothing throws.
    """
    request = urllib.request.Request(RELEASES_LATEST_URL, method="GET",
                                     headers={"User-Agent": USER_AGENT, "Accept": ACCEPT})
    try:
        with opener(request, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:                      # NB: before URLError, it subclasses it
        if exc.code == 404:
            return Unavailable("no published release was found on GitHub yet")
        if exc.code == 403:
            return Unavailable("GitHub rate limit reached (unauthenticated checks are limited to "
                               "60 per hour) — try again later")
        return Unavailable(f"GitHub answered with HTTP {exc.code}")
    except (urllib.error.URLError, socket.timeout, TimeoutError, OSError) as exc:
        detail = getattr(exc, "reason", exc)
        return Unavailable(f"could not reach GitHub ({detail})")
    except ValueError:
        return Unavailable("GitHub sent a reply that is not valid JSON")
    tag = payload.get("tag_name") if isinstance(payload, dict) else None
    if not tag:
        return Unavailable("GitHub's reply contained no release tag")
    return LatestRelease(tag=str(tag), name=str(payload.get("name") or tag),
                         html_url=str(payload.get("html_url") or RELEASES_PAGE_URL),
                         body_excerpt=excerpt(payload.get("body")))


def check_latest(latest: Union[LatestRelease, Unavailable], current: str = __version__) -> CheckResult:
    """Turn a fetch result into the user-visible verdict against `current`."""
    if isinstance(latest, Unavailable):
        return CheckResult("unknown", reason=latest.reason)
    theirs = parse_version(latest.tag)
    if theirs is None:
        return CheckResult("unknown", tag=latest.tag,
                           reason=f"the latest release tag ({latest.tag}) is not a stable version")
    mine = parse_version(current)
    if mine is None:
        return CheckResult("unknown", tag=latest.tag,
                           reason=f"this build's version ({current}) is not a release version")
    order = compare(mine, theirs)
    if order > 0:
        return CheckResult("ahead", tag=latest.tag)
    if order == 0:
        return CheckResult("up_to_date", tag=latest.tag)
    return CheckResult("newer", tag=latest.tag, html_url=latest.html_url, excerpt=latest.body_excerpt)
