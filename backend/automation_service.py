"""Device button assignments: simple user actions bound to specific device controls.

The desktop host supplies the action runner (automation.windows.WindowsAutomation)
and a native file picker; simulation mode stores assignments without running them.
Device-side routing (Aerox CPI preset notifications, MX Keys keys diverted to the app)
is applied through the provider; actions are executed only for controls that have an assignment.
"""

import json
import threading
from typing import Any
from urllib.parse import urlsplit

from automation.engine import Action, local_file

from .domain import ApiError
from .providers import G733_BUTTONS, MX_KEYS


MAX_STORE_BYTES = 256 * 1024
# Assignable controls per device and the runner trigger each one produces.
CONTROLS = {"g733": {button: f"device:g733:{button}" for button in G733_BUTTONS}, "mx-keys-mini": {key: f"device:mx-keys-mini:{key}" for key in MX_KEYS},
            "aerox-3": {"dpi": "device:aerox-3:dpi"}}
MEDIA = {"play_pause": "MEDIA_PLAY_PAUSE", "next": "MEDIA_NEXT", "previous": "MEDIA_PREV",
         "volume_up": "VOLUME_UP", "volume_down": "VOLUME_DOWN", "mute": "VOLUME_MUTE"}
SHORTCUTS = {"copy": ("LCTRL", "C"), "paste": ("LCTRL", "V"), "undo": ("LCTRL", "Z"), "redo": ("LCTRL", "Y"),
             "screenshot": ("LWIN", "LSHIFT", "S"), "show_desktop": ("LWIN", "D"), "task_view": ("LWIN", "TAB"),
             "task_manager": ("LCTRL", "LSHIFT", "ESC")}
FIELDS = {"default": set(), "disabled": set(), "open": {"path"}, "url": {"url"}, "media": {"key"}, "shortcut": {"preset"}}


def validate_action(raw: Any) -> dict[str, str]:
    if (not isinstance(raw, dict) or not isinstance(raw.get("type"), str) or raw["type"] not in FIELDS
            or set(raw) != {"type"} | FIELDS[raw["type"]] or not all(isinstance(v, str) for v in raw.values())):
        raise ApiError(400, "invalid_action", "Unsupported action.")
    action = dict(raw)
    kind = action["type"]
    if kind == "open":
        if not isinstance(action["path"], str) or len(action["path"]) > 1024:
            raise ApiError(400, "invalid_action", "Choose a file to open.")
        try:
            action["path"] = str(local_file(action["path"]))
        except (OSError, ValueError):
            raise ApiError(400, "invalid_action", "The selected file is not available.") from None
    elif kind == "url":
        url = action["url"]
        try:
            parsed = urlsplit(url) if isinstance(url, str) else None
            if parsed is not None:
                _ = parsed.port
        except ValueError as exc:
            raise ApiError(400, "invalid_action", "Invalid web address.") from exc
        if (parsed is None or len(url) > 2048 or parsed.scheme not in {"http", "https"} or not parsed.hostname
                or parsed.username or parsed.password or any(c.isspace() or ord(c) < 32 for c in url)):
            raise ApiError(400, "invalid_action", "Enter a web address starting with http:// or https://.")
    elif kind == "media" and action["key"] not in MEDIA:
        raise ApiError(400, "invalid_action", "Unsupported media key.")
    elif kind == "shortcut" and action["preset"] not in SHORTCUTS:
        raise ApiError(400, "invalid_action", "Unsupported shortcut.")
    return action


def runner_action(action: dict[str, str]) -> Action | None:
    kind = action["type"]
    if kind == "open":
        return Action("open", target=action["path"])
    if kind == "url":
        return Action("url", target=action["url"])
    if kind == "media":
        return Action("shortcut", keys=(MEDIA[action["key"]],))
    if kind == "shortcut":
        return Action("shortcut", keys=SHORTCUTS[action["preset"]])
    return None  # default and disabled are handled on the device itself


def device_mode(action: dict[str, str]) -> str:
    return action["type"] if action["type"] in {"default", "disabled"} else "action"


