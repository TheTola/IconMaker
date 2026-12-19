#!/usr/bin/env python3
"""
Non-UI workflows and archive-storage coordination for IconMaker.

GenOps sits between the UI/tray layers and the engine. It owns persisted
archive storage settings, app-event signaling, relocation workflows, and the
high-level conversion and maintenance entry points used by the rest of the app.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import sys
import time
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Callable, List, Sequence

from PySide6 import QtCore

import Gen2 as eng
import GenLog
from AppIdentity import APP_EXECUTABLE_NAME, APP_NAME, APP_ORG
from Gen2 import EnginePaths, ScanReport
from GenFolderIcons import ensure_iconmaker_folder_icons
from GenName import move_file_without_overwrite
from GeneratedImageInfo import copy_archive_records, record_archive_addition

EVENT_SEQ_KEY = "app_events/seq"
EVENT_TYPE_KEY = "app_events/type"
EVENT_DETAIL_KEY = "app_events/detail"
EVENT_TIME_KEY = "app_events/time"
ARCHIVE_STORAGE_ROOT_KEY = "archive_storage_root"
LEGACY_ARCHIVE_ROOT_KEY = "archive_root"
LEGACY_LIBRARY_ROOT_KEY = "library_root"
SAGE_URL_KEY = "sage/url"
DEFAULT_SAGE_URL = "https://chatgpt.com/g/g-68e8c5f35ff0819195a81c501942a072-sage-of-iconer"
STARTUP_TRAY_ENABLED_KEY = "startup/launch_tray"
PROMOTE_IMAGE_COPIES_KEY = "archive/promote_orphaned_copies"
REMOVE_EXTRA_IMAGE_COPIES_KEY = "archive/remove_extra_copies"
ARCHIVE_STORAGE_PAUSE_KEY = "app_state/archive_storage_pause"
ARCHIVE_STORAGE_PAUSE_REASON_KEY = "app_state/archive_storage_pause_reason"
WINDOWS_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
WINDOWS_STARTUP_APPROVAL_KEY = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"
WINDOWS_INSTALL_KEY = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\{05A985C7-DBA1-447B-B28A-90EF582B82C5}_is1"
_ICON_TEMP_NAME = re.compile(rf"{re.escape(eng.ICON_WRITE_TEMP_PREFIX)}[a-z0-9_]{{8}}\.tmp")

ProgressCB = Callable[[int, int, str], None]


class WindowsStartupStatus(Enum):
    ENABLED = "enabled"
    DISABLED = "disabled"
    UNREGISTERED = "unregistered"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class ArchiveStorageRelocationResult:
    ok: bool
    verified: bool
    source_deleted: bool
    files_copied: int
    message: str


@dataclass(frozen=True)
class ArchiveStorageRelocationPlan:
    source_root: Path
    target_root: Path
    source_files: List[Path]


@dataclass(frozen=True)
class GeneratedIconsCleanupResult:
    moved_images: int
    deleted_files: int
    failed_files: int


@dataclass(frozen=True)
class ConversionRequest:
    input_path: Path
    paths: EnginePaths
    sizes: Sequence[int]
    padding_mode: str
    recursive: bool = False
    overwrite: bool = True
    keep_alpha: bool = True
    autocrop: bool = False
    mirror: bool = True


@dataclass(frozen=True)
class ConversionResult:
    ok: bool
    converted: int
    skipped: int
    failed: int
    message: str
    failed_paths: tuple[Path, ...] = ()
    cancelled: bool = False


@dataclass(frozen=True)
class AppEvent:
    seq: int
    event_type: str
    detail: str
    timestamp: float


def _settings() -> QtCore.QSettings:
    return QtCore.QSettings(APP_ORG, APP_NAME)


def load_archive_storage_root(settings: QtCore.QSettings | None = None) -> Path | None:
    """
    Load the chosen archive storage root with migration from legacy keys.

    The app now uses archive-specific terminology, but older settings keys are
    still read and rewritten so existing users keep their configured storage.
    """
    s = settings or _settings()
    for key in (ARCHIVE_STORAGE_ROOT_KEY, LEGACY_ARCHIVE_ROOT_KEY, LEGACY_LIBRARY_ROOT_KEY):
        raw = str(s.value(key, "") or "").strip()
        if not raw:
            continue
        try:
            root = Path(raw).resolve()
        except Exception:
            continue
        if key != ARCHIVE_STORAGE_ROOT_KEY:
            s.setValue(ARCHIVE_STORAGE_ROOT_KEY, str(root))
            s.sync()
        return root
    return None


def save_archive_storage_root(path: str | Path, settings: QtCore.QSettings | None = None) -> Path | None:
    s = settings or _settings()
    raw = str(path or "").strip()
    if not raw:
        for key in (ARCHIVE_STORAGE_ROOT_KEY, LEGACY_ARCHIVE_ROOT_KEY, LEGACY_LIBRARY_ROOT_KEY):
            s.remove(key)
        s.sync()
        return None

    root = Path(raw).resolve()
    for key in (ARCHIVE_STORAGE_ROOT_KEY, LEGACY_ARCHIVE_ROOT_KEY, LEGACY_LIBRARY_ROOT_KEY):
        s.setValue(key, str(root))
    s.sync()
    return root


def _normalized_sage_url(value: str) -> str:
    raw = str(value or "").strip()
    url = QtCore.QUrl.fromUserInput(raw)
    if not raw or not url.isValid() or url.scheme().lower() not in {"http", "https"} or not url.host():
        raise ValueError("Enter a valid http:// or https:// URL.")
    return url.toString()


def load_sage_url(settings: QtCore.QSettings | None = None) -> str:
    s = settings or _settings()
    raw = str(s.value(SAGE_URL_KEY, DEFAULT_SAGE_URL) or "").strip()
    try:
        return _normalized_sage_url(raw)
    except ValueError:
        return DEFAULT_SAGE_URL


def save_sage_url(url: str, settings: QtCore.QSettings | None = None) -> str:
    normalized = _normalized_sage_url(url)
    s = settings or _settings()
    s.setValue(SAGE_URL_KEY, normalized)
    s.sync()
    return normalized


def load_launch_tray_at_startup(settings: QtCore.QSettings | None = None) -> bool:
    """Return whether the tray should register itself to launch at Windows startup."""
    s = settings or _settings()
    return bool(s.value(STARTUP_TRAY_ENABLED_KEY, True, type=bool))


def save_launch_tray_at_startup(enabled: bool, settings: QtCore.QSettings | None = None) -> None:
    """Persist the user's startup preference for the tray worker."""
    s = settings or _settings()
    s.setValue(STARTUP_TRAY_ENABLED_KEY, bool(enabled))
    s.sync()


