"""Ticket 23: Help > Check for updates... — pure compare logic, injected fetch (never the network), GUI wiring.

Offscreen only; every fetch in here is a canned stub, so no test ever opens a socket."""
from __future__ import annotations

import json
import urllib.error

import pytest

pytest.importorskip("PySide6")


# ----- parse_version -----

def test_parse_version_accepts_v_prefix_and_two_or_three_parts():
    from tsmec import updatecheck as uc

    assert uc.parse_version("v0.1.0") == (0, 1, 0)
    assert uc.parse_version("V0.1.2") == (0, 1, 2)
    assert uc.parse_version("0.1.0") == (0, 1, 0)
    assert uc.parse_version("0.2") == (0, 2)
    assert uc.parse_version("v0.1.2+build.519") == (0, 1, 2)   # build suffix ignored


def test_parse_version_rejects_prerelease_and_malformed_tags():
    from tsmec import updatecheck as uc

    for tag in ("v0.2.0-rc1", "0.3.0-a1", "0.3.0-b2", "banana", "", "0.x.y", "v", None, "0.1.0-rc.1+build"):
        assert uc.parse_version(tag) is None, tag


# ----- compare (numeric, not string) -----

def test_compare_is_numeric_and_pads_short_versions():
    from tsmec import updatecheck as uc

    assert uc.compare((0, 1, 10), (0, 1, 9)) > 0        # string compare would say 0.1.10 < 0.1.9
    assert uc.compare((0, 1, 9), (0, 1, 10)) < 0
    assert uc.compare((0, 1, 0), (0, 1, 0)) == 0
    assert uc.compare((0, 1), (0, 1, 0)) == 0


# ----- fetch_latest: injected opener, canned JSON, no network -----

class _Resp:
    def __init__(self, payload: bytes):
        self._payload = payload

    def read(self):
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _json_release(tag="v0.2.0", name="Pentatune 0.2.0", body="Fixes and features.\n\nMore notes."):
    return json.dumps({"tag_name": tag, "name": name,
                       "html_url": f"https://github.com/WarlockSyno/Pentatune/releases/tag/{tag}",
                       "body": body}).encode()


def test_fetch_latest_parses_the_release_json_and_sends_only_ua_and_accept():
    from tsmec import updatecheck as uc

    seen = {}

    def opener(request, timeout=None):
        seen["url"] = request.full_url
        seen["method"] = request.get_method()
        seen["timeout"] = timeout
        seen["ua"] = request.get_header("User-agent")
        seen["accept"] = request.get_header("Accept")
        seen["headers"] = sorted(request.header_items())
        return _Resp(_json_release())

    out = uc.fetch_latest(opener=opener, timeout=5)
    assert isinstance(out, uc.LatestRelease)
    assert out.tag == "v0.2.0"
    assert out.name == "Pentatune 0.2.0"
    assert out.html_url == "https://github.com/WarlockSyno/Pentatune/releases/tag/v0.2.0"
    assert "Fixes and features." in out.body_excerpt
    assert seen["url"] == uc.RELEASES_LATEST_URL
    assert seen["method"] == "GET"
    assert seen["timeout"] == 5
    assert seen["ua"] == f"Pentatune/{uc.__version__}"
    assert seen["accept"] == "application/vnd.github+json"
    # nothing else is sent: the request carries exactly these two headers
    assert seen["headers"] == [("Accept", "application/vnd.github+json"),
                               ("User-agent", f"Pentatune/{uc.__version__}")]


def test_fetch_latest_truncates_a_long_body():
    from tsmec import updatecheck as uc

    out = uc.fetch_latest(opener=lambda req, timeout=None: _Resp(_json_release(body="x" * 5000)))
    assert isinstance(out, uc.LatestRelease)
    assert len(out.body_excerpt) <= uc.EXCERPT_CHARS + 1


def _http_error(code):
    return urllib.error.HTTPError(url="x", code=code, msg="err", hdrs=None, fp=None)


def _boom(exc):
    def opener(request, timeout=None):
        raise exc
    return opener


def test_fetch_latest_404_403_and_http_other_are_quiet_unavailable():
    from tsmec import updatecheck as uc

    out = uc.fetch_latest(opener=_boom(_http_error(404)))
    assert isinstance(out, uc.Unavailable) and "release" in out.reason

    out = uc.fetch_latest(opener=_boom(_http_error(403)))
    assert isinstance(out, uc.Unavailable) and "rate" in out.reason.lower()

    out = uc.fetch_latest(opener=_boom(_http_error(500)))
    assert isinstance(out, uc.Unavailable) and "500" in out.reason


