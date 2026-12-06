from clai_reopen.launch.envclean import clean_env, is_session_marker


def test_strips_only_session_markers():
    base = {
        "PATH": "/usr/bin",
        "CLAUDECODE": "1",
        "CLAUDE_PID": "21096",
        "CLAUDE_CODE_CHILD_SESSION": "1",
        "CLAUDE_CODE_SESSION_ID": "x",
        "CLAUDE_CODE_SESSION_ATTENDED": "1",
        "CLAUDE_CODE_BRIDGE_SESSION_ID": "s",
        "CLAUDE_CODE_MESSAGING_SOCKET": "p",
        "CLAUDE_CODE_MESSAGING_TOKEN": "t",
        "CLAUDE_CODE_CHILD_NOTES_DIR": "d",
        "CLAUDE_CODE_ENTRYPOINT": "cli",
        "CLAUDE_CODE_SSE_PORT": "1234",
        # user settings that must survive
        "CLAUDE_CODE_USE_BEDROCK": "1",
        "CLAUDE_CODE_GIT_BASH_PATH": "C:\\git\\bash.exe",
        "CLAUDE_CONFIG_DIR": "/cfg",
        "ANTHROPIC_MODEL": "x",
    }
    out = clean_env(base)
    assert set(out) == {"PATH", "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_GIT_BASH_PATH", "CLAUDE_CONFIG_DIR",
                        "ANTHROPIC_MODEL"}
    assert base["CLAUDECODE"] == "1"  # input not mutated


def test_marker_names():
    assert is_session_marker("CLAUDE_CODE_PARENT_SESSION_ID")
    assert not is_session_marker("CLAUDE_CODE_MAX_OUTPUT_TOKENS")


def test_terminals_dont_get_a_built_clai_reopens_tk_files(monkeypatch):
    # they are deleted when clai-reopen exits; a user's own Tk settings stay
    import sys

    monkeypatch.setattr(sys, "_MEIPASS", "/tmp/_MEI42", raising=False)
    out = clean_env({"PATH": "/usr/bin", "TCL_LIBRARY": "/tmp/_MEI42/_tcl_data", "TK_LIBRARY": "/usr/share/tk8.6"})
    assert out == {"PATH": "/usr/bin", "TK_LIBRARY": "/usr/share/tk8.6"}


def test_from_source_tk_settings_are_kept(monkeypatch):
    import sys

    monkeypatch.delattr(sys, "_MEIPASS", raising=False)
    base = {"TCL_LIBRARY": "/tmp/_MEI42/_tcl_data"}
    assert clean_env(base) == base