def load_promote_image_copies(settings: QtCore.QSettings | None = None) -> bool:
    return bool((settings or _settings()).value(PROMOTE_IMAGE_COPIES_KEY, False, type=bool))


def load_remove_extra_image_copies(settings: QtCore.QSettings | None = None) -> bool:
    return bool((settings or _settings()).value(REMOVE_EXTRA_IMAGE_COPIES_KEY, False, type=bool))


def reconcile_image_copies(
    *,
    paths: EnginePaths,
    on_start_or_close: bool = False,
    directory: Path | None = None,
    logfn: Callable[[str], None] | None = None,
) -> tuple[int, int]:
    """Run live promotion, and delete extra copies only at startup or close."""
    settings = _settings()
    return eng.reconcile_archive_image_copies(
        paths=paths,
        promote_missing=load_promote_image_copies(settings),
        remove_extra=on_start_or_close and load_remove_extra_image_copies(settings),
        directory=directory,
        logfn=logfn,
    )


def _startup_launcher_command(current_command: str = "") -> str:
    """Prefer the installed tray when running IconForge from source."""
    if getattr(sys, "frozen", False):
        return f'"{Path(sys.executable).resolve()}" --mode tray'

    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, WINDOWS_INSTALL_KEY) as key:
            location, _ = winreg.QueryValueEx(key, "InstallLocation")
        if isinstance(location, str) and location:
            installed = Path(location) / APP_EXECUTABLE_NAME
            if installed.is_absolute() and installed.is_file():
                return f'"{installed.resolve()}" --mode tray'
    except OSError:
        pass

    local_app_data = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    installed = local_app_data / "Programs" / APP_NAME / APP_EXECUTABLE_NAME
    if installed.is_absolute() and installed.is_file():
        return f'"{installed.resolve()}" --mode tray'

    if current_command.startswith('"'):
        filename, _, arguments = current_command[1:].partition('"')
        previous = Path(filename)
        if (
            arguments.strip() == "--mode tray"
            and previous.name.casefold() == APP_EXECUTABLE_NAME.casefold()
            and previous.is_absolute()
            and previous.is_file()
        ):
            return current_command

    base = Path(__file__).resolve().parent
    launcher = base / "IconMakerMaster.py"
    if not launcher.exists():
        launcher = base / "IconMaker.py"
    return f'"{Path(sys.executable).resolve()}" "{launcher.resolve()}" --mode tray'


