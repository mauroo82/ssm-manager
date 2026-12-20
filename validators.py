"""Strict validation of every user-supplied value that reaches a subprocess.

Why this module exists
----------------------
The SSM session routes build ``aws ssm start-session`` command lines that are
executed through ``cmd.exe`` (SSH) or ``powershell -Command`` (port forwarding),
and SCP is launched with user-supplied paths. Any value interpolated into those
command lines must therefore be impossible to interpret as shell syntax
(``&``, ``|``, ``;``, ``$( )``, quotes, ...) or as a command-line option
(a leading ``-``, e.g. ``-oProxyCommand=...`` for scp).

Every validator here uses an **allow-list** (only known-good characters /
formats are accepted) instead of trying to block bad characters, and raises
``ValidationError`` with a message that is safe to show in the UI.
"""

import ipaddress
import os
import re
from typing import Any, Iterable

# --- Allow-list patterns ----------------------------------------------------

# EC2 instance ID ("i-" + 8 or 17 hex digits) or SSM managed hybrid node
# ("mi-" + 17 hex digits). Hex only: no shell metacharacters possible.
_INSTANCE_ID_RE = re.compile(r"^(?:i-[0-9a-f]{8}(?:[0-9a-f]{9})?|mi-[0-9a-f]{17})$")

# AWS region names: lowercase groups separated by '-', ending with a number,
# e.g. "eu-west-1", "us-gov-west-1", "ap-southeast-4", "us-isob-east-1".
_REGION_RE = re.compile(r"^[a-z]{2}(?:-[a-z]+)+-\d{1,2}$")

# AWS CLI profile names. Characters that are special for cmd.exe or
# PowerShell (& | < > ^ % ! ; , ` $ ' " ( ) { } spaces ...) are excluded.
# A leading '-' (option injection) or '@' (PowerShell splatting) is refused.
_PROFILE_RE = re.compile(r"^[A-Za-z0-9_.+=/][A-Za-z0-9_.@+=/-]{0,127}$")

# DNS host name (RFC 1123 labels; underscore tolerated for internal names).
_HOSTNAME_RE = re.compile(
    r"^(?=.{1,253}$)"                       # total length 1..253
    r"[A-Za-z0-9_](?:[A-Za-z0-9_-]{0,61}[A-Za-z0-9_])?"   # first label
    r"(?:\.[A-Za-z0-9_](?:[A-Za-z0-9_-]{0,61}[A-Za-z0-9_])?)*"  # more labels
    r"\.?$"                                 # optional trailing dot
)

# POSIX-style user name for SCP (e.g. "ec2-user", "ubuntu", "admin.01").
_REMOTE_USER_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}$")

# Control characters (incl. CR/LF/TAB/NUL) are never valid in a path.
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]")

# Hard limit for path lengths accepted from the UI.
_MAX_PATH_LEN = 4096

# Port forwarding modes accepted by /api/custom-port.
PORT_MODES = frozenset({"local", "other"})

# File transfer directions accepted by /api/transfer.
TRANSFER_DIRECTIONS = frozenset({"upload", "download"})

# Valid TCP port range for REMOTE services (22, 80, 443, 3389 are < 1024).
REMOTE_PORT_MIN, REMOTE_PORT_MAX = 1, 65535

# Valid range for LOCAL listening ports chosen in Settings (no privileged ports).
LOCAL_PORT_MIN, LOCAL_PORT_MAX = 1024, 65535

# Log levels selectable from the UI (names of logging module constants).
LOG_LEVELS = frozenset({"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"})

# Max length for free-text preference values (last profile / region).
_MAX_PREF_TEXT_LEN = 128


class ValidationError(ValueError):
    """Raised when a user-supplied value fails validation.

    The message never echoes the rejected value back, so it is always safe to
    show in the UI and to write to the log.
    """


def _require_str(value: Any, field: str) -> str:
    """Ensure ``value`` is a non-empty string and return it unchanged.

    Args:
        value: The raw value from the JSON body or URL.
        field: Human-readable field name used in the error message.

    Returns:
        The value, guaranteed to be a non-empty ``str``.

    Raises:
        ValidationError: If the value is missing, not a string or empty.
    """
    if not isinstance(value, str) or value == "":
        raise ValidationError(f"{field} is required")
    return value


