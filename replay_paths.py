import configparser
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent
LOCAL_CONFIG_FILE = PROJECT_ROOT / "local_config.txt"
CONFIG_SECTION = "warcraft"
CONFIG_KEYS = ("macos_username", "battlenet_id")


def read_local_config() -> dict[str, str]:
    parser = configparser.ConfigParser()
    read_files = parser.read(LOCAL_CONFIG_FILE, encoding="utf-8")
    if not read_files:
        raise RuntimeError(
            f"Missing {LOCAL_CONFIG_FILE}. Add a [{CONFIG_SECTION}] config section."
        )

    if not parser.has_section(CONFIG_SECTION):
        raise RuntimeError(f"Missing [{CONFIG_SECTION}] section in {LOCAL_CONFIG_FILE}.")

    section = parser[CONFIG_SECTION]
    config = {key: section.get(key, "").strip() for key in CONFIG_KEYS}

    missing = [key for key in CONFIG_KEYS if not config.get(key)]
    if missing:
        missing_keys = ", ".join(missing)
        raise RuntimeError(f"Missing config value(s) in {LOCAL_CONFIG_FILE}: {missing_keys}")

    return config


def get_replay_base_dir() -> Path:
    config = read_local_config()
    return (
        Path("/Users")
        / config["macos_username"]
        / "Library/Application Support/Warcraft III/BattleNet"
        / config["battlenet_id"]
        / "Replays"
    )


def resolve_replay_path(path: Path) -> Path:
    path = Path(path).expanduser()
    if path.is_absolute():
        return path
    return get_replay_base_dir() / path