def test_fetch_latest_urlerror_timeout_and_bad_json_are_quiet_unavailable():
    from tsmec import updatecheck as uc

    out = uc.fetch_latest(opener=_boom(urllib.error.URLError("no dns")))
    assert isinstance(out, uc.Unavailable)

    out = uc.fetch_latest(opener=_boom(TimeoutError()))
    assert isinstance(out, uc.Unavailable)

    out = uc.fetch_latest(opener=lambda req, timeout=None: _Resp(b"<html>not json</html>"))
    assert isinstance(out, uc.Unavailable) and "JSON" in out.reason

    out = uc.fetch_latest(opener=lambda req, timeout=None: _Resp(json.dumps({"nope": 1}).encode()))
    assert isinstance(out, uc.Unavailable)


# ----- fetch_latest: private-repo-then-mirror slug fallback -----

def test_fetch_latest_falls_back_to_the_mirror_when_the_private_repo_404s():
    from tsmec import updatecheck as uc

    urls = []

    def opener(request, timeout=None):
        urls.append(request.full_url)
        if len(urls) == 1:
            raise _http_error(404)                     # private repo: invisible to clients
        return _Resp(_json_release(tag="v0.2.0"))      # mirror: has the release

    out = uc.fetch_latest(opener=opener, timeout=5)
    assert isinstance(out, uc.LatestRelease)
    assert out.tag == "v0.2.0"
    assert urls == [uc.releases_latest_url(uc.RELEASE_SLUGS[0]),
                    uc.releases_latest_url(uc.RELEASE_SLUGS[1])]
    assert uc.RELEASE_SLUGS[0] == uc.REPO_SLUG         # private repo tried first
    assert "Pentatune-Releases" in urls[-1]


def test_fetch_latest_first_slug_success_makes_exactly_one_request():
    from tsmec import updatecheck as uc

    urls = []

    def opener(request, timeout=None):
        urls.append(request.full_url)
        return _Resp(_json_release())

    out = uc.fetch_latest(opener=opener)
    assert isinstance(out, uc.LatestRelease)
    assert urls == [uc.RELEASES_LATEST_URL]            # one plain GET, no fallback


def test_fetch_latest_both_slugs_404_keeps_the_quiet_unavailable_result():
    from tsmec import updatecheck as uc

    calls = []

    def opener(request, timeout=None):
        calls.append(request.full_url)
        raise _http_error(404)

    out = uc.fetch_latest(opener=opener)
    assert isinstance(out, uc.Unavailable)
    assert "GitHub" in out.reason and "release" in out.reason
    assert len(calls) == len(uc.RELEASE_SLUGS)         # one GET per slug, nothing more


def test_fetch_latest_does_not_fall_back_on_network_or_http_errors():
    from tsmec import updatecheck as uc

    for exc in (urllib.error.URLError("no dns"), TimeoutError(), _http_error(500)):
        calls = []

        def opener(request, timeout=None, _exc=exc):
            calls.append(request.full_url)
            raise _exc

        out = uc.fetch_latest(opener=opener)
        assert isinstance(out, uc.Unavailable), exc
        assert len(calls) == 1                          # only the private repo was tried


def test_is_project_release_url_accepts_source_and_mirror_only():
    from tsmec import updatecheck as uc

    assert uc.is_project_release_url(
        f"https://github.com/{uc.REPO_SLUG}/releases/tag/v0.2.0")
    assert uc.is_project_release_url(
        "https://github.com/WarlockSyno/Pentatune-Releases/releases/tag/v0.2.0")
    for bad in ("https://evil.example/download.exe",
                "http://github.com/WarlockSyno/Pentatune/releases/tag/v0.2.0",
                "https://github.com/Other/Pentatune/releases/tag/v0.2.0",
                "javascript:alert(1)", None):
        assert not uc.is_project_release_url(bad), bad


# ----- check_latest: the four user-visible states -----

def _release(tag, body="notes"):
    from tsmec import updatecheck as uc

    return uc.LatestRelease(tag=tag, name=tag,
                            html_url=f"https://github.com/WarlockSyno/Pentatune/releases/tag/{tag}",
                            body_excerpt=body)


