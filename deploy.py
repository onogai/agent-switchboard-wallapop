"""Wallapop-owned persistent session, tracked state and deployment."""
import json
import math
import os
from pathlib import Path
import stat
import subprocess
import sys

from switchboard_shared import deployment as shared


def settings(path: Path) -> dict[str, str]:
    # Persist overrides outside the checkout; integrated deploy does not
    # depend on the caller's environment or an editable Compose file.
    config = {}
    if path.exists() or path.is_symlink():
        config = json.loads(shared.private_file(path).read_text())
    if not isinstance(config, dict) or set(config) - {"monitor_enabled", "rate_pace", "retention_days"}:
        raise shared.DeploymentError("Invalid Wallapop deployment settings")
    enabled = config.get("monitor_enabled", True)
    pace = config.get("rate_pace", 2)
    days = config.get("retention_days", 30)
    if (type(enabled) is not bool or type(pace) not in (int, float)
            or not math.isfinite(pace) or pace < 0
            or type(days) is not int or not 1 <= days <= 36500):
        raise shared.DeploymentError("Invalid Wallapop deployment settings")
    return {"WALLAPOP_TRACKED_MONITOR_ENABLED": str(enabled).lower(),
            "WALLAPOP_RATE_PACE": str(pace),
            "WALLAPOP_TRACKED_RETENTION_DAYS": str(days)}


def deploy(standalone: bool) -> None:
    root = Path(__file__).resolve().parent
    values = shared.read_environment(standalone_name="wallapop" if standalone else None)
    state = Path(values["SWITCHBOARD_ADDON_STATE_DIR"])
    name, network = values["SWITCHBOARD_ADDON_INSTANCE_NAME"], values["SWITCHBOARD_NETWORK"]
    os.umask(0o077)
    owned = shared.check_namespace(shared.inspect_containers(), name, state, network)
    shared.ensure_network(network, standalone=standalone)
    state.mkdir(parents=True, mode=0o700, exist_ok=True)
    shared.private_directory(state)
    values.update(settings(state / "settings.json"))
    data, secrets = state / "data", state / "secrets"
    token, database = secrets / "mcptoken", data / "tracked-searches.sqlite3"
    marker = state / ".tracked-initialized"
    if {entry.name for entry in state.iterdir()} <= {"settings.json"}:
        if owned:
            raise shared.DeploymentError("Retained Wallapop state is missing")
        shared.private_directory(data, create=True)
        shared.private_directory(secrets, create=True)
        shared.create_token(token)
    shared.private_directory(data)
    shared.private_directory(secrets)
    shared.read_bearer(token)
    for path in (data / "session.json", data / "credentials.json"):
        if path.exists() or path.is_symlink():
            shared.private_file(path)
    if marker.exists() or marker.is_symlink():
        if shared.private_file(marker).read_text() != "1\n" or not database.is_file():
            raise shared.DeploymentError("Retained tracked-search database missing or invalid marker")
    if database.exists() or database.is_symlink():
        info = database.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1:
            raise shared.DeploymentError("Unsafe retained tracked-search database")
    rendered = shared.single_service_compose(
        (root / "compose.addon.yaml").read_text(), "wallapop", name,
        standalone_port=8768 if standalone else None)
    # The native server owns SQLite migrations and scanner startup.
    shared.compose_up(root, rendered, values)
    if database.is_file():
        marker.write_text("1\n")


if __name__ == "__main__":
    try:
        if sys.argv[1:] not in ([], ["--standalone"]):
            raise shared.DeploymentError("Expected no arguments or --standalone")
        deploy(sys.argv[1:] == ["--standalone"])
    except (OSError, ValueError, OverflowError, subprocess.SubprocessError) as exc:
        print(f"Wallapop deployment failed: {exc}", file=sys.stderr)
        sys.exit(1)
