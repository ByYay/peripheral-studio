"""Application service and atomic on-disk profile repository."""

from copy import deepcopy
from contextlib import contextmanager
from datetime import datetime
import errno
import json
import logging
import os
from pathlib import Path
import tempfile
import threading
import time
from typing import Any
import uuid

from . import light_sync, profile_rules
from .battery_events import DEFAULT_OSD, EVENTS
from .domain import ApiError, merge_settings, validate_settings, validate_settings_shape
from .providers import DeviceProvider, HardwareProvider, SimulatedProvider


LANGUAGES = ("tr", "en")
LOGGER = logging.getLogger(__name__)
# Seconds between checks for devices that appeared or came back (hardware mode).
RESTORE_INTERVAL = 20
# Seconds between checks of the automatic profiles' rules (time ranges, running programs).
RULES_INTERVAL = 5
MAX_PROFILE_BYTES = 1024 * 1024
MAX_IDLE_MINUTES = 35791394
DEFAULT_PROFILE = {"tr": "Varsayılan", "en": "Default"}


def default_data_dir() -> Path:
    return Path(os.environ.get("LOCALAPPDATA", Path.home() / ".local" / "share")) / "UnifiedPeripheralManager"


def system_language() -> str:
    """Turkish only when the Windows display language is Turkish."""
    if os.name == "nt":
        import ctypes
        try:
            return "tr" if ctypes.windll.kernel32.GetUserDefaultUILanguage() & 0x3FF == 0x1F else "en"
        except (AttributeError, OSError):
            pass
    return "en"


def _saved_preferences(directory: str | Path, filename="preferences.json", *, strict=False) -> dict:
    """A missing or damaged preference is never fatal."""
    path = Path(directory) / filename
    try:
        if path.stat().st_size <= 64 * 1024:
            stored = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(stored, dict):
                minutes = stored.get("mouseIdleMinutes")
                if "mouseIdleMinutes" in stored and (type(minutes) is not int or not 1 <= minutes <= MAX_IDLE_MINUTES):
                    stored["mouseIdleMinutes"] = 30
                return stored
        raise ValueError("Invalid preferences file")
    except FileNotFoundError:
        pass
    except (OSError, ValueError) as exc:
        if strict:
            raise ApiError(500, "persistence_failed", "Existing preferences could not be read.") from exc
    return {}


def saved_language(directory: str | Path) -> str | None:
    language = _saved_preferences(directory).get("language")
    return language if language in LANGUAGES else None


