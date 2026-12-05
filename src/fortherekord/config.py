"""Configuration management for ForTheRekord."""

import os
from pathlib import Path
from typing import Any, Dict
import yaml


class ConfigValidationError(Exception):
    """Raised when configuration validation fails."""


def validate_config(config: Dict[str, Any]) -> Dict[str, Any]:
    """
    Validate configuration values.

    Args:
        config: Raw configuration dictionary

    Returns:
        The same configuration if valid

    Raises:
        ConfigValidationError: If configuration is invalid
    """
    rekordbox = config.get("rekordbox") or {}
    if "library_path" in rekordbox and not isinstance(rekordbox["library_path"], str):
        raise ConfigValidationError(
            f"rekordbox.library_path must be a string, got "
            f"{type(rekordbox['library_path']).__name__}"
        )

    processor = config.get("processor") or {}
    for key in ("replace_in_title", "replace_in_artist"):
        if key in processor:
            _validate_replacements(f"processor.{key}", processor[key])

    return config


def _validate_replacements(name: str, replace_config: Any) -> None:
    """A replacement list must be a list of {"from": str, "to": str} dictionaries."""
    if not isinstance(replace_config, list):
        raise ConfigValidationError(
            f'{name} must be a list of dictionaries with "from"/"to" keys, '
            f"got {type(replace_config).__name__}. "
            f'Example: [{{"from": " (Original Mix)", "to": ""}}, '
            f'{{"from": " (Extended Mix)", "to": " (ext)"}}]'
        )

    for i, replacement in enumerate(replace_config):
        if not isinstance(replacement, dict):
            raise ConfigValidationError(
                f"{name}[{i}] must be a dictionary with 'from'/'to' keys, "
                f"got {type(replacement).__name__}"
            )
        for field in ("from", "to"):
            if field not in replacement:
                raise ConfigValidationError(f"{name}[{i}] missing required '{field}' key")
            if not isinstance(replacement[field], str):
                raise ConfigValidationError(
                    f"{name}[{i}]['{field}'] must be a string, "
                    f"got {type(replacement[field]).__name__}"
                )


def get_config_path() -> Path:
    """Get the path to the configuration file."""
    # Check for test config path first
    test_config_path = os.environ.get("FORTHEREKORD_CONFIG_PATH")
    if test_config_path:
        return Path(test_config_path)

    if os.name == "nt":  # Windows
        config_dir = Path.home() / "AppData" / "Local" / "fortherekord"
    else:  # Unix-like  # pragma: no cover
        config_dir = Path.home() / ".config" / "fortherekord"  # pragma: no cover

    config_dir.mkdir(parents=True, exist_ok=True)
    return config_dir / "config.yaml"


def load_config() -> Dict[str, Any]:
    """Load and validate configuration from YAML file."""
    config_path = get_config_path()

    if not config_path.exists():
        return {}

    try:
        with open(config_path, "r", encoding="utf-8") as f:
            raw_config = yaml.safe_load(f) or {}

        # Validate the configuration (throws error if invalid)
        validate_config(raw_config)
        return raw_config

    except yaml.YAMLError as e:
        # Never treat an unreadable file as missing: the caller would replace it
        mark = getattr(e, "problem_mark", None)
        where = f" at line {mark.line + 1}, column {mark.column + 1}" if mark else ""
        problem = getattr(e, "problem", None) or str(e)
        raise ConfigValidationError(
            f"Could not read {config_path}{where}: {problem}. "
            "Fix the file; it has not been changed."
        ) from e
    except OSError as e:
        raise ConfigValidationError(f"Could not read {config_path}: {e}") from e
    except ConfigValidationError as e:
        # Re-raise with context about the config file
        raise ConfigValidationError(f"Invalid configuration in {config_path}: {e}") from e


def save_config(config: Dict[str, Any]) -> None:
    """Save configuration to YAML file."""
    config_path = get_config_path()

    with open(config_path, "w", encoding="utf-8") as f:
        yaml.safe_dump(config, f, default_flow_style=False)


def create_default_config() -> None:
    """Create a default configuration file with Windows default path."""
    # Use standard Windows Rekordbox database location
    appdata = os.environ.get("APPDATA", "")
    default_path = str(Path(appdata) / "Pioneer" / "rekordbox" / "master.db") if appdata else ""

    default_config = {
        "rekordbox": {
            "library_path": default_path,
        },
        "processor": {
            "add_key_to_title": False,
            "add_artist_to_title": False,
            "remove_artists_in_title": False,
            "replace_in_title": [
                {"from": " (Original Mix)", "to": ""},
                {"from": " (Extended Mix)", "to": " (ext)"},
            ],
        },
        "spotify": {
            "client_id": "",
            "client_secret": "",
            "timeout": 2,
        },
    }
    save_config(default_config)