def validate_instance_id(value: Any) -> str:
    """Validate an EC2 instance ID / SSM managed node ID.

    Args:
        value: Candidate ID, e.g. ``'i-0123456789abcdef0'``.

    Returns:
        The validated ID.

    Raises:
        ValidationError: If the format is not a valid instance ID.
    """
    value = _require_str(value, "Instance ID")
    if not _INSTANCE_ID_RE.match(value):
        raise ValidationError("Invalid instance ID format")
    return value


def validate_region(value: Any) -> str:
    """Validate an AWS region name.

    Args:
        value: Candidate region, e.g. ``'eu-west-1'``.

    Returns:
        The validated region.

    Raises:
        ValidationError: If the format is not a valid region name.
    """
    value = _require_str(value, "Region")
    if not _REGION_RE.match(value):
        raise ValidationError("Invalid region format")
    return value


def validate_profile(value: Any, known_profiles: Iterable[str]) -> str:
    """Validate an AWS CLI profile name.

    Two checks are applied: the name must use only safe characters, and it
    must be one of the profiles actually configured on this machine.

    Args:
        value: Candidate profile name.
        known_profiles: Profiles found in ~/.aws/config and ~/.aws/credentials.

    Returns:
        The validated profile name.

    Raises:
        ValidationError: If the name has unsupported characters or is unknown.
    """
    value = _require_str(value, "Profile")
    if not _PROFILE_RE.match(value):
        raise ValidationError(
            "Profile name contains unsupported characters "
            "(allowed: letters, digits and _ . @ + = / -)"
        )
    if value not in set(known_profiles):
        raise ValidationError("Unknown AWS profile")
    return value


def validate_port(
    value: Any,
    field: str = "Port",
    minimum: int = REMOTE_PORT_MIN,
    maximum: int = REMOTE_PORT_MAX,
) -> int:
    """Validate a TCP port number given as int or numeric string.

    Args:
        value: Candidate port (the UI sends numbers as strings).
        field: Human-readable field name used in the error message.
        minimum: Lowest accepted port (inclusive).
        maximum: Highest accepted port (inclusive).

    Returns:
        The port as ``int``.

    Raises:
        ValidationError: If the value is not an integer in range.
    """
    # bool is a subclass of int: reject it explicitly (True would become 1).
    if isinstance(value, bool):
        raise ValidationError(f"{field} must be a number")
    if isinstance(value, str):
        value = value.strip()
        # Digits only: refuses signs, decimals, spaces, hex, "1e3", etc.
        if not value.isdigit() or not value.isascii():
            raise ValidationError(f"{field} must be a number")
        value = int(value)
    if not isinstance(value, int):
        raise ValidationError(f"{field} must be a number")
    if not minimum <= value <= maximum:
        raise ValidationError(f"{field} must be between {minimum} and {maximum}")
    return value


def validate_remote_host(value: Any) -> str:
    """Validate a remote host for SSM port forwarding (DNS name or IPv4).

    IPv6 is not accepted: the SSM ``--parameters`` shorthand syntax used to
    pass the host does not support it reliably.

    Args:
        value: Candidate host, e.g. ``'mydb.abc123.eu-west-1.rds.amazonaws.com'``.

    Returns:
        The validated host (surrounding whitespace removed).

    Raises:
        ValidationError: If the value is not a valid host name or IPv4 address.
    """
    value = _require_str(value, "Remote host").strip()
    try:
        ip = ipaddress.ip_address(value)
    except ValueError:
        ip = None  # Not an IP literal: checked as a host name below.
    if ip is not None:
        # IPv4 literal: accepted. IPv6 literal: refused (see docstring).
        if ip.version == 4:
            return value
        raise ValidationError("IPv6 addresses are not supported")
    if not _HOSTNAME_RE.match(value):
        raise ValidationError("Invalid remote host (use a DNS name or IPv4 address)")
    return value


def validate_choice(value: Any, allowed: Iterable[str], field: str) -> str:
    """Validate that ``value`` is one of a fixed set of strings.

    Args:
        value: Candidate value.
        allowed: Accepted values.
        field: Human-readable field name used in the error message.

    Returns:
        The validated value.

    Raises:
        ValidationError: If the value is not in ``allowed``.
    """
    allowed = frozenset(allowed)
    if value not in allowed:
        raise ValidationError(f"{field} must be one of: {', '.join(sorted(allowed))}")
    return value