def windows_tray_startup_status() -> WindowsStartupStatus:
    """Read the tray registration and the separate Windows Startup Apps choice."""
    if os.name != "nt":
        return WindowsStartupStatus.UNKNOWN

    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, WINDOWS_RUN_KEY) as key:
            command, _ = winreg.QueryValueEx(key, APP_NAME)
        if not isinstance(command, str) or not command.strip():
            return WindowsStartupStatus.UNREGISTERED
    except FileNotFoundError:
        return WindowsStartupStatus.UNREGISTERED
    except OSError:
        return WindowsStartupStatus.UNKNOWN

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, WINDOWS_STARTUP_APPROVAL_KEY) as key:
            approval, value_type = winreg.QueryValueEx(key, APP_NAME)
    except FileNotFoundError:
        return WindowsStartupStatus.ENABLED
    except OSError:
        return WindowsStartupStatus.UNKNOWN

    if value_type == winreg.REG_BINARY and isinstance(approval, bytes) and len(approval) >= 4:
        state = int.from_bytes(approval[:4], "little")
        if state in (2, 6):
            return WindowsStartupStatus.ENABLED
        if state in (3, 7):
            return WindowsStartupStatus.DISABLED
    return WindowsStartupStatus.UNKNOWN


def apply_launch_tray_at_startup(
    enabled: bool | None = None,
    settings: QtCore.QSettings | None = None,
) -> bool:
    """
    Apply the saved startup preference to the current platform.

    On Windows this writes or removes the current-user Run entry so the tray
    worker opens automatically at login. Other platforms keep the preference
    persisted without attempting platform-specific registration here.
    """
    s = settings or _settings()
    should_enable = load_launch_tray_at_startup(s) if enabled is None else bool(enabled)
    if os.name != "nt":
        return True

    try:
        import winreg

        if should_enable:
            access = winreg.KEY_QUERY_VALUE | winreg.KEY_SET_VALUE
            with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, WINDOWS_RUN_KEY, 0, access) as key:
                try:
                    current, current_type = winreg.QueryValueEx(key, APP_NAME)
                except FileNotFoundError:
                    current, current_type = "", None
                command = _startup_launcher_command(current if isinstance(current, str) else "")
                if command != current or current_type != winreg.REG_SZ:
                    winreg.SetValueEx(key, APP_NAME, 0, winreg.REG_SZ, command)
        else:
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, WINDOWS_RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
                    winreg.DeleteValue(key, APP_NAME)
            except FileNotFoundError:
                pass
        return True
    except Exception as exc:
        _ops_log(f"startup registration failed: {type(exc).__name__}: {exc}", level="error")
        return False


def _ops_log(message: str, *, level: str = "info") -> None:
    GenLog.write_line("ops", message, level=level)


def _safe_progress(progress_cb: ProgressCB | None, done: int, total: int, current: str) -> None:
    if progress_cb:
        try:
            progress_cb(done, total, current)
        except Exception:
            pass


def _iter_all_dirs(root: Path) -> List[str]:
    if not root.exists() or not root.is_dir():
        return []
    out = {str(root)}
    try:
        for p in root.rglob("*"):
            if p.is_dir():
                out.add(str(p))
    except Exception:
        pass
    return sorted(out)