def test_check_latest_states_newer_equal_ahead():
    from tsmec import updatecheck as uc

    newer = uc.check_latest(_release("v0.2.0"), current="0.1.0")
    assert newer.state == "newer"
    assert newer.tag == "v0.2.0"
    assert newer.html_url.startswith("https://github.com/WarlockSyno/Pentatune/")
    assert newer.excerpt == "notes"

    equal = uc.check_latest(_release("v0.1.0"), current="0.1.0")
    assert equal.state == "up_to_date"

    ahead = uc.check_latest(_release("v0.1.0"), current="0.1.10")
    assert ahead.state == "ahead"

    ahead2 = uc.check_latest(_release("v0.0.9"), current="0.1.0")
    assert ahead2.state == "ahead"


def test_check_latest_prerelease_and_malformed_tags_are_unknown_not_offered():
    from tsmec import updatecheck as uc

    for tag in ("v0.2.0-rc1", "banana"):
        out = uc.check_latest(_release(tag), current="0.1.0")
        assert out.state == "unknown", tag
        assert "not a stable" in out.reason or "not a release" in out.reason


def test_check_latest_passes_unavailable_reason_through():
    from tsmec import updatecheck as uc

    out = uc.check_latest(uc.Unavailable("GitHub rate limit reached"), current="0.1.0")
    assert out.state == "unknown" and out.reason == "GitHub rate limit reached"


# ----- GUI wiring: menu item, worker, result dialog -----

@pytest.fixture
def window(tmp_path, monkeypatch):
    from PySide6.QtCore import QSettings
    from PySide6.QtWidgets import QApplication

    monkeypatch.setenv("TSMEC_PORTWATCH", "0")
    QSettings.setDefaultFormat(QSettings.IniFormat)
    QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, str(tmp_path / "settings"))
    app = QApplication.instance() or QApplication([])
    from tsmec.app import main
    w = main.MainWindow()
    w.settings.remove("last_cal")
    yield w, app, main
    w.tune.dirty = False
    w._join_update_check()
    w.close()


def test_help_menu_has_check_for_updates(window):
    w, _app, _main = window
    help_menu = next(a.menu() for a in w.menuBar().actions() if a.text().replace("&", "") == "Help")
    texts = [a.text() for a in help_menu.actions() if not a.isSeparator()]
    assert any("Check for updates" in t for t in texts)
    act = next(a for a in help_menu.actions() if "Check for updates" in a.text())
    assert act.isEnabled()


def test_update_worker_classifies_canned_fetch(window):
    w, _app, main = window
    th = main.UpdateCheckThread(fetch=lambda: _release("v9.9.9"))
    result = th.work()
    assert result.state == "newer" and result.tag == "v9.9.9"

    th = main.UpdateCheckThread(fetch=lambda: (_ for _ in ()).throw(RuntimeError("socket exploded")))
    result = th.work()
    assert result.state == "unknown"
    assert "socket exploded" not in result.reason   # plain reason, no exception text promised


def test_update_result_dialog_states(window, monkeypatch):
    from tsmec import updatecheck as uc
    from tsmec.app import main

    w, _app, _main = window

    shown = []

    class _StubBox:
        Information = "info"
        Warning = "warn"

        class Icon:
            Information = "icon-info"
            Warning = "icon-warn"

        class ButtonRole:
            ActionRole = "action"
            RejectRole = "reject"

        @staticmethod
        def information(parent, title, text):
            box = _StubBox(parent)
            box.title_value, box.text_value = title, text
            box.execed = True

        def __init__(self, parent=None):
            self.parent = parent
            self.buttons = []
            self.text_value = ""
            self.execed = False
            shown.append(self)

        def setIcon(self, icon):
            self.icon = icon

        def setWindowTitle(self, t):
            self.title_value = t

        def setText(self, t):
            self.text_value = t

        def addButton(self, label, role):
            b = type("B", (), {"label": label, "role": role, "clicked": type("C", (), {"connect": lambda self, fn: None})()})()
            self.buttons.append(b)
            return b

        def exec(self):
            self.execed = True

    monkeypatch.setattr(main, "QMessageBox", _StubBox)

    # newer: dialog with the version, an excerpt, and an Open release page button
    r = uc.CheckResult("newer", tag="v0.2.0", html_url="https://github.com/WarlockSyno/Pentatune/releases/tag/v0.2.0",
                       excerpt="Fixes and features.")
    w._show_update_result(r)
    box = shown[-1]
    assert box.execed
    assert "v0.2.0" in box.text_value and "Fixes and features." in box.text_value
    assert [b.label for b in box.buttons] == ["Open release page", "Close"]

    # a URL outside the project's own GitHub namespace must not get an open button
    r = uc.CheckResult("newer", tag="v0.2.0", html_url="https://evil.example/download.exe", excerpt="")
    w._show_update_result(r)
    box = shown[-1]
    assert [b.label for b in box.buttons] == ["Close"]

    # up to date / ahead / couldn't check: one plain dialog each, no open button
    for state in ("up_to_date", "ahead", "unknown"):
        w._show_update_result(uc.CheckResult(state, tag="v0.1.0", reason="no dns" if state == "unknown" else ""))
        box = shown[-1]
        assert box.execed
        assert not box.buttons

    # the reason text surfaces verbatim, without a stack trace
    assert any("no dns" in b.text_value for b in shown)


