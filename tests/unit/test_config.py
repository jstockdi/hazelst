import json
from pathlib import Path

import pytest

from hazelst import config


def test_defaults() -> None:
    settings = config.settings_from_env({})
    assert settings.db_path == Path("hazelst.db")
    assert settings.nws_user_agent == "hazelst-forecast (github.com/jstockdi/hazelst)"
    assert settings.enable_agents is False
    assert settings.agent_daily_calls == 10
    assert settings.claude_token is None


def test_env_overrides() -> None:
    settings = config.settings_from_env(
        {
            "HAZELST_DB": "/data/hazelst.db",
            "HAZELST_ENABLE_AGENTS": "true",
            "HAZELST_AGENT_DAILY_CALLS": "3",
            "CLAUDE_CODE_OAUTH_TOKEN": "token-value",
        }
    )
    assert settings.db_path == Path("/data/hazelst.db")
    assert settings.enable_agents is True
    assert settings.agent_daily_calls == 3
    assert settings.claude_token is not None
    assert settings.claude_token.get_secret_value() == "token-value"


def test_agents_need_token() -> None:
    with pytest.raises(config.ConfigError, match="CLAUDE_CODE_OAUTH_TOKEN"):
        config.settings_from_env({"HAZELST_ENABLE_AGENTS": "1"})


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("HAZELST_ENABLE_AGENTS", "maybe"),
        ("HAZELST_AGENT_DAILY_CALLS", "ten"),
        ("HAZELST_AGENT_DAILY_CALLS", "-1"),
        ("NWS_USER_AGENT", "  "),
    ],
)
def test_invalid_env(name: str, value: str) -> None:
    with pytest.raises(config.ConfigError):
        config.settings_from_env({name: value})


def test_public_dict_hides_token() -> None:
    settings = config.settings_from_env({"CLAUDE_CODE_OAUTH_TOKEN": "secret-123"})
    public = settings.public_dict()
    assert public["claude_token"] == "set"
    assert "secret-123" not in json.dumps(public)
    assert "secret-123" not in repr(settings)


def test_roster_loads() -> None:
    cfg = config.load({})
    keys = [m.key for m in cfg.mountains]
    assert keys == [
        "killington",
        "pico",
        "sugarbush",
        "stratton",
        "loon",
        "cranmore",
        "sunday_river",
        "sugarloaf",
    ]
    assert cfg.mountain("sugarloaf").summit_ft == 4237
    assert cfg.timezone == "America/New_York"


def test_roster_rejects_duplicates(tmp_path: Path) -> None:
    entry = json.loads(config.DEFAULT_MOUNTAINS.read_text())[0]
    path = tmp_path / "mountains.json"
    path.write_text(json.dumps([entry, entry]))
    with pytest.raises(config.ConfigError, match="duplicate"):
        config.load_mountains(path)


def test_roster_rejects_bad_entry(tmp_path: Path) -> None:
    entry = json.loads(config.DEFAULT_MOUNTAINS.read_text())[0]
    entry["base_ft"] = entry["summit_ft"] + 1
    path = tmp_path / "mountains.json"
    path.write_text(json.dumps([entry]))
    with pytest.raises(config.ConfigError, match="summit_ft"):
        config.load_mountains(path)


# --- webcams (J53) ---------------------------------------------------------------------


def roster_with(tmp_path: Path, webcams: object) -> Path:
    entry = json.loads(config.DEFAULT_MOUNTAINS.read_text())[0]
    entry["webcams"] = webcams
    path = tmp_path / "mountains.json"
    path.write_text(json.dumps([entry]))
    return path


def test_roster_webcams() -> None:
    # Killington and Pico stream on HDRelay only, so they have no YouTube cams.
    cams = {m.key: m.webcams for m in config.load({}).mountains}
    assert cams["killington"] == () and cams["pico"] == ()
    assert all(
        cams[k] for k in ("sugarbush", "stratton", "loon", "cranmore", "sunday_river", "sugarloaf")
    )
    assert all(len(v) <= 4 for v in cams.values())


def test_missing_webcams_are_none(tmp_path: Path) -> None:
    entry = json.loads(config.DEFAULT_MOUNTAINS.read_text())[0]
    entry.pop("webcams")
    path = tmp_path / "mountains.json"
    path.write_text(json.dumps([entry]))
    assert config.load_mountains(path)[0].webcams == ()


def test_webcams_embed_a_video_or_a_channels_live_stream(tmp_path: Path) -> None:
    cams = [
        {"name": "Summit", "youtube": "Ab3_-9xYz0Q"},
        {"name": "Base", "youtube_channel": "UC" + "a1_-" * 5 + "bc"},
    ]
    (killington,) = config.load_mountains(roster_with(tmp_path, cams))
    assert [c.embed_url for c in killington.webcams] == [
        "https://www.youtube-nocookie.com/embed/Ab3_-9xYz0Q?autoplay=1&mute=1&playsinline=1",
        "https://www.youtube-nocookie.com/embed/live_stream?channel=UCa1_-a1_-a1_-a1_-a1_-bc"
        "&autoplay=1&mute=1&playsinline=1",
    ]
    hash(killington)  # the roster stays hashable


@pytest.mark.parametrize(
    "cam",
    [
        {"name": "Summit"},
        {"name": "Summit", "youtube": "Ab3_-9xYz0Q", "youtube_channel": "UC" + "a" * 22},
        {"name": "Summit", "youtube": "too-short"},
        {"name": "Summit", "youtube": "https://youtu.be/Ab3_-9xYz0Q"},
        {"name": "Summit", "youtube_channel": "UC" + "a" * 21},
        {"name": "Summit", "youtube_channel": "@killington"},
        {"name": "", "youtube": "Ab3_-9xYz0Q"},
        {"name": "Summit", "youtube": "Ab3_-9xYz0Q", "url": "https://example.com"},
    ],
)
def test_bad_webcams_are_rejected(tmp_path: Path, cam: dict[str, str]) -> None:
    with pytest.raises(config.ConfigError):
        config.load_mountains(roster_with(tmp_path, [cam]))


def test_roster_conditions_urls() -> None:
    urls = {m.key: m.conditions_url for m in config.load({}).mountains}
    assert all(u and u.startswith("https://") for u in urls.values())


@pytest.mark.parametrize("url", ["http://killington.com/", 'https://x.com/"><script>'])
def test_bad_conditions_urls_are_rejected(tmp_path: Path, url: str) -> None:
    entry = json.loads(config.DEFAULT_MOUNTAINS.read_text())[0]
    entry["conditions_url"] = url
    path = tmp_path / "mountains.json"
    path.write_text(json.dumps([entry]))
    with pytest.raises(ValueError):
        config.load_mountains(path)
