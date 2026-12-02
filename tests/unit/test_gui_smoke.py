"""The window builds, scans (fake source), groups, pre-checks and exposes the reopen action."""

import pytest
from conftest import HOUR, FakeSource, sid

tk = pytest.importorskip("tkinter")

B = 1_796_200_000_000


@pytest.fixture
def root():
    try:
        r = tk.Tk()
    except tk.TclError as exc:
        pytest.skip(f"no display: {exc}")
    r.withdraw()
    yield r
    try:
        r.destroy()
    except tk.TclError:
        pass


def test_window_lists_and_preselects(root, fake_home, tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_REOPEN_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("CLAUDE_REOPEN_CONFIG_DIR", str(tmp_path / "cfg"))
    a, b = sid(), sid()
    end = B - 60_000
    fake_home.registry(11, a, "/proj/a", B - 3 * HOUR, end, status="busy")
    fake_home.transcript(a, "/proj/a", end, title="Session A")
    fake_home.transcript(b, "/proj/b", end - HOUR, title="Session B")

    import claude_reopen.sources as sources_mod
    from claude_reopen.gui import app as app_mod

    monkeypatch.setattr(sources_mod, "discover", lambda cfg, store=None, **kw: [FakeSource(fake_home, epoch=B)])
    opened = []
    monkeypatch.setattr("claude_reopen.launch.open_sessions",
                        lambda cands, cfg, cmds=None, **kw: opened.extend(cands) or ["ok"])

    app = app_mod.App(root, autostart=False)
    deadline = 200
    while app.scanning and deadline:
        root.update()
        root.after(25)
        deadline -= 1
    root.update()
    assert not app.scanning
    rows = {c.session_id: (iid, c) for iid, c in app.tree_before.rows.items()}
    assert set(rows) == {a, b}
    assert rows[a][0] in app.tree_before.checked  # tier A pre-checked
    assert rows[b][0] not in app.tree_before.checked  # tier C not
    assert "1 session" in app.title_var.get()
    app.nb.select(0)
    app.open_selected()
    assert [c.session_id for c in opened] == [a]
    assert rows[a][1].state == "reopened"