def build_archive_storage_watch_paths(paths: EnginePaths) -> List[str]:
    try:
        paths.images_dir.mkdir(parents=True, exist_ok=True)
        paths.icons_dir.mkdir(parents=True, exist_ok=True)
    except Exception:
        pass
    ensure_iconmaker_folder_icons(paths)
    return _iter_all_dirs(paths.images_dir)


def publish_app_event(event_type: str, detail: str = "") -> AppEvent:
    """
    Publish a single app-wide event through QSettings.

    The UI and tray worker use this lightweight shared channel to coordinate
    refreshes and status changes without direct process coupling.
    """
    s = _settings()
    seq = int(s.value(EVENT_SEQ_KEY, 0) or 0) + 1
    ts = time.time()
    s.setValue(EVENT_SEQ_KEY, seq)
    s.setValue(EVENT_TYPE_KEY, event_type)
    s.setValue(EVENT_DETAIL_KEY, detail)
    s.setValue(EVENT_TIME_KEY, ts)
    s.sync()
    return AppEvent(seq, event_type, detail, ts)


def latest_app_event() -> AppEvent:
    s = _settings()
    return AppEvent(
        int(s.value(EVENT_SEQ_KEY, 0) or 0),
        str(s.value(EVENT_TYPE_KEY, "") or ""),
        str(s.value(EVENT_DETAIL_KEY, "") or ""),
        float(s.value(EVENT_TIME_KEY, 0.0) or 0.0),
    )


def set_archive_storage_pause(paused: bool, reason: str = "") -> None:
    s = _settings()
    s.setValue(ARCHIVE_STORAGE_PAUSE_KEY, bool(paused))
    s.setValue(ARCHIVE_STORAGE_PAUSE_REASON_KEY, reason)
    s.sync()
    publish_app_event("archive-storage-paused" if paused else "archive-storage-resumed", reason)


def is_archive_storage_paused() -> bool:
    return bool(_settings().value(ARCHIVE_STORAGE_PAUSE_KEY, False, type=bool))


def default_engine_paths() -> EnginePaths:
    try:
        return eng.default_engine_paths()
    except Exception:
        return EnginePaths.from_archive_storage_root(Path.home() / "Desktop")


def clean_generated_icons_dir(
    *,
    paths: EnginePaths,
    logfn: Callable[[str], None] | None = None,
    is_cancelled: Callable[[], bool] | None = None,
) -> GeneratedIconsCleanupResult:
    """Return misplaced images to the archive and remove expired icon temporary files."""
    if is_cancelled and is_cancelled():
        return GeneratedIconsCleanupResult(0, 0, 0)
    try:
        paths.images_dir.mkdir(parents=True, exist_ok=True)
        paths.icons_dir.mkdir(parents=True, exist_ok=True)
    except Exception as exc:
        if logfn:
            logfn(f"Icon folder cleanup failed: {type(exc).__name__}: {exc}")
        return GeneratedIconsCleanupResult(0, 0, 1)

    try:
        files: list[Path] = []
        for path in paths.icons_dir.rglob("*"):
            if is_cancelled and is_cancelled():
                return GeneratedIconsCleanupResult(0, 0, 0)
            if path.suffix.lower() in eng.IMAGE_EXTS or _ICON_TEMP_NAME.fullmatch(path.name):
                if path.is_file() and not path.is_symlink():
                    files.append(path)
        files.sort(key=lambda path: str(path).casefold())
    except Exception as exc:
        if logfn:
            logfn(f"Icon folder cleanup failed: {type(exc).__name__}: {exc}")
        return GeneratedIconsCleanupResult(0, 0, 1)

    moved_images = 0
    deleted_files = 0
    failed_files = 0
    for path in files:
        if is_cancelled and is_cancelled():
            break
        try:
            if path.suffix.lower() in eng.IMAGE_EXTS:
                relative = path.relative_to(paths.icons_dir)
                target = eng.unique_path(paths.images_dir / relative)
                target.parent.mkdir(parents=True, exist_ok=True)
                move_file_without_overwrite(path, target)
                record_archive_addition(target)
                moved_images += 1
                if logfn:
                    logfn(f"Moved misplaced image: {path} -> {target}")
            elif time.time() - path.stat().st_mtime >= 24 * 60 * 60:
                path.unlink()
                deleted_files += 1
                if logfn:
                    logfn(f"Deleted expired icon temporary file: {path}")
        except FileNotFoundError:
            continue
        except Exception as exc:
            failed_files += 1
            if logfn:
                logfn(f"Icon folder cleanup failed for {path}: {type(exc).__name__}: {exc}")

    return GeneratedIconsCleanupResult(moved_images, deleted_files, failed_files)