class AutomationCoordinator:
    def __init__(self, service, automation, path, pick_file=None):
        self._service = service
        self._automation = automation
        self._path = path
        self._pick_file = pick_file
        self._lock = threading.RLock()
        self._assignments: dict[str, dict[str, dict[str, str]]] = {}
        self._error: str | None = None
        watch = getattr(service.provider, "watch_controls", None)
        if automation is not None and watch is not None:
            watch(self._on_control)
        self._routing_errors = {}
        self._closed = False
        self._invalid = set()
        self._runner_pending = False
        self.store_unavailable = False
        try:
            self._restore()
        except (ValueError, TypeError, OSError):
            if not service.recover_stores:
                raise
            self.store_unavailable = True
            self._error = "Assignment storage needs repair. The original file has been preserved."

    def _restore(self) -> None:
        with self._service._profile_store_lock(self._path):
            if not self._path.exists():
                return
            try:
                if self._path.stat().st_size > MAX_STORE_BYTES:
                    raise ValueError("Assignment store exceeds 256 KiB.")
                stored = json.loads(self._path.read_text(encoding="utf-8"))
                if not isinstance(stored, dict):
                    raise ValueError("Invalid assignment store.")
                assignments = {}
                for device_id, controls in stored.items():
                    if device_id not in CONTROLS or not isinstance(controls, dict):
                        raise ValueError("Invalid assignment store.")
                    for control, action in controls.items():
                        if control not in CONTROLS[device_id]:
                            raise ValueError("Invalid assignment store.")
                        assignments.setdefault(device_id, {})[control] = dict(action)
            except (ValueError, TypeError) as exc:
                raise ValueError(f"Invalid assignment store at {self._path}; preserve or repair it before restarting.") from exc
        # Files may have moved since; keep such assignments visible but inactive.
        for controls in assignments.values():
            for control, action in controls.items():
                try:
                    controls[control] = validate_action(action)
                except (ApiError, TypeError, ValueError) as exc:
                    self._error = f"{control}: {exc}"
        self._assignments = assignments
        self._configure_runner()
        if self._automation is not None:
            # Device routing is volatile (lost when a device powers off); re-apply in the background.
            threading.Thread(target=self._apply_all_devices, name="assignment-restore", daemon=True).start()

    def _apply_all_devices(self) -> None:
        with self._lock:
            devices = list(self._assignments)
        for device_id in devices:
            self.reapply(device_id)

    def reapply(self, device_id: str, *, pending_only=False) -> None:
        """Send a device's routing again, e.g. after it powered off and came back."""
        if self._automation is None:
            return
        with self._lock:
            if self._closed:
                return
            if self._runner_pending:
                self._configure_runner()
            for control, action in list(self._assignments.get(device_id, {}).items()):
                if pending_only and action.get("type") != "default" and (device_id, control) not in self._routing_errors:
                    continue
                try:
                    if action.get("type") == "default":
                        release = getattr(self._service.provider, "restore_control_default", None)
                        if release:
                            release(device_id, control)
                        else:
                            self._apply_device(device_id, control, action)
                        self._forget_reset(device_id, control)
                    elif (device_id, control) not in self._invalid:
                        if self._runner_pending and action.get("type") != "disabled":
                            self._routing_errors[device_id, control] = self._error or "Assignment runner unavailable."
                            continue
                        self._apply_device(device_id, control, action, wait=False)
                    self._routing_errors.pop((device_id, control), None)
                except (ApiError, OSError, RuntimeError, ValueError) as exc:
                    self._routing_errors[device_id, control] = f"{control}: {exc}"

    def _forget_reset(self, device_id, control):
        with self._service._profile_store_lock(self._path):
            updated = {key: dict(value) for key, value in self._assignments.items()}
            updated[device_id].pop(control, None)
            remaining = {k: v for k, v in updated.items() if v}
            if remaining:
                self._service._save(remaining, self._path)
            else:
                self._path.unlink(missing_ok=True)
            self._assignments = remaining

    def _apply_device(self, device_id: str, control: str, action: dict[str, str], **options) -> None:
        assign = getattr(self._service.provider, "assign_control", None)
        if assign is not None:
            assign(device_id, control, device_mode(action), **options)

    def _on_control(self, device_id: str, control: str) -> None:
        """A device reported a press of an app-routed control (e.g. a diverted MX Keys key)."""
        action = self._assignments.get(device_id, {}).get(control)
        if (device_id, control) in self._invalid or action is None or runner_action(action) is None or self._automation.status().get("busy"):
            return  # "disabled" keys do nothing; presses during a running action are dropped
        try:
            self._automation.execute(CONTROLS[device_id][control])
        except (PermissionError, RuntimeError, ValueError) as exc:
            self._error = f"{control}: {exc}"

    def _bindings(self) -> dict[str, Action]:
        bindings = {}
        self._invalid = set()
        for device_id, controls in self._assignments.items():
            for control, action in controls.items():
                try:
                    runnable = runner_action(validate_action(action))
                    validate = getattr(self._automation, "validate_bindings", None)
                    if runnable is not None and validate is not None:
                        validate("devices", {CONTROLS[device_id][control]: runnable})
                except (ApiError, OSError, ValueError, KeyError, TypeError) as exc:
                    self._invalid.add((device_id, control))
                    self._error = f"{control}: {exc}"
                    continue
                if runnable is not None:
                    bindings[CONTROLS[device_id][control]] = runnable
        return bindings

    def _configure_runner(self, *, strict=False) -> None:
        if self._automation is None:
            return
        bindings = self._bindings()
        try:
            self._runner_pending = False
            self._automation.configure("devices" if bindings else None, bindings)
            if bindings:
                self._automation.enable()
            else:
                self._automation.disable()
        except (OSError, RuntimeError, ValueError) as exc:
            self._runner_pending = True
            self._error = str(exc)
            if strict:
                raise

    def state(self) -> dict[str, Any]:
        with self._lock:
            status = self._automation.status() if self._automation is not None else {}
            error = self._error or next(iter(self._routing_errors.values()), None) or status.get("error")
            return {"available": self._automation is not None, "error": error,
                    "filePicker": self._pick_file is not None,
                    "media": list(MEDIA), "shortcuts": list(SHORTCUTS),
                    "devices": {device_id: {"controls": [c for c in controls if c not in getattr(self._service.provider, "unsupported_controls", {}).get(device_id, ())],
                                            "assignments": {control: dict(action) for control, action
                                                            in self._assignments.get(device_id, {}).items()}}
                                for device_id, controls in CONTROLS.items()}}

    def save(self, device_id: str, control: str, body: Any) -> dict[str, Any]:
        if control not in CONTROLS.get(device_id, {}):
            raise ApiError(404, "not_found", "This control cannot be assigned.")
        if control in getattr(self._service.provider, "unsupported_controls", {}).get(device_id, ()):
            raise ApiError(409, "unsupported_setting", "This device cannot change this button independently.")
        if self.store_unavailable:
            raise ApiError(409, "store_recovery", self._error)
        action = validate_action(body)
        runnable = runner_action(action)
        validate = getattr(self._automation, "validate_bindings", None)
        if runnable and validate:
            try:
                validate("devices", {CONTROLS[device_id][control]: runnable})
            except (OSError, ValueError, RuntimeError) as exc:
                raise ApiError(400, "invalid_action", str(exc)) from exc
        with self._lock, self._service._profile_store_lock(self._path):
            assignments = {key: dict(value) for key, value in self._assignments.items()}
            if action["type"] == "default":
                assignments.get(device_id, {}).pop(control, None)
            else:
                assignments.setdefault(device_id, {})[control] = action
            self._service._save({key: value for key, value in assignments.items() if value}, self._path)
            old_assignments = self._assignments
            self._assignments, self._error = assignments, None
            if self._automation is not None:
                try:
                    self._configure_runner(strict=True)
                    if (device_id, control) in self._invalid:
                        raise ApiError(409, "invalid_action", self._error or "Invalid assignment.")
                    self._apply_device(device_id, control, action)
                except (ApiError, OSError, RuntimeError, ValueError) as exc:
                    # Keep the previously accepted assignment across both retry and restart.
                    previous = {key: dict(value) for key, value in old_assignments.items()}
                    if getattr(exc.__cause__ or exc, "restore_default", False):
                        previous.setdefault(device_id, {}).setdefault(control, {"type": "default"})
                    self._assignments, self._error = previous, None
                    self._configure_runner()
                    self._service._save(previous, self._path)
                    if isinstance(exc, ApiError):
                        raise
                    raise ApiError(409, "hardware_apply_failed", str(exc)) from exc
            self._routing_errors.pop((device_id, control), None)
        return self.state()

    def default_requests(self):
        """Persist native reset requests before publishing a clear to the runner."""
        if not self._automation:
            return {}
        return {device: {control: {"type": "default"} for control in controls}
                for device, controls in self._assignments.items() if controls}

    def install_default_requests(self, resets):
        self._routing_errors.clear()
        self._assignments, self._error = resets, None
        self._configure_runner()

    def pick_file(self) -> dict[str, Any]:
        if self._pick_file is None:
            raise ApiError(409, "file_picker_unavailable", "Choosing files is available only in the desktop app.")
        path = self._pick_file()
        return {"path": path if isinstance(path, str) and path else None}

    def close(self) -> None:
        with self._lock:
            self._closed = True
        if self._automation is not None:
            self._automation.close()
