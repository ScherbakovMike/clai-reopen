"""Local discovery and the --env filter."""

from clai_reopen import sources
from clai_reopen.sources.local import local_sources


def test_extra_claude_dir_scans_only_claude(tmp_path):
    extra = tmp_path / ".claude-work"
    extra.mkdir()
    main, other = local_sources({"extra_claude_dirs": [str(extra)]})
    assert main.tools is None  # every CLI in the main env
    assert other.tools == ("claude",)  # same home: Codex/Antigravity would be found twice
    assert other.env.claude_dir == extra and other.env.env_id.endswith(":.claude-work")


def test_discover_applies_the_env_filter(store):
    cfg = {"wsl": {"enabled": False}, "include_windows_host_from_wsl": False}
    everything = sources.discover(cfg, store)
    env_id = everything[0].env.env_id
    assert [s.env.env_id for s in sources.discover(cfg, store, env_filter=env_id.upper())] == [env_id]
    assert sources.discover(cfg, store, env_filter="no-such-env") == []
    assert sources.matches_env("wsl:Ubuntu:alice", "ubuntu") and sources.matches_env("x", None)