def full_archive_conversion_pass(
    *,
    paths: EnginePaths,
    sizes: Sequence[int],
    padding_mode: str,
    autocrop: bool = False,
    keep_alpha: bool = True,
    logfn: Callable[[str], None] | None = None,
    progress_cb: ProgressCB | None = None,
) -> ScanReport:
    """Explicitly rebuild every icon in the managed archive."""
    def on_progress(phase: str, done: int, total: int, path: Path | None) -> None:
        label = path.name if path is not None else phase
        _safe_progress(progress_cb, done, total, f"Updating archive: {label}")

    report = eng.scan_archive_sources_and_convert(
        paths=paths,
        overwrite=True,
        sizes=sizes,
        padding_mode=padding_mode,
        autocrop=autocrop,
        keep_alpha=keep_alpha,
        remove_orphans=False,
        logfn=logfn,
        progress_cb=on_progress,
    )
    _ops_log(
        f"full archive conversion: scanned={report.scanned} converted={report.converted} errors={report.errors}",
        level="error" if report.errors else "info",
    )
    return report


def run_archive_maintenance(
    *,
    paths: EnginePaths,
    overwrite: bool,
    sizes: Sequence[int],
    padding_mode: str,
    autocrop: bool,
    logfn: Callable[[str], None] | None = None,
    changed_images: Sequence[Path] = (),
) -> ScanReport:
    """
    Run maintenance against managed archive storage.

    Maintenance normalizes source-image names inside managed storage, generates
    missing icons (or rebuilds them when overwrite is requested), and moves
    orphaned icons to quarantine.
    """
    reconcile_image_copies(paths=paths, logfn=logfn)
    cleanup = clean_generated_icons_dir(paths=paths, logfn=logfn)
    report = eng.scan_archive_sources_and_convert(
        paths=paths,
        overwrite=overwrite and not changed_images,
        sizes=sizes,
        padding_mode=padding_mode,
        autocrop=autocrop,
        logfn=logfn,
        remove_orphans=True,
        orphan_action="quarantine",
    )
    changed_converted = 0
    changed_errors = 0
    for source in changed_images:
        source = Path(source)
        if not source.is_file():
            continue
        try:
            target = eng.archive_icon_path_for_source_image(source, paths=paths)
            ok, message = eng.make_ico(
                source, target, sizes=sizes, overwrite=False, refresh_stale=True,
                padding_mode=padding_mode, autocrop=autocrop, logfn=logfn,
            )
        except Exception as exc:
            ok, message = False, f"{type(exc).__name__}: {exc}"
        if not ok:
            changed_errors += 1
            if logfn:
                logfn(f"ERR: Could not update changed image {source.name}: {message}")
        elif not message.startswith("SKIP:"):
            changed_converted += 1
    if changed_converted or changed_errors or cleanup.failed_files:
        report = ScanReport(
            scanned=report.scanned,
            converted=report.converted + changed_converted,
            errors=report.errors + changed_errors + cleanup.failed_files,
            orphan_icons_removed=report.orphan_icons_removed,
            normalized_moves=report.normalized_moves,
        )
    _ops_log(
        "archive maintenance: "
        f"moved_images={cleanup.moved_images} deleted_invalid={cleanup.deleted_files} "
        f"converted={report.converted} orphans={report.orphan_icons_removed} normalized={report.normalized_moves}",
    )
    publish_app_event(
        "archive-storage-maintained",
        f"moved_images={cleanup.moved_images};deleted_invalid={cleanup.deleted_files};"
        f"converted={report.converted};orphans={report.orphan_icons_removed};normalized={report.normalized_moves}",
    )
    return report