class DeviceService:
    def __init__(self, data_dir: str | Path | None = None, provider: DeviceProvider | None = None,
                 *, mode: str = "simulation", automation_service=None, pick_file=None, autostart=None, recover_stores=False):
        if mode not in {"simulation", "hardware"}:
            raise ValueError("Mode must be simulation or hardware.")
        self.mode = mode
        self.recover_stores = recover_stores
        self.profile_recovery = False
        self._profile_stamp = None
        self._profile_version = 0
        self._autostart = autostart  # desktop.autostart.Autostart in the desktop app
        self.provider = provider if provider is not None else (HardwareProvider() if mode == "hardware" else SimulatedProvider())
        self._lock = threading.RLock()
        directory = Path(data_dir) if data_dir is not None else default_data_dir()
        self._path = directory / ("profiles.hardware.json" if mode == "hardware" else "profiles.json")
        self._state_path = directory / ("profile-state.hardware.json" if mode == "hardware" else "profile-state.json")
        self._desired_path = directory / ("hardware-settings.json" if mode == "hardware" else "simulation-settings.json")
        self._last_creation = None
        self._sync_path = directory / f"light-sync.{mode}.json"
        self._assignments_path = directory / ("assignments.json" if mode == "hardware" else "assignments.simulation.json")
        self._reset_path = self._path.with_suffix(".resetting")
        self._creation_path = self._path.with_suffix(".creating")
        self._deletion_path = self._path.with_suffix(".deleting")
        self._preferences_path = directory / ("preferences.json" if mode == "hardware" else "preferences.simulation.json")
        self._stored_preferences = _saved_preferences(directory, self._preferences_path.name)
        language = self._stored_preferences.get('language')
        self._language = language if language in LANGUAGES else None
        self._configure_mouse_idle = None
        self._preference_listeners = []
        self._configure_battery_indicators = None
        self._configure_osd = self._preview_osd = None
        self._language_sequences = {}
        self._closed = False
        self._profiles: list[dict[str, Any]] = []
        # One main profile is chosen; an automatic profile applies while its rule holds, and when
        # no rule holds the chosen main profile applies again (never "the previous one").
        self._main_id: str | None = None
        self._applied_id: str | None = None  # the profile the devices were last given
        self._manual: str | None = None  # an automatic profile chosen by hand, until a rule starts or ends
        self._dismissed: set[str] = set()  # automatic profiles set aside by choosing a main one, until their rule ends
        self._holding: list[str] | None = None  # automatic profiles whose rule held at the last check
        self._pending: set[str] = set()  # devices still to receive a profile's settings (hardware)
        self._profile_pending = set()
        self._rules_thread = None
        self._rules_wake = threading.Event()
        try:
            with self._profile_store_lock():
                self._refresh_profiles(watch_rules=False)
            self._read_state()
            if self._desired_path.exists() and not self._profile(self._applied_id):
                self._read_desired()
        except (ValueError, TypeError, KeyError, OSError, ApiError):
            if not recover_stores:
                raise
            LOGGER.exception("Profile storage needs repair; device changes are suspended")
            self.profile_recovery = True
            self._profiles = []
            self._forget_missing()
        from .automation_service import AutomationCoordinator
        if self.profile_recovery and automation_service is not None:
            automation_service.close()
            automation_service = None
        self.automation = AutomationCoordinator(self, automation_service, self._assignments_path, pick_file)
        self._presence_lock = threading.Lock()
        self._sessions = {}
        self._routed = set()
        self._restored: set[str] = set()
        self._stopping = threading.Event()
        self._recheck = threading.Event()
        self.devices_revision = 0  # changes when devices came or went, so a window refreshes at once
        self._settings_revision = 0
        self._device_listeners = []
        self._sync_config = deepcopy(light_sync.DEFAULT)
        if self._sync_path.exists():
            try:
                self._sync_config = light_sync.load_saved(json.loads(self._sync_path.read_text(encoding="utf8")))
            except (ValueError, OSError):
                LOGGER.exception("Could not read synchronized lighting settings")
        active = self._profile(self._applied_id)
        self._unfinished_profile = None
        if active:
            # Older profiles kept their active overlay in the per-mode workspace file.
            if "lighting" not in active and self._sync_path.exists():
                with self._profile_store_lock():
                    active = {**active, "lighting": deepcopy(self._sync_config)}
                    self._store_profile(active)
            self._install_profile_snapshot(active)
        elif not self.profile_recovery and self.mode == "simulation" and self._desired_path.exists():
            self.provider.restore_profile(self._read_desired())
        if isinstance(self.provider, HardwareProvider):
            player = getattr(self.provider.manager, "sync_player", None)
            if player is not None:
                player.bind_restore_store(directory / "headset-restore.json")
        from .cs2 import CS2Profile
        self.cs2 = CS2Profile(self, directory)
        if not self.profile_recovery:
            self._configure_lights()
            self.cs2.start()
            self._watch_rules_if_needed()
        self._restore_worker = None
        if mode == "hardware":
            if not self.profile_recovery:
                self._restore_worker = threading.Thread(target=self._watch_devices, name="restore-settings", daemon=True)
                self._restore_worker.start()
            watch = getattr(self.provider, "watch_presence", None)
            if watch is not None:
                watch(self.devices_changed)

    @contextmanager
    def _profile_store_lock(self, path=None):
        # Lock a stable companion file, never the atomically replaced JSON inode.
        path = path or self._path
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.with_suffix(".lock").open("a+b") as stream:
            if os.name == "nt":
                import msvcrt
                if stream.tell() == 0:
                    stream.write(b"\0")
                    stream.flush()
                stream.seek(0)
                acquire = lambda: msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                release = lambda: msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                acquire = lambda: fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                release = lambda: fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
            deadline = time.monotonic() + 2
            while True:
                try:
                    acquire()
                    break
                except OSError as exc:
                    if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                        raise
                    if time.monotonic() >= deadline:
                        raise ApiError(503, "profile_store_busy", "Profile storage is busy; retry shortly.") from exc
                    time.sleep(0.02)
            try:
                yield
            finally:
                release()

    def _recover_creation(self):
        # Under the profile store lock. The state file commits the new IDs.
        if not self._creation_path.exists():
            return
        record = json.loads(self._creation_path.read_text(encoding="utf8"))
        state = json.loads(self._state_path.read_text(encoding="utf8")) if self._state_path.exists() else {}
        committed = record["active"] in (state.get("lastCreatedProfileId"), state.get("appliedProfileId"))
        if committed:
            self._last_creation = record["active"]  # Also adopt a legacy commit before the selection changes.
        elif self._path.exists():
            profiles = json.loads(self._path.read_text(encoding="utf8"))
            retained = [p for p in profiles if p["id"] not in record["added"]]
            if len(retained) != len(profiles):
                self._save(retained)
        self._discard_creation_record()

    def _discard_creation_record(self):
        try:
            self._creation_path.unlink(missing_ok=True)
        except OSError as exc:
            # The state file already decides the outcome. Cleanup is repeatable.
            LOGGER.warning("Profile transaction cleanup pending: %s", exc)

    def _recover_deletion(self):
        if not self._deletion_path.exists():
            return
        record = json.loads(self._deletion_path.read_text(encoding="utf8"))
        stored = json.loads(self._path.read_text(encoding="utf8"))
        if any(p["id"] == record["id"] for p in stored):
            # The list replacement is the commit point. Restore the former selection
            # if the app stopped after staging the new state but before removing the ID.
            self._save(record["before"], self._state_path)
        self._deletion_path.unlink()

    def _refresh_profiles(self, *, watch_rules=True):
        if self.profile_recovery:
            raise ApiError(409, "store_recovery", "Profile storage needs repair.")
        self._recover_profile_reset()
        self._recover_creation()
        self._recover_deletion()
        try:
            info = self._path.stat()
            stamp = (info.st_ino, info.st_mtime_ns, info.st_size)
        except FileNotFoundError:
            stamp = ()
        if stamp == self._profile_stamp:
            if watch_rules:
                self._watch_rules_if_needed()
            return
        if stamp:
            try:
                if info.st_size > MAX_PROFILE_BYTES:
                    raise ValueError("Profile store exceeds 1 MiB.")
                loaded = json.loads(self._path.read_text(encoding="utf-8"))
                self._validate_store(loaded)
                self._profiles = loaded
            except (ValueError, ApiError, KeyError, TypeError) as exc:
                raise ValueError(f"Invalid profile store at {self._path}; preserve or repair it before restarting.") from exc
        else:
            self._profiles = []
        self._profile_stamp = stamp
        self._profile_version += 1
        self._forget_missing()
        if watch_rules:
            self._watch_rules_if_needed()

    def _validate_store(self, profiles: Any) -> None:
        if not isinstance(profiles, list) or len(profiles) > 100:
            raise ValueError("Invalid profile list.")
        seen = set()
        for profile in profiles:
            if not isinstance(profile, dict) or not {"id", "name", "settings"} <= set(profile) <= {"id", "name", "kind", "settings", "trigger", "lighting"}:
                raise ValueError("Invalid profile.")
            if not isinstance(profile["id"], str) or not profile["id"] or profile["id"] in seen:
                raise ValueError("Invalid profile ID.")
            profile["id"].encode("utf-8")
            seen.add(profile["id"])
            self._name(profile["name"])
            if "lighting" in profile:
                light_sync.load_saved(profile["lighting"])
            self._validate_snapshot(profile["settings"])
            profile.setdefault("kind", "main")  # profiles saved before automatic profiles existed
            if profile["kind"] not in ("main", "automatic") or (profile["kind"] == "automatic") != ("trigger" in profile):
                raise ValueError("Invalid profile kind.")
            if "trigger" in profile:
                profile["trigger"] = profile_rules.validate_trigger(profile["trigger"])

    def _profile(self, profile_id) -> dict[str, Any] | None:
        return next((p for p in self._profiles if p["id"] == profile_id), None)

    def _forget_missing(self) -> None:
        """Drop references to profiles another instance deleted."""
        main = self._profile(self._main_id)
        if main is None or main["kind"] != "main":
            self._main_id = None
        if self._profile(self._applied_id) is None:
            self._applied_id = None
        if self._profile(self._manual) is None:
            self._manual = None
        self._dismissed = {i for i in self._dismissed if self._profile(i) is not None}

    def _read_state(self) -> None:
        """The chosen main profile and the profile last applied; damage only forgets them."""
        try:
            if self._state_path.stat().st_size <= 64 * 1024:
                stored = json.loads(self._state_path.read_text(encoding="utf-8"))
                if isinstance(stored, dict):
                    self._last_creation = stored.get("lastCreatedProfileId", self._last_creation)
                    manual = stored.get("manual")
                    self._manual = manual if isinstance(manual, str) else None
                    dismissed, holding = stored.get("dismissed"), stored.get("holding")
                    self._dismissed = {i for i in dismissed if isinstance(i, str)} if isinstance(dismissed, list) else set()
                    self._holding = [i for i in holding if isinstance(i, str)] if isinstance(holding, list) else None
                    self._main_id, self._applied_id = stored.get("mainProfileId"), stored.get("appliedProfileId")
        except (OSError, ValueError):
            pass
        if not isinstance(self._main_id, str):
            self._main_id = None
        if not isinstance(self._applied_id, str):
            self._applied_id = None
        self._forget_missing()

    def _state_record(self):
        return {"lastCreatedProfileId": self._last_creation, "mainProfileId": self._main_id, "appliedProfileId": self._applied_id,
                "manual": self._manual, "dismissed": sorted(self._dismissed), "holding": self._holding}

    def _write_state(self) -> None:
        with self._profile_store_lock(self._state_path):
            self._save(self._state_record(), self._state_path)

    def profile_state(self) -> dict[str, Any]:
        with self._lock:
            active = self._applied_id
            by = None if active is None else "main" if active == self._main_id else "manual" if active == self._manual else "rule"
            return {"mainProfileId": self._main_id, "activeProfileId": active, "activeBy": by}

    def _watch_rules_if_needed(self) -> None:
        """Check the rules only while an automatic profile exists."""
        with self._lock:
            if not self._closed and self._rules_thread is None and any(p["kind"] == "automatic" for p in self._profiles):
                self._rules_thread = threading.Thread(target=self._watch_rules, name="profile-rules", daemon=True)
                self._rules_thread.start()

    def _watch_rules(self) -> None:
        while not self._stopping.is_set():
            try:
                with self._lock:
                    if not any(p["kind"] == "automatic" for p in self._profiles):
                        self.check_rules(apps=frozenset())  # settle after an external deletion as well
                        self._rules_thread = None
                        return
                self.check_rules()
            except Exception:
                LOGGER.exception("Checking automatic profiles failed")
            self._rules_wake.wait(RULES_INTERVAL)
            self._rules_wake.clear()

    def check_rules(self, now: datetime | None = None, apps: frozenset[str] | None = None) -> None:
        """Apply the profile that should be active now (the clock and running programs decide)."""
        with self._lock:
            profiles = [{key: p[key] for key in ("id", "kind", "trigger")}
                        for p in self._profiles if p["kind"] == "automatic"]
        if apps is None:
            apps = profile_rules.running_apps() if profile_rules.needs_apps(profiles) else frozenset()
        holding = profile_rules.active(profiles, now or datetime.now(), apps)
        with self._lock:
            if self._closed:
                return
            current_rules = [{key: p[key] for key in ("id","kind","trigger")}
                             for p in self._profiles if p["kind"] == "automatic"]
            if profiles != current_rules:
                self._rules_wake.set()
                return  # a rule changed during the process scan; recompute from its committed values
            before = self._selection()
            previous = (self._manual, self._dismissed.copy(), self._holding, self._applied_id)
            if self._holding is not None and set(holding) != set(self._holding):
                self._manual = None  # a rule started or ended: the rules decide again
            self._holding = holding
            self._dismissed &= set(holding)  # set aside only until its rule ends
            self._settle(before)
            if previous[3] == self._applied_id and previous[:3] != (self._manual, self._dismissed, self._holding):
                try:
                    self._write_state()
                except Exception:
                    self._manual, self._dismissed, self._holding, self._applied_id = previous
                    raise

    def _selection(self):
        return self._main_id, self._applied_id, self._manual, self._dismissed.copy(), self._holding

    def _settle(self, before) -> None:
        """Give the devices the profile that should be active, if they do not have it."""
        holding = [i for i in self._holding or () if i not in self._dismissed]
        target = self._manual or (holding[0] if holding else None) or self._main_id
        if target is not None and target != self._applied_id:
            self._switch(target, before)

    def _switch(self, profile_id: str, before) -> None:
        profile = self._profile(profile_id)
        # The state file is the commit point. All device targets are derived from
        # this profile on startup as well as here, even after an interrupted write.
        try:
            if "lighting" not in profile:
                self._store_profile({**profile, "lighting": deepcopy(light_sync.DEFAULT)})
            self._applied_id = profile_id
            self._write_state()
        except Exception:
            self._main_id, self._applied_id, self._manual, self._dismissed, self._holding = before
            raise
        self._unfinished_profile = profile_id
        self._finish_profile()
        self.devices_revision += 1  # an open window shows the new settings and active profile
        LOGGER.info("Profile %s applied", profile_id)

    def _finish_profile(self):
        if self._unfinished_profile is not None:
            self._install_profile_snapshot(self._profile(self._unfinished_profile))
            self._configure_lights()
            self._unfinished_profile = None

    def _install_profile_snapshot(self, profile):
        snapshot = deepcopy(self._validate_snapshot(profile["settings"]))
        if self.mode == "hardware":
            self._pending = {device for device, values in snapshot.items() if values}
            self._profile_pending = self._pending.copy()
            self._recheck.set()
        else:
            self.provider.restore_profile(snapshot)
        self._sync_config = deepcopy(profile.get("lighting", light_sync.DEFAULT))

    def _current_snapshot(self) -> dict[str, dict[str, Any]]:
        devices = self.provider.devices()
        if self.mode != "hardware":
            return {d.id: d.settings for d in devices}
        # The mouse cannot report its settings, and a device that is off reports none: the
        # settings this app last gave each device count.
        with self._profile_store_lock(self._desired_path):
            desired = self._read_desired()
        return {d.id: {**d.settings, **desired.get(d.id, {})} for d in devices}

    @staticmethod
    def _name(name: Any) -> str:
        if not isinstance(name, str) or not name.strip() or len(name.strip()) > 64 or any(ord(c) < 32 for c in name):
            raise ApiError(400, "invalid_name", "Profile name must contain 1–64 visible characters.")
        try:
            name.encode("utf-8")
        except UnicodeEncodeError:
            raise ApiError(400, "invalid_name", "Profile name must contain valid Unicode characters.") from None
        return name.strip()

    def _validate_snapshot(self, settings: Any) -> dict[str, dict[str, Any]]:
        if self.mode == "hardware":
            if not isinstance(settings, dict) or not all(isinstance(key, str) and key for key in settings):
                raise ValueError("Invalid hardware settings snapshot.")
            for values in settings.values():
                validate_settings_shape(values)
            return settings
        devices = self.provider.devices()
        if not isinstance(settings, dict) or set(settings) != {d.id for d in devices}:
            raise ValueError("Profile must include every known device.")
        for device in devices:
            # Older snapshots may predate settings added later (e.g. backlight); unknown ones fail.
            validate_settings(device, settings[device.id])
        return settings

    def _observe(self, include_snapshot, known_version=None):
        for _ in range(3):
            with self._lock:
                self._finish_profile()
                revision, settings_revision = self.devices_revision, self._settings_revision
            devices = [d.to_dict() for d in self.provider.devices()]
            with self._lock:
                if (revision, settings_revision) != (self.devices_revision, self._settings_revision):
                    continue
                if self.mode == "hardware" and not self.profile_recovery:
                    with self._profile_store_lock(self._desired_path):
                        desired = self._read_desired()
                    for device in devices:
                        device["desiredSettings"] = deepcopy(desired.get(device["id"], {}))
                if not include_snapshot:
                    return devices
                if not self.profile_recovery:
                    with self._profile_store_lock():
                        self._refresh_profiles()
                version = str(self._profile_version)
                result = {"mode": self.mode, "devicesRevision": revision, "devices": devices,
                          "lighting": self.light_sync(), "profileState": self.profile_state(),
                          "assignments": self.automation.state(), "profilesVersion": version}
                if self.profile_recovery:
                    result["profileRecovery"] = True
                if known_version != version:
                    result["profiles"] = deepcopy(self._profiles)
                return result
        raise ApiError(503, "devices_changed", "Devices changed during refresh. Please retry.")

    def devices(self) -> list[dict[str, Any]]:
        return self._observe(False)

    def snapshot(self, known_version=None):
        return self._observe(True, known_version)

    def _read_desired(self):
        active = self._profile(self._applied_id)
        if self.mode == "hardware" and active is not None:
            return deepcopy(active["settings"])
        if not self._desired_path.exists():
            return {}
        if self._desired_path.stat().st_size > 1024 * 1024:
            raise ValueError("Hardware settings store exceeds 1 MiB.")
        return self._validate_snapshot(json.loads(self._desired_path.read_text(encoding="utf-8")))

    def _apply_hardware(self, updates):
        devices = {device.id: device for device in self.provider.devices()}
        pending = {key: values for key, values in updates.items() if values}
        for device_id, values in pending.items():
            device = devices.get(device_id)
            if device is None or device.connection != "connected":
                raise ApiError(409, "device_disconnected", f"Device {device_id} is not connected.")
            validate_settings(device, values)
        applied = []
        receipts = {}
        for device_id, values in pending.items():
            # The active profile (or the workspace without a profile) owns intent.
            if self._applied_id is not None:
                self._remember(device_id, values)
            else:
                with self._profile_store_lock(self._desired_path):
                    desired = self._read_desired()
                    desired[device_id] = merge_settings(desired.get(device_id, {}), values)
                    self._save(desired, self._desired_path)
            retrying = device_id in self._pending
            target = self._read_desired()[device_id] if retrying else values
            if device_id in self._profile_pending:
                target = self._profile_target(devices[device_id], target)
            self._pending.add(device_id)
            try:
                receipts.update(self.provider.apply({device_id: deepcopy(target)}) or {})
                applied.append(device_id)
                self._pending.discard(device_id)
                self._profile_pending.discard(device_id)
            except (ApiError, OSError, RuntimeError, ValueError) as exc:
                self._recheck.set()
                LOGGER.warning("Saved settings for %s are pending: %s", device_id, exc)
                raise ApiError(409, "saved_hardware_pending", "Settings saved. Device delivery failed and will be retried.",
                               {"appliedDeviceIds": applied, "failedDeviceId": device_id,
                                "devices": [d.to_dict() for d in self.provider.devices()],
                                "partialApplyPossible": True}) from exc

        return receipts

    def _watch_devices(self):
        """Apply the saved settings at startup and keep them applied: the mouse and headset
        forget them when they power off (they are not stored on the devices), and nothing else
        applies them when the app starts."""
        while not self._stopping.is_set():
            try:
                self.restore_settings()
            except Exception:
                LOGGER.exception("Restoring saved settings failed")
            self._recheck.wait(RESTORE_INTERVAL)
            self._recheck.clear()

    def devices_changed(self, device_ids) -> None:
        """Devices appeared, came back or changed connection (seconds after it happened): restore
        their settings now and let the window and the tray update."""
        with self._presence_lock:
            for device in device_ids:
                self._sessions[device] = self._sessions.get(device, 0) + 1
                self._restored.discard(device)
                self._routed.discard(device)
        self.devices_revision += 1
        self.recheck_devices()
        for listener in list(self._device_listeners):
            try:
                listener()
            except Exception:
                LOGGER.exception("Device listener failed")

    def add_device_listener(self, listener) -> None:
        self._device_listeners.append(listener)

    def recheck_devices(self) -> None:
        """Check devices now instead of at the next interval (e.g. after the computer woke up)."""
        forget = getattr(self.provider, "forget_readings", None)
        if forget is not None:
            forget()  # readings from before sleep are stale
        self._recheck.set()

    def restore_settings(self) -> None:
        """Send the saved settings to a device that appeared or came back, and to a device that
        reports different settings (e.g. the headset was switched off and on between checks)."""
        with self._lock:
            if self._closed:
                return
            self._finish_profile()
        with self._presence_lock:
            sessions = self._sessions.copy()
        ready = {d.id: d for d in self.provider.devices()
                 if d.connection == "connected" and (d.status or {}).get("code") == "connected"}
        with self._presence_lock:
            self._routed.intersection_update(ready)
            self._restored &= set(ready)  # a device that went away is restored again when it returns
        for device_id, device in ready.items():
            if self._stopping.is_set():
                return
            with self._presence_lock:
                returned = device_id not in self._restored
                route_all = device_id not in self._routed
            if route_all:
                self.automation.reapply(device_id)
                with self._presence_lock:
                    if sessions.get(device_id, 0) == self._sessions.get(device_id, 0):
                        self._routed.add(device_id)
            else:
                self.automation.reapply(device_id, pending_only=True)
            with self._lock:
                if self._closed:
                    return
                pending = device_id in self._pending
                reports = (device.telemetry or {}).get("writeVerification") == "readback"
                drift = device_id == "aerox-3" and (device.telemetry or {}).get("dpiNeedsRestore") is True
                if not returned and not pending and not reports and not drift:
                    continue
                with self._profile_store_lock(self._desired_path):
                    saved = self._read_desired().get(device_id, {})
                # A device that cannot report its settings only gets them again when it returns.
                differs = bool(saved) and (pending or not (reports and self._matches(device.settings, saved)))
                if drift and not returned and not pending:
                    saved = {"dpi": saved["dpi"]} if "dpi" in saved else {}
                    differs = bool(saved)
                if not returned and not pending and not ((reports or drift) and differs):
                    continue
                try:
                    if differs:
                        target = deepcopy(saved)
                        if device_id in self._profile_pending:
                            target = self._profile_target(device, target)
                        self.provider.apply({device_id: validate_settings(device, target)})
                        self.devices_revision += 1
                except (ApiError, OSError, RuntimeError, ValueError) as exc:
                    self._pending.add(device_id)
                    LOGGER.warning("Saved settings for %s not applied yet: %s", device_id, exc)
                    continue  # leave the settings restore pending independently of routing
                self._pending.discard(device_id)
                self._profile_pending.discard(device_id)
            with self._presence_lock:
                if sessions.get(device_id, 0) == self._sessions.get(device_id, 0):
                    self._restored.add(device_id)

    @staticmethod
    def _profile_target(device, saved):
        target = dict(saved)
        if device.id in light_sync.ZONES and "lightingColor" in target:
            zones = device.limits.get("lightingZones")
            if zones:
                target["lightingZones"] = {**dict.fromkeys(zones, target["lightingColor"]), **target.get("lightingZones", {})}
            if "static" in device.limits.get("lightingEffects", ()):
                target.setdefault("lightingEffect", "static")
            if device.limits.get("lightingSpeedEffects"):
                target.setdefault("lightingSpeed", "normal")
        return target

    @staticmethod
    def _matches(current, saved) -> bool:
        """Saved settings that matter for the saved mode equal the reported ones."""
        unused = set()
        effect = saved.get("lightingEffect", "static")
        if effect == "static":
            unused.add("lightingSpeed")
        if effect == "rainbow":
            unused |= {"lightingColor", "lightingZones"}  # the cycle shows every color
        if saved.get("backlightMode") != "manual":
            unused.add("backlightLevel")  # automatic mode picks the level itself
        if "lightingZones" in saved and "lightingZones" not in unused:
            observed = current.get("lightingZones", {})
            if any(observed.get(z) != c for z, c in saved["lightingZones"].items()):
                return False
            unused.add("lightingZones")
        return all(current.get(key) == value for key, value in saved.items() if key not in unused)
    def _check_profile(self, expected_profile):
        if self.profile_recovery:
            raise ApiError(409, "store_recovery", "Profile storage needs repair.")
        if expected_profile is not ... and expected_profile != self._applied_id:
            raise ApiError(409, "profile_changed", "The active profile changed. Review the settings before applying.")

    def update(self, device_id: str, values: Any, *, expected_profile=...) -> dict[str, Any]:
        with self._lock:
            self._check_profile(expected_profile)
            self._finish_profile()
            device = next((d for d in self.provider.devices() if d.id == device_id), None)
            if device is None:
                raise ApiError(404, "device_not_found", "Device not found.")
            validated = validate_settings(device, values)
            receipt = None
            if self.mode == "hardware":
                receipt = self._apply_hardware({device_id: validated}).get(device_id)
            else:
                self._remember(device_id, validated)
                self.provider.apply({device_id: validated})
            self._settings_revision += 1
            result = next(d for d in self.devices() if d["id"] == device_id)
            if receipt:
                result.setdefault("telemetry", {})["lastWrite"] = receipt
            return result

    def _remember(self, device_id: str, values: dict[str, Any]) -> None:
        """A change made while a profile is active belongs to that profile."""
        if not values:
            return
        if self._applied_id is None:
            if self.mode == "simulation":
                saved = self._read_desired() if self._desired_path.exists() else self._current_snapshot()
                saved[device_id] = merge_settings(saved.get(device_id, {}), deepcopy(values))
                self._save(saved, self._desired_path)
            return
        with self._profile_store_lock():
            self._refresh_profiles()
            profile = self._profile(self._applied_id)
            if profile is not None:
                updated = deepcopy(self._profiles)
                target = next(item for item in updated if item["id"] == profile["id"])
                target["settings"][device_id] = merge_settings(target["settings"].get(device_id, {}), deepcopy(values))
                self._save(updated)
                self._profiles = updated

    def profiles(self) -> list[dict[str, Any]]:
        if self.profile_recovery:
            return []
        with self._lock, self._profile_store_lock():
            self._refresh_profiles()
            return deepcopy(self._profiles)

    def _unique_name(self, name: str, profile_id: str | None = None) -> None:
        if any(p["name"].casefold() == name.casefold() and p["id"] != profile_id for p in self._profiles):
            raise ApiError(409, "duplicate_profile", "A profile with this name already exists.")

    def create_profile(self, body: Any) -> dict[str, Any]:
        """A main profile (only a name) or an automatic one (kind 'automatic' and its trigger),
        holding the current settings. The new profile becomes the active one: a main profile is
        chosen, an automatic one is active by hand so the changes made next configure it."""
        if not isinstance(body, dict) or "name" not in body or not set(body) <= {"name", "kind", "trigger"}:
            raise ApiError(400, "invalid_profile", "Supply a profile name, and for an automatic profile its rule.")
        kind = body.get("kind", "main")
        if kind not in ("main", "automatic") or (kind == "automatic") != ("trigger" in body):
            raise ApiError(400, "invalid_profile", "Supply a profile name, and for an automatic profile its rule.")
        name = self._name(body["name"])
        trigger = profile_rules.validate_trigger(body["trigger"]) if kind == "automatic" else None
        with self._lock, self._profile_store_lock():
            self._refresh_profiles()
            # An automatic profile needs a main profile to return to: the current settings become one.
            default = kind == "automatic" and self._main_id is None
            if len(self._profiles) + 1 + default > 100:
                raise ApiError(409, "profile_limit", "The 100-profile limit has been reached.")
            self._unique_name(name)
            snapshot = self._current_snapshot()
            profiles = list(self._profiles)
            if default:
                base, number = DEFAULT_PROFILE[self.language()], 1
                taken = {p["name"].casefold() for p in profiles} | {name.casefold()}
                while (fallback := base if number == 1 else f"{base} {number}").casefold() in taken:
                    number += 1
                main = {"id": uuid.uuid4().hex, "name": fallback, "kind": "main", "settings": deepcopy(snapshot), "lighting": self.light_sync()}
                profiles.append(main)
            profile = {"id": uuid.uuid4().hex, "name": name, "kind": kind, "settings": snapshot, "lighting": self.light_sync()}
            if trigger is not None:
                profile["trigger"] = trigger
            profiles.append(profile)
            self._save({"active": profile["id"], "added": [p["id"] for p in profiles[len(self._profiles):]]},
                       self._creation_path)
            previous = self._main_id, self._applied_id, self._manual, self._dismissed.copy(), self._last_creation
            self._save(profiles)
            self._profiles = profiles
            if default:
                self._main_id = main["id"]
            if kind == "main":
                self._choose_main(profile["id"])
            else:
                self._manual = profile["id"]
            self._last_creation = profile["id"]
            self._applied_id = profile["id"]  # it holds the current settings: nothing to send
            try:
                self._write_state()
            except Exception:
                self._main_id, self._applied_id, self._manual, self._dismissed, self._last_creation = previous
                self._profiles = self._profiles[:-1-int(default)]
                self._recover_creation()
                raise
            self._discard_creation_record()
            self.cs2.select(False)
            self._watch_rules_if_needed()
            self._rules_wake.set()
            return deepcopy(profile)

    def update_profile(self, profile_id: str, body: Any) -> dict[str, Any]:
        """Rename a profile or change an automatic profile's rule."""
        if not isinstance(body, dict) or not body or not set(body) <= {"name", "trigger"}:
            raise ApiError(400, "invalid_profile", "Supply a new name and/or rule.")
        name = self._name(body["name"]) if "name" in body else None
        with self._lock, self._profile_store_lock():
            self._refresh_profiles()
            profile = self._profile(profile_id)
            if profile is None:
                raise ApiError(404, "profile_not_found", "Profile not found.")
            if "trigger" in body and profile["kind"] != "automatic":
                raise ApiError(400, "invalid_profile", "Only automatic profiles have a rule.")
            trigger = profile_rules.validate_trigger(body["trigger"]) if "trigger" in body else None
            profile = profile.copy()
            if name is not None:
                self._unique_name(name, profile_id)
                profile["name"] = name
            if trigger is not None:
                profile["trigger"] = trigger
            self._store_profile(profile)
            self._rules_wake.set()  # the new rule may hold now
            return deepcopy(profile)

    def _store_profile(self, profile):
        updated = [profile if p["id"] == profile["id"] else p for p in self._profiles]
        self._save(updated)
        self._profiles = updated

    def _choose_main(self, profile_id: str) -> None:
        self._main_id = profile_id
        self._manual = None
        # Choosing a main profile sets aside the automatic ones active now, until their rule ends.
        self._dismissed = set(self._holding or ())

    def activate(self, profile_id: str) -> dict[str, Any]:
        """Choose a main profile, or apply an automatic one by hand (until a rule starts or ends)."""
        with self._lock:
            with self._profile_store_lock():
                self._refresh_profiles()
                profile = self._profile(profile_id)
                if profile is None:
                    raise ApiError(404, "profile_not_found", "Profile not found.")
                self._validate_snapshot(profile["settings"])
                before = self._selection()
                if profile["kind"] == "main":
                    self._choose_main(profile_id)
                else:
                    self._manual = profile_id
                self._switch(profile_id, before)  # again even when active: the devices may have drifted
            self.cs2.select(False)
            if self.mode == "hardware":
                self.restore_settings()  # devices that are off get it when they come back
            return {"devices": self.devices(), "profile": deepcopy(profile), "profileState": self.profile_state()}

    def delete_profile(self, profile_id: str) -> list[dict[str, Any]]:
        with self._lock, self._profile_store_lock():
            self._refresh_profiles()
            profiles = [p for p in self._profiles if p["id"] != profile_id]
            if len(profiles) == len(self._profiles):
                raise ApiError(404, "profile_not_found", "Profile not found.")
            if profile_id == self._main_id and profiles:
                raise ApiError(409, "main_profile_in_use", "Choose another main profile before deleting this one.")
            before = self._state_record()
            main = None if self._main_id == profile_id else self._main_id
            manual = None if self._manual == profile_id else self._manual
            holding = [i for i in self._holding or () if i != profile_id]
            dismissed = self._dismissed - {profile_id}
            active = self._applied_id
            if active == profile_id:
                active = manual or next((i for i in holding if i not in dismissed), main)
                if not profiles:
                    # Stage the workspace fallback while the active profile still owns intent.
                    snapshot = self._read_desired() if self.mode == "hardware" else self._current_snapshot()
                    self._save(snapshot, self._desired_path)
                    self._save(self._sync_config, self._sync_path)
            after = {"lastCreatedProfileId":self._last_creation, "mainProfileId":main, "manual":manual, "holding":holding,
                     "dismissed":sorted(dismissed), "appliedProfileId":active}
            self._save({"id":profile_id, "before":before}, self._deletion_path)
            try:
                self._save(after, self._state_path)
                self._save(profiles)
            except Exception:
                self._recover_deletion()
                raise
            self._profiles = profiles
            self._main_id, self._manual, self._holding, self._dismissed = main, manual, holding, dismissed
            self._applied_id = active
            self._unfinished_profile = active if before["appliedProfileId"] != active else self._unfinished_profile
            try:
                self._deletion_path.unlink()
            except OSError as exc:
                LOGGER.warning("Profile deletion cleanup pending: %s", exc)
            self._finish_profile()
            self.devices_revision += 1
            return deepcopy(profiles)

    def _reset_files(self):
        from .cs2 import CS2Profile
        return (self._path, self._state_path, self._desired_path, self._sync_path,
                self._assignments_path, CS2Profile.storage_path(self._path.parent, self.mode))

    def _recover_profile_reset(self):
        # Removing the journal commits all six local stores together.
        if self._reset_path.exists():
            before = json.loads(self._reset_path.read_text(encoding="utf8"))
            paths = self._reset_files()
            if not isinstance(before, dict) or not before.keys() <= {path.name for path in paths}:
                raise ValueError("Invalid reset journal; files preserved.")
            for path in paths:
                if path.name not in before:
                    path.unlink(missing_ok=True)
                elif not path.exists() or json.loads(path.read_text(encoding="utf8")) != before[path.name]:
                    self._save(before[path.name], path)
            self._reset_path.unlink()

    def clear_data(self) -> dict[str, Any]:
        if self.automation.store_unavailable or self.profile_recovery:
            raise ApiError(409, "store_recovery", "Repair local storage before clearing data.")
        # Match the CS2 save lock order. Never join the GSI worker under the service lock.
        with self.cs2.lifecycle:
            with self._lock, self.automation._lock, self._profile_store_lock(), self._profile_store_lock(self._assignments_path):
                self._refresh_profiles(watch_rules=False)
                files = self._reset_files()
                before = {p.name: json.loads(p.read_text(encoding="utf8")) for p in files if p.exists()}
                resets = self.automation.default_requests()
                cleanup = self.cs2.cleanup_record() if self.cs2.path.name in before else None
                self._save(before, self._reset_path)
                try:
                    for path in files:
                        if path == self._assignments_path and resets:
                            self._save(resets, path)
                        elif path == self.cs2.path and cleanup:
                            self._save(cleanup, path)
                        else:
                            path.unlink(missing_ok=True)
                    self._reset_path.unlink()
                except (ApiError, OSError) as exc:
                    self._recover_profile_reset()
                    raise ApiError(500, "persistence_failed", "Local settings could not be cleared.") from exc
                self._profiles = []
                self._forget_missing()
                self._unfinished_profile = self._holding = self._last_creation = None
                self._pending.clear()
                self._profile_pending.clear()
                self._sync_config = deepcopy(light_sync.DEFAULT)
                self.automation.install_default_requests(resets)
                self.cs2.prepare_clear()
                self._configure_lights()
                self.devices_revision += 1
            self.cs2.finish_clear()
        for device in resets:
            self.automation.reapply(device, pending_only=True)
        if self.cs2.status == "Configuration Error":
            raise ApiError(409, "clear_cs2_pending", "Local settings were cleared. CS2 configuration cleanup is pending.")
        return {"profiles": [], "assignments": self.automation.state(), "profileState": self.profile_state()}

    def _configure_lights(self):
        if isinstance(self.provider, HardwareProvider):
            player = getattr(self.provider.manager, "sync_player", None)
            if player is not None:
                seed = getattr(self.provider.manager, "seed_lighting_levels", None)
                if seed is not None:
                    with self._profile_store_lock(self._desired_path):
                        seed(self._read_desired())
                self._play_lights()

    def _play_lights(self):
        player = getattr(getattr(self.provider, "manager", None), "sync_player", None)
        if not self.profile_recovery and isinstance(self.provider, HardwareProvider) and player is not None:
            config = self._sync_config
            if self.cs2.overlay:
                config = {**config, "_game": self.cs2.overlay}
            player.configure(config)

    def lighting_delivery(self):
        player = getattr(getattr(self.provider, "manager", None), "sync_player", None)
        with self._lock:
            result = dict(player.delivery) if player is not None else {}
            result.update({device: "pending" for device in self._pending if device in light_sync.ZONES})
            return result

    def light_sync(self):
        with self._lock:
            return deepcopy(self._sync_config)

    def set_light_sync(self, body, *, expected_profile=...):
        try:
            config = light_sync.validate(body)
        except ValueError as exc:
            raise ApiError(400, "invalid_light_sync", str(exc)) from exc
        with self._lock, self._profile_store_lock():
            self._check_profile(expected_profile)
            self._finish_profile()
            self._refresh_profiles()
            profile = self._profile(self._applied_id)
            if profile is not None:
                self._store_profile({**profile, "lighting": deepcopy(config)})
            else:
                self._save(config, self._sync_path)
            self._sync_config = deepcopy(config)
            self._configure_lights()
            return self.light_sync()

    def language(self) -> str:
        return self._language or system_language()

    def preferences(self) -> dict[str, Any]:
        preferences = {"language": self.language()}
        if "mouseIdleMinutes" in self._stored_preferences:
            preferences["mouseIdleMinutes"] = self._stored_preferences["mouseIdleMinutes"]
        if self._configure_osd or "batteryOsd" in self._stored_preferences:
            preferences["batteryOsd"] = self._osd_options()
        indicators = self._stored_preferences.get("trayBatteryIndicators")
        if type(indicators) is bool:
            preferences["trayBatteryIndicators"] = indicators
        mouse_idle = self._stored_preferences.get("mouseLightIdle")
        if type(mouse_idle) is bool:
            preferences["mouseLightIdle"] = mouse_idle
        # Missing when the app cannot be started by Windows (simulation tests, a source checkout).
        if self._autostart is not None and self._autostart.available:
            preferences["startWithWindows"] = self._autostart.enabled()
        return preferences

    def update_preferences(self, body: Any) -> dict[str, Any]:
        if isinstance(body, dict) and set(body) == {"language", "languageSession", "languageSequence"}:
            session, sequence = body["languageSession"], body["languageSequence"]
            if not isinstance(session, str) or len(session) != 36 or type(sequence) is not int or sequence < 1:
                raise ApiError(400, "invalid_preferences", "Invalid language edit.")
            with self._lock:
                if sequence <= self._language_sequences.get(session, 0):
                    return self.preferences()
                if body["language"] not in LANGUAGES:
                    raise ApiError(400, "invalid_preferences", "Language must be tr or en.")
                self._store_preferences({"language": body["language"]})
                result = self.preferences()
                self._language_sequences[session] = sequence
                if len(self._language_sequences) > 64:
                    del self._language_sequences[next(iter(self._language_sequences))]
                return result
        if not isinstance(body, dict) or not body or not set(body) <= {"language", "startWithWindows", "mouseLightIdle", "mouseIdleMinutes", "trayBatteryIndicators", "batteryOsd"}:
            raise ApiError(400, "invalid_preferences", "Invalid preferences.")
        if "mouseIdleMinutes" in body and (type(body["mouseIdleMinutes"]) is not int or not 1 <= body["mouseIdleMinutes"] <= MAX_IDLE_MINUTES):
            raise ApiError(400, "invalid_preferences", "Invalid idle duration.")
        if "batteryOsd" in body:
            options = body["batteryOsd"]
            if not isinstance(options, dict) or options.keys() != DEFAULT_OSD.keys() or any(type(v) is not bool for v in options.values()):
                raise ApiError(400, "invalid_preferences", "Invalid battery OSD options.")
        if "trayBatteryIndicators" in body and type(body["trayBatteryIndicators"]) is not bool:
            raise ApiError(400, "invalid_preferences", "trayBatteryIndicators must be true or false.")
        if "mouseLightIdle" in body and type(body["mouseLightIdle"]) is not bool:
            raise ApiError(400, "invalid_preferences", "mouseLightIdle must be true or false.")
        if "language" in body and body["language"] not in LANGUAGES:
            raise ApiError(400, "invalid_preferences", "Language must be tr or en.")
        if "startWithWindows" in body:
            if type(body["startWithWindows"]) is not bool:
                raise ApiError(400, "invalid_preferences", "startWithWindows must be true or false.")
            if self._autostart is None or not self._autostart.available:
                raise ApiError(409, "autostart_unavailable", "Starting with Windows is available only in the installed app.")
        self._store_preferences(body)
        return self.preferences()

    def _osd_options(self, preferences=None):
        raw = (self._stored_preferences if preferences is None else preferences).get("batteryOsd")
        return {key: raw[key] if isinstance(raw, dict) and type(raw.get(key)) is bool else default
                for key, default in DEFAULT_OSD.items()}

    def bind_osd(self, configure, preview):
        with self._lock:
            self._configure_osd, self._preview_osd = configure, preview
            configure(self._osd_options())

    def test_osd(self, body):
        if not isinstance(body, dict) or set(body) != {"event"} or body["event"] not in EVENTS:
            raise ApiError(400, "invalid_preferences", "Invalid OSD event.")
        if not self._preview_osd or not self._preview_osd(body["event"]):
            raise ApiError(409, "osd_unavailable", "The notification is disabled, unavailable or already queued.")
        return {"queued": True}

    def bind_battery_indicators(self, configure) -> None:
        with self._lock:
            configure(self._stored_preferences.get("trayBatteryIndicators") is not False)
            self._configure_battery_indicators = configure

    def bind_mouse_idle(self, configure) -> None:
        with self._lock:
            configure(self._stored_preferences.get("mouseLightIdle") is True, self._stored_preferences.get("mouseIdleMinutes", 30))
            self._configure_mouse_idle = configure

    def set_mouse_light_idle(self, dark: bool) -> None:
        self.provider.manager.set_mouse_light_idle(dark)

    def _store_preferences(self, changes: dict) -> None:
        with self._lock, self._profile_store_lock(self._preferences_path):
            previous = _saved_preferences(self._preferences_path.parent, self._preferences_path.name, strict=True)
            stored = {key: value for key, value in changes.items() if key != "startWithWindows"}
            updated = {**previous, **stored}
            effects = []
            if {"mouseLightIdle", "mouseIdleMinutes"} & stored.keys() and self._configure_mouse_idle:
                def idle_args(config):
                    return (config.get("mouseLightIdle") is True, config.get("mouseIdleMinutes", 30))
                effects.append((self._configure_mouse_idle, idle_args(updated), idle_args(previous), "mouse_idle_unavailable"))
            if "batteryOsd" in stored and self._configure_osd:
                effects.append((self._configure_osd, (self._osd_options(updated),), (self._osd_options(previous),), "osd_unavailable"))
            if "trayBatteryIndicators" in stored and self._configure_battery_indicators:
                effects.append((self._configure_battery_indicators, (updated["trayBatteryIndicators"],),
                                (previous.get("trayBatteryIndicators", True),), "indicators_unavailable"))
            if "startWithWindows" in changes:
                effects.append((self._autostart.set, (changes["startWithWindows"],),
                                (self._autostart.enabled(),), "autostart_failed"))
            if stored:
                self._save(updated, self._preferences_path)
            attempted = []
            for callback, args, before, code in effects:
                attempted.append((callback, before))
                try:
                    callback(*args)
                except (OSError, RuntimeError, ValueError) as exc:
                    if stored:
                        self._save(previous, self._preferences_path)
                    for undo, original in reversed(attempted):
                        try:
                            undo(*original)
                        except (OSError, RuntimeError, ValueError):
                            LOGGER.exception("Native preference rollback failed")
                    raise ApiError(500, code, "The preference could not be applied.") from exc
            self._stored_preferences = updated
            language = changes.get("language")
            if language is None:
                return
            self._language = language
            listeners = list(self._preference_listeners)
        for listener in listeners:
            try:
                listener(language)
            except Exception:
                # Native tray/title refresh must not fail the saved preference.
                LOGGER.exception("Language listener failed")

    def add_preference_listener(self, listener) -> None:
        with self._lock:
            self._preference_listeners.append(listener)

    def _save(self, profiles, path=None) -> None:
        path = path or self._path
        temporary = None
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                             prefix=".profiles-", suffix=".tmp", delete=False) as stream:
                temporary = Path(stream.name)
                json.dump(profiles, stream, ensure_ascii=False, indent=2, allow_nan=False)
                stream.flush()
                if path == self._path and stream.tell() > MAX_PROFILE_BYTES:
                    raise ApiError(409, "profile_store_full", "Profile storage is full. Shorten a rule or remove a profile.")
                os.fsync(stream.fileno())
            os.replace(temporary, path)
        except OSError as exc:
            raise ApiError(500, "persistence_failed", "Settings could not be saved to local storage.") from exc
        finally:
            if temporary is not None and temporary.exists():
                temporary.unlink()

    def close(self):
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._stopping.set()
        self.cs2.close()
        self._recheck.set()
        self._rules_wake.set()
        for worker in (self._restore_worker, self._rules_thread):
            if worker is not None and worker is not threading.current_thread():
                worker.join()
        try:
            self.automation.close()
        finally:
            close = getattr(self.provider, "close", None)
            if close is not None:
                close()