def test_mirror_release_urls_get_and_open_the_release_page(window, monkeypatch):
    from tsmec import updatecheck as uc
    from tsmec.app import main

    w, _app, _main = window
    opened = []
    monkeypatch.setattr(main.QDesktopServices, "openUrl", lambda url: opened.append(url.toString()))

    mirror_url = "https://github.com/WarlockSyno/Pentatune-Releases/releases/tag/v0.2.0"
    assert uc.is_project_release_url(mirror_url)
    w._open_release_page(mirror_url)
    assert opened == [mirror_url]

    # and the newer-release dialog offers the open button for a mirror result
    shown = []

    class _MinimalBox:
        Information = "info"

        class Icon:
            Information = "icon-info"

        class ButtonRole:
            ActionRole = "action"
            RejectRole = "reject"

        def __init__(self, parent=None):
            self.buttons = []

        def setIcon(self, icon):
            pass

        def setWindowTitle(self, t):
            pass

        def setText(self, t):
            pass

        def addButton(self, label, role):
            b = type("B", (), {"label": label,
                               "clicked": type("C", (), {"connect": lambda self, fn: None})()})()
            self.buttons.append(b)
            return b

        def exec(self):
            shown.append(self)

    monkeypatch.setattr(main, "QMessageBox", _MinimalBox)
    w._show_update_result(uc.CheckResult("newer", tag="v0.2.0", html_url=mirror_url, excerpt=""))
    assert [b.label for b in shown[-1].buttons] == ["Open release page", "Close"]


def test_open_release_page_only_accepts_project_urls(window, monkeypatch):
    from tsmec.app import main

    w, _app, _main = window
    opened = []
    monkeypatch.setattr(main.QDesktopServices, "openUrl", lambda url: opened.append(url.toString()))

    w._open_release_page("https://github.com/WarlockSyno/Pentatune/releases/tag/v0.2.0")
    assert opened == ["https://github.com/WarlockSyno/Pentatune/releases/tag/v0.2.0"]

    for bad in ("https://evil.example/x.exe", "http://github.com/WarlockSyno/Pentatune/releases/tag/v0.2.0",
                "https://github.com/Other/Pentatune/releases/tag/v0.2.0", "javascript:alert(1)"):
        w._open_release_page(bad)
    assert len(opened) == 1


class _RecordingBox:
    """Minimal QMessageBox stand-in: records exec'd boxes and their text."""
    shown = []

    Information = "info"
    Warning = "warn"

    class Icon:
        Information = "icon-info"

    class ButtonRole:
        ActionRole = "action"
        RejectRole = "reject"

    @staticmethod
    def information(parent, title, text):
        box = _RecordingBox(parent)
        box.title = title
        box.text = text

    def __init__(self, parent=None):
        self.parent = parent
        self.buttons = []
        self.text = ""
        _RecordingBox.shown.append(self)

    def setIcon(self, icon):
        pass

    def setWindowTitle(self, t):
        pass

    def setText(self, t):
        self.text = t

    def addButton(self, label, role):
        b = type("B", (), {"label": label, "clicked": type("C", (), {"connect": lambda self, fn: None})()})()
        self.buttons.append(b)
        return b

    def exec(self):
        pass


def test_menu_action_runs_the_check_off_the_ui_thread(window, monkeypatch):
    from PySide6.QtCore import QEventLoop, QTimer

    import tsmec.updatecheck as uc_mod
    from tsmec.app import main

    w, _app, _main = window
    monkeypatch.setattr(uc_mod, "fetch_latest", lambda: _release("v9.9.9"))
    monkeypatch.setattr(main, "QMessageBox", _RecordingBox)
    _RecordingBox.shown = []
    w.check_for_updates()
    loop = QEventLoop()
    QTimer.singleShot(4000, loop.quit)
    w._update_thread.done.connect(lambda _r: loop.quit())
    loop.exec()
    assert _RecordingBox.shown, "the result dialog was never shown"
    assert any("v9.9.9" in b.text for b in _RecordingBox.shown)