def plan_archive_storage_relocation(source_root: Path, target_root: Path) -> ArchiveStorageRelocationPlan:
    src = Path(source_root).resolve()
    dst = Path(target_root).resolve()
    if not src.exists() or not src.is_dir():
        raise FileNotFoundError(f"Archive storage root does not exist: {src}")
    if src == dst:
        raise ValueError("Source and destination are the same folder.")
    if str(dst).startswith(str(src) + os.sep):
        raise ValueError("Destination cannot be inside the current archive storage root.")
    if str(src).startswith(str(dst) + os.sep):
        raise ValueError("Destination cannot be a parent of the current archive storage root.")

    source_images_dir = EnginePaths.from_archive_storage_root(src).images_dir
    if not source_images_dir.is_dir():
        raise FileNotFoundError(f"Archive source images folder does not exist: {source_images_dir}")

    files: List[Path] = []
    for dirpath, _dirnames, filenames in os.walk(source_images_dir):
        base = Path(dirpath)
        for filename in filenames:
            files.append(base / filename)

    return ArchiveStorageRelocationPlan(source_root=src, target_root=dst, source_files=sorted(files))


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def relocate_archive_storage(
    source_root: Path,
    target_root: Path,
    *,
    overwrite: bool = False,
    delete_source: bool = False,
    progress_cb: ProgressCB | None = None,
    is_cancelled: Callable[[], bool] | None = None,
) -> ArchiveStorageRelocationResult:
    """Copy the managed archive tree; ``overwrite`` is retained for callers but never permits replacing destination content."""
    def cancelled() -> bool:
        if not is_cancelled:
            return False
        try:
            return bool(is_cancelled())
        except Exception:
            return False

    try:
        set_archive_storage_pause(True, "relocating-archive-storage")
        plan = plan_archive_storage_relocation(source_root, target_root)
    except Exception as exc:
        set_archive_storage_pause(False, "")
        _ops_log(f"relocation setup failed: {type(exc).__name__}: {exc}", level="error")
        return ArchiveStorageRelocationResult(False, False, False, 0, str(exc))

    total = len(plan.source_files)
    copied = 0
    try:
        target_paths = EnginePaths.from_archive_storage_root(plan.target_root)
        if target_paths.images_dir.exists():
            if not target_paths.images_dir.is_dir() or any(target_paths.images_dir.iterdir()):
                return ArchiveStorageRelocationResult(
                    False, False, False, 0, f"Destination archive storage is not empty: {target_paths.images_dir}"
                )

        plan.target_root.mkdir(parents=True, exist_ok=True)
        target_paths.images_dir.mkdir(parents=True, exist_ok=True)
        target_paths.icons_dir.mkdir(parents=True, exist_ok=True)
        source_paths = EnginePaths.from_archive_storage_root(plan.source_root)
        source_images_dir = source_paths.images_dir
        for dirpath, _dirnames, _filenames in os.walk(source_images_dir):
            (plan.target_root / Path(dirpath).relative_to(plan.source_root)).mkdir(parents=True, exist_ok=True)
        for src_file in plan.source_files:
            if cancelled():
                return ArchiveStorageRelocationResult(False, False, False, copied, "Cancelled.")
            rel = src_file.relative_to(plan.source_root)
            dst_file = plan.target_root / rel
            dst_file.parent.mkdir(parents=True, exist_ok=True)
            if dst_file.exists():
                return ArchiveStorageRelocationResult(False, False, False, copied, f"Destination exists: {dst_file}")
            shutil.copy2(src_file, dst_file)
            copied += 1
            _safe_progress(progress_cb, copied, total, str(src_file))

        for src_file in plan.source_files:
            if cancelled():
                return ArchiveStorageRelocationResult(False, False, False, copied, "Cancelled during verification.")
            rel = src_file.relative_to(plan.source_root)
            dst_file = plan.target_root / rel
            if not dst_file.exists():
                return ArchiveStorageRelocationResult(False, False, False, copied, f"Verification failed: missing {dst_file}")
            if src_file.stat().st_size != dst_file.stat().st_size:
                return ArchiveStorageRelocationResult(False, False, False, copied, f"Verification failed: size mismatch for {rel}")
            if _sha256(src_file) != _sha256(dst_file):
                return ArchiveStorageRelocationResult(False, False, False, copied, f"Verification failed: content mismatch for {rel}")

        for dirpath, _dirnames, _filenames in os.walk(source_images_dir):
            rel = Path(dirpath).relative_to(plan.source_root)
            if not (plan.target_root / rel).is_dir():
                return ArchiveStorageRelocationResult(False, False, False, copied, f"Verification failed: missing folder {rel}")

        if plan_archive_storage_relocation(plan.source_root, plan.target_root).source_files != plan.source_files:
            return ArchiveStorageRelocationResult(False, False, False, copied, "Archive changed during relocation; source retained.")

        try:
            copy_archive_records(
                source_images_dir, target_paths.images_dir, archive_images=eng.list_archive_source_images(source_paths),
            )
        except (OSError, ValueError) as exc:
            _ops_log(f"Could not copy all Archive image metadata: {exc}", level="warning")

        if delete_source:
            shutil.rmtree(source_images_dir)

        ensure_iconmaker_folder_icons(target_paths)
        save_archive_storage_root(plan.target_root)
        publish_app_event("archive-storage-relocated", str(plan.target_root))
        _ops_log(f"archive storage relocation complete: {plan.source_root} -> {plan.target_root} files={copied}")
        return ArchiveStorageRelocationResult(True, True, delete_source, copied, "Archive storage relocation verified.")
    except Exception as exc:
        _ops_log(f"relocation failed after {copied} files: {type(exc).__name__}: {exc}", level="error")
        return ArchiveStorageRelocationResult(False, False, False, copied, str(exc))
    finally:
        set_archive_storage_pause(False, "")