def validate_remote_user(value: Any) -> str:
    """Validate the SSH user name used for SCP.

    Args:
        value: Candidate user name, e.g. ``'ec2-user'``.

    Returns:
        The validated user name.

    Raises:
        ValidationError: If the user name has unsupported characters.
    """
    value = _require_str(value, "Remote user")
    if not _REMOTE_USER_RE.match(value):
        raise ValidationError(
            "Invalid remote user (letters, digits, _ . - ; must not start with -)"
        )
    return value


def validate_path_argument(value: Any, field: str) -> str:
    """Validate a path that will be passed as a command-line argument to scp.

    The path content itself is not restricted (it may legitimately contain
    spaces or unusual characters); only what could change how scp parses its
    arguments is refused.

    Args:
        value: Candidate path.
        field: Human-readable field name used in the error message.

    Returns:
        The validated path.

    Raises:
        ValidationError: If the path is empty, too long, starts with '-'
            (would be read as an scp option) or contains control characters.
    """
    value = _require_str(value, field)
    if len(value) > _MAX_PATH_LEN:
        raise ValidationError(f"{field} is too long")
    if value.startswith("-"):
        raise ValidationError(f"{field} must not start with '-'")
    if _CONTROL_CHARS_RE.search(value):
        raise ValidationError(f"{field} contains invalid characters")
    return value


def validate_local_file(value: Any, field: str) -> str:
    """Validate a local path that must point to an existing file.

    Args:
        value: Candidate path.
        field: Human-readable field name used in the error message.

    Returns:
        The validated path.

    Raises:
        ValidationError: If the path is malformed or the file does not exist.
    """
    value = validate_path_argument(value, field)
    if not os.path.isfile(value):
        raise ValidationError(f"{field} not found")
    return value


def validate_local_dir(value: Any, field: str) -> str:
    """Validate a local path that must point to an existing directory.

    Args:
        value: Candidate path.
        field: Human-readable field name used in the error message.

    Returns:
        The validated path.

    Raises:
        ValidationError: If the path is malformed or the folder does not exist.
    """
    value = validate_path_argument(value, field)
    if not os.path.isdir(value):
        raise ValidationError(f"{field} not found")
    return value


def sanitize_preferences_update(data: Any, default_log_format: str) -> dict:
    """Validate a partial preferences update sent by the Settings dialog.

    Only the keys the UI actually sends are accepted. Unknown keys are refused
    so arbitrary data cannot be injected into preferences.json, and the log
    format is pinned to the application default because a user-supplied
    format string with unknown ``%(...)s`` fields breaks every log call.

    Args:
        data: Parsed JSON body (a dict with any subset of the known keys).
        default_log_format: The application's built-in log format string.

    Returns:
        A new dict containing only validated keys and values.

    Raises:
        ValidationError: On unknown keys or invalid values.
    """
    if not isinstance(data, dict):
        raise ValidationError("Invalid preferences")
    allowed = {"port_range", "logging", "dark_mode", "last_profile", "last_region"}
    unknown = set(data) - allowed
    if unknown:
        raise ValidationError("Unknown preference keys")

    clean: dict = {}

    if "port_range" in data:
        port_range = data["port_range"]
        if not isinstance(port_range, dict):
            raise ValidationError("Invalid port range")
        start = validate_port(
            port_range.get("start"), "Start port", LOCAL_PORT_MIN, LOCAL_PORT_MAX
        )
        end = validate_port(
            port_range.get("end"), "End port", LOCAL_PORT_MIN, LOCAL_PORT_MAX
        )
        if start >= end:
            raise ValidationError("Start port must be lower than end port")
        clean["port_range"] = {"start": start, "end": end}

    if "logging" in data:
        log_cfg = data["logging"]
        if not isinstance(log_cfg, dict):
            raise ValidationError("Invalid logging settings")
        level = validate_choice(
            str(log_cfg.get("level", "INFO")).upper(), LOG_LEVELS, "Log level"
        )
        # Format is not user-configurable: always store the default.
        clean["logging"] = {"level": level, "format": default_log_format}

    if "dark_mode" in data:
        if not isinstance(data["dark_mode"], bool):
            raise ValidationError("Dark mode must be true or false")
        clean["dark_mode"] = data["dark_mode"]

    # Last used profile / region: free text restored into the dropdowns only
    # if still present there, so just bound type and length (empty = none).
    for key in ("last_profile", "last_region"):
        if key in data:
            value = data[key]
            if not isinstance(value, str) or len(value) > _MAX_PREF_TEXT_LEN:
                raise ValidationError(f"Invalid {key.replace('_', ' ')}")
            clean[key] = value

    return clean