def run_conversion(
    request: ConversionRequest,
    *,
    progress_cb: ProgressCB | None = None,
    logfn: Callable[[str], None] | None = None,
    is_cancelled: Callable[[], bool] | None = None,
) -> ConversionResult:
    def cancelled() -> bool:
        if not is_cancelled:
            return False
        try:
            return bool(is_cancelled())
        except Exception:
            return False

    input_path = Path(request.input_path)
    if not input_path.exists():
        _ops_log(f"conversion input missing: {input_path}", level="error")
        return ConversionResult(False, 0, 0, 0, "ERR: Input path does not exist.")

    images = eng.find_images(input_path, recursive=request.recursive)
    if not images:
        report = eng.diagnose_image_discovery(input_path, recursive=request.recursive)
        if logfn:
            logfn(f"ERR: No images found. Total scanned={report.found_total} images={report.found_images}")
            for key, value in sorted(report.skipped_reason_counts.items()):
                logfn(f"  skipped[{key}]={value}")
            for path, reason in report.sample_skipped:
                logfn(f"  sample-skip: {path} ({reason})")
        return ConversionResult(False, 0, 0, 0, "ERR: No images found.")

    converted = 0
    skipped = 0
    failed_paths: list[Path] = []
    first_failure = ""

    def result_for(message: str, *, stopped: bool = False) -> ConversionResult:
        return ConversionResult(
            ok=not failed_paths and not stopped,
            converted=converted,
            skipped=skipped,
            failed=len(failed_paths),
            message=message,
            failed_paths=tuple(failed_paths),
            cancelled=stopped,
        )

    def process_batch(batch: List[Path], *, source_root: Path | None, overwrite_first: bool,
                      progress_start: int, progress_span: int) -> bool:
        nonlocal converted, skipped, first_failure
        total = len(batch)
        progress_total = total * 2 if request.mirror else total

        def progress(done: int, status: str) -> None:
            value = progress_start + int(progress_span * done / max(1, progress_total))
            _safe_progress(progress_cb, value, 100, status)

        conversion_jobs: List[tuple[int, Path]] = []
        if request.mirror:
            for idx, image in enumerate(batch, start=1):
                if cancelled():
                    return True
                source_image = Path(image)
                progress(idx - 1, f"Importing {idx}/{total}: {source_image.name}")
                try:
                    mirrored = eng.mirror_copy_to_archive_sources(
                        source_image,
                        paths=request.paths,
                        source_root=source_root,
                        logfn=logfn,
                        unique_on_collision=True,
                    )
                except Exception as exc:
                    failed_paths.append(source_image)
                    if not first_failure:
                        first_failure = f"{source_image.name}: {type(exc).__name__}: {exc}"
                    _ops_log(
                        f"Import failed: {source_image}: {type(exc).__name__}: {exc}",
                        level="error",
                    )
                    if logfn:
                        logfn(f"ERR: Import failed: {source_image}: {type(exc).__name__}: {exc}")
                    continue
                if not mirrored:
                    failed_paths.append(source_image)
                    if not first_failure:
                        first_failure = f"{source_image.name}: Could not import image into archive storage."
                    if logfn:
                        logfn(f"ERR: Import failed: {source_image}")
                    continue
                conversion_jobs.append((idx, Path(mirrored)))
                if cancelled():
                    return True
        else:
            conversion_jobs = [(idx, Path(image)) for idx, image in enumerate(batch, start=1)]

        for idx, source_image in conversion_jobs:
            if cancelled():
                return True
            current_status = f"Converting {idx}/{total}: {source_image.name}"
            progress_done = total + idx - 1 if request.mirror else idx - 1
            progress(progress_done, current_status)
            try:
                output_target = (
                    eng.archive_icon_path_for_source_image(source_image, paths=request.paths)
                    if request.mirror else request.paths.icons_dir
                )
                ok, message = eng.make_ico(
                    source_image,
                    output_target,
                    sizes=request.sizes,
                    overwrite=overwrite_first and idx == 1,
                    keep_alpha=request.keep_alpha,
                    autocrop=request.autocrop,
                    padding_mode=request.padding_mode,
                    logfn=logfn,
                )
            except Exception as exc:
                ok = False
                message = f"ERR: make_ico crashed for {source_image}: {type(exc).__name__}: {exc}"
                if logfn:
                    logfn(message)

            if ok and str(message).startswith("SKIP:"):
                skipped += 1
            elif ok:
                converted += 1
            else:
                failed_paths.append(batch[idx - 1])
                if not first_failure:
                    first_failure = f"{source_image.name}: {message.removeprefix('ERR: ')}"
                _ops_log(f"Conversion failed: {source_image}: {message}", level="error")
            progress(progress_done + 1, current_status)
            if cancelled():
                return True
        return cancelled()

    is_file = input_path.is_file()
    if process_batch(
        images,
        source_root=input_path if not is_file else None,
        overwrite_first=request.overwrite and is_file,
        progress_start=0,
        progress_span=40 if is_file else 100,
    ):
        return result_for("Stopped by cancel.", stopped=True)
    if is_file:
        if cancelled():
            return result_for("Stopped by cancel.", stopped=True)
        _safe_progress(progress_cb, 40, 100, f"Scanning folder: {input_path.parent}")
        # This scan follows the selected image's conversion and does not use
        # the background watcher or its configured state.
        siblings = [
            image for image in eng.find_images(input_path.parent, recursive=False)
            if image != input_path
        ]
        if logfn:
            logfn(f"Folder scan: {len(siblings)} other image(s) found in {input_path.parent}")
        if process_batch(
            siblings, source_root=None, overwrite_first=False,
            progress_start=40, progress_span=60,
        ):
            return result_for("Stopped by cancel.", stopped=True)
        _safe_progress(progress_cb, 100, 100, "Folder scan complete.")

    details = []
    if converted:
        details.append(f"{converted} icon{'s' if converted != 1 else ''} created.")
    if skipped:
        details.append(f"{skipped} file{'s' if skipped != 1 else ''} skipped.")
    if failed_paths:
        failed = len(failed_paths)
        details.append(f"{failed} conversion{'s' if failed != 1 else ''} failed.")
        details.append(f"First error: {first_failure}")
    message = " ".join(details) or "No icons created."
    if logfn:
        logfn(message)
    _ops_log(f"conversion finished: {message}")
    publish_app_event("conversion-finished", message)
    return result_for(message)
