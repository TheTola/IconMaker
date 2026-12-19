"""Archive image metadata and descriptive names for generator saves."""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import time
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import GenLog
from GenName import MAX_NAME_LEN


_GENERIC_TITLES = {
    "image", "img", "photo", "generatedimage", "generatedoriginal", "untitled", "unnamed", "download",
    "imagegeneration", "generatedart", "original", "output", "result", "imagecreated",
    "aigeneratedimage", "createdimage", "imagegenerated",
}
_LEADING_WORDS = {
    "a", "an", "the", "please", "create", "generate", "make", "draw", "design",
    "render", "produce", "show", "me", "of", "for", "image", "icon", "picture",
    "illustration", "highly", "detailed", "photo", "photograph", "photorealistic",
    "realistic", "hyperrealistic", "stylized", "3d", "digital", "ultra", "artwork",
    "portrait", "painting", "drawing", "logo", "can", "could", "you", "depicting", "another",
}
_SKIP_WORDS = {
    "a", "an", "the", "of", "to", "about", "for", "in", "on", "at", "and",
    "is", "are", "be", "with", "its", "their", "highly", "detailed",
    "transparent", "background", "image", "icon", "picture", "illustration",
    "resolution", "style", "please",
}
_CLAUSE_BREAKS = {"with", "against", "featuring", "showing", "using", "including"}
_SUBJECT_INTRO = re.compile(
    r"\b(?:image|icon|picture|photo(?:graph)?|illustration|render(?:ing)?|portrait|painting|"
    r"drawing|artwork|logo|design)\s+(?:of|depicting|showing|featuring)\s+", re.IGNORECASE
)
_SUBJECT_END = re.compile(
    r"[,;.!?\n]|\s+(?:on|against|in)\s+(?:(?:a|the)\s+)?"
    r"(?:\w+[\s-]+){0,4}(?:background|canvas|style)\b", re.IGNORECASE
)
_MATERIAL = re.compile(
    r"\s+(?:made|carved|crafted|sculpted)\s+(?:entirely\s+)?(?:of|from|out of)\s+"
    r"([\w -]+?)(?=\s+(?:with|on|in|against|featuring|showing|using|including)\b|$)",
    re.IGNORECASE,
)
_REVISION = re.compile(
    r"^(?:(?:please|can you|could you)\s+)?(?:(?:make|change|render|draw|try|edit)\s+)?"
    r"(?:it|this|that|again|the same|one more|another(?: one)?$)\b", re.IGNORECASE
)
_STORE_NAME = "Generated Image Metadata"


@dataclass(frozen=True)
class ImageOrigin:
    provider: str
    prompt: str = ""
    title: str = ""
    observed_at_utc: str = ""


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _words(value: str) -> list[str]:
    normalized = unicodedata.normalize("NFKC", value)
    return re.findall(r"[^\W_]+", normalized, flags=re.UNICODE)


def _stem(words: list[str]) -> str:
    return "_".join(word.capitalize() for word in words[:6])[:100].rstrip("_")


def descriptive_title(title: str, provider: str = "") -> str:
    """Return a safe title, or nothing for provider boilerplate and opaque IDs."""
    raw = str(title or "").strip()
    raw = re.sub(r"\.(?:png|jpe?g|webp|bmp|tiff?)$", "", raw, flags=re.IGNORECASE)
    raw = re.sub(r"\s*\(\d+\)$", "", raw)
    raw = re.sub(r"[-_ ]*[0-9a-f]{8}-[0-9a-f-]{20,}$", "", raw, flags=re.IGNORECASE)
    raw = re.sub(r"[-_ ]+[0-9a-f]{12,}$", "", raw, flags=re.IGNORECASE)
    words = _words(raw)
    if not words:
        return ""
    compact = "".join(words).casefold()
    provider_key = "".join(_words(provider)).casefold()
    provider_words = {word.casefold() for word in _words(provider)}
    if (compact.rstrip("0123456789") in _GENERIC_TITLES or compact in {provider_key, f"{provider_key}image"} or
            compact.startswith("chatgptimage") or
            (len(words) == 1 and words[0].casefold() in provider_words) or
            (provider_words and all(word.casefold() in provider_words | {
                "generated", "image", "img", "photo", "output", "result", "original", "download"
            } or word.isdigit() for word in words)) or
            re.fullmatch(r"(?:generated|image|img|photo|output|result|download|untitled|unnamed|file)\d*", compact) or
            re.fullmatch(r"screenshot\d{4,}", compact) or
            re.fullmatch(r"(?:[0-9a-f]{8,}|[0-9a-f]{8}-[0-9a-f-]{20,})", raw, re.IGNORECASE) or
            (len(words) == 1 and len(words[0]) >= 20 and any(ch.isdigit() for ch in words[0])) or
            all(word.isdigit() for word in words)):
        return ""
    if len(words) >= 2 and words[0].casefold() in {"generated", "image"} and all(
            word.isdigit() or word.casefold() in {"image", "original", "output"} for word in words[1:]):
        return ""
    if (provider_key and compact.startswith(f"{provider_key}image") and
            all(word.isdigit() for word in words[len(_words(provider)) + 1:])):
        return ""
    while words and words[0].casefold() in {"a", "an", "the", "image", "picture", "illustration", "of"}:
        words.pop(0)
    return _stem(words)


def prompt_stem(prompt: str) -> str:
    text = re.sub(r"^\s*@?Sage of Iconer\s*", "", str(prompt or ""), flags=re.IGNORECASE)
    # Separate the subject from the requested medium and rendering instructions.
    subject = _SUBJECT_INTRO.split(text, maxsplit=1)[-1]
    subject = _SUBJECT_END.split(subject, maxsplit=1)[0]
    material = _MATERIAL.search(subject)
    words = _words(subject[:material.start()] if material else subject)
    while words and words[0].casefold() in _LEADING_WORDS:
        words.pop(0)
    chosen: list[str] = []
    for word in words:
        lower = word.casefold()
        if lower in _CLAUSE_BREAKS and chosen:
            break
        if lower in _SKIP_WORDS:
            continue
        chosen.append(word)
        if len(chosen) == 6:
            break
    if material and chosen:
        existing = {part.casefold() for part in chosen}
        modifiers = [word for word in _words(material.group(1)) if word.casefold() not in _SKIP_WORDS]
        if len(modifiers) <= 3:
            chosen[:0] = [word for word in modifiers
                          if word.casefold() not in existing and word.casefold() + "en" not in existing]
    return _stem(chosen)


def image_stem(provider: str, title: str = "", prompt: str = "") -> tuple[str, bool]:
    titled = descriptive_title(title, provider)
    prompted = prompt_stem(prompt)
    if provider.casefold() == "chatgpt":
        # ChatGPT often supplies an opaque filename or repeats the request as alt text.
        if prompted and not _REVISION.match(prompt.strip()):
            return prompted.replace("_", " "), False
        if titled:
            return (prompt_stem(title) or titled).replace("_", " "), False
    elif titled or prompted:
        return titled or prompted, False
    source = "_".join(_words(provider)) or "Provider"
    return f"{source}_Image_001", True


def numbered_stem(base: str, number: int, suffix: str, fallback: bool = False) -> str:
    if fallback:
        prefix = re.sub(r"_\d{3}$", "", base)
        addition = f"_{number:03d}"
    else:
        prefix = base
        addition = "" if number == 1 else f"_{number}"
    return prefix[:MAX_NAME_LEN - len(suffix) - len(addition)].rstrip("_") + addition


def _store_dir() -> Path:
    return GenLog.app_data_dir() / _STORE_NAME


def _record_path(image_path: Path) -> Path:
    canonical = os.path.normcase(str(Path(image_path).resolve()))
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return _store_dir() / f"{digest}.json"


def _write_record(image_path: Path, record: dict[str, object]) -> None:
    path = Path(image_path).resolve()
    target = _record_path(path)
    record = {"version": 1, **record, "image_path": str(path), "filename": path.name}
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=".image-", suffix=".tmp", dir=target.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(record, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_name, target)
    finally:
        Path(temp_name).unlink(missing_ok=True)


def save_record(image_path: Path, origin: ImageOrigin) -> None:
    path = Path(image_path).resolve()
    _write_record(path, {
        "archive_added_ns": archive_added_ns(path),
        "provider": origin.provider,
        "prompt": origin.prompt,
        "title": origin.title,
        "observed_at_utc": origin.observed_at_utc or utc_now(),
    })


def load_record(image_path: Path) -> dict[str, object] | None:
    try:
        with _record_path(image_path).open("r", encoding="utf-8") as stream:
            record = json.load(stream)
    except FileNotFoundError:
        return None
    return record if isinstance(record, dict) else None


def _added_ns(record: dict[str, object], file_stat: os.stat_result) -> int:
    saved = record.get("archive_added_ns")
    if isinstance(saved, int) and saved > 0:
        return saved
    birth_ns = getattr(file_stat, "st_birthtime_ns", None)
    if birth_ns is not None and birth_ns > 0:
        return birth_ns
    birth = getattr(file_stat, "st_birthtime", None)
    return int(birth * 1_000_000_000) if birth and birth > 0 else file_stat.st_ctime_ns


def archive_added_ns(image_path: Path, file_stat: os.stat_result | None = None) -> int:
    """Read the import time, using the archived file's creation time for older entries."""
    try:
        record = load_record(image_path) or {}
    except (OSError, ValueError):
        record = {}
    return _added_ns(record, file_stat if file_stat is not None else Path(image_path).stat())


def record_archive_addition(image_path: Path) -> None:
    """Record a new entry after its image file is published in the Archive."""
    try:
        _write_record(image_path, {"archive_added_ns": time.time_ns()})
    except OSError as exc:
        GenLog.write_line("archive", f"Could not record import time for {image_path}: {exc}", level="warning")


def copy_record(source: Path, destination: Path) -> bool:
    record = load_record(source)
    if record is None:
        return False
    record["archive_added_ns"] = archive_added_ns(destination)
    _write_record(destination, record)
    return True


def move_record(source: Path, destination: Path) -> None:
    record = load_record(source) or {}
    record["archive_added_ns"] = _added_ns(record, Path(destination).stat())
    _write_record(destination, record)
    if _record_path(source) != _record_path(destination):
        delete_record(source)


def delete_record(image_path: Path) -> None:
    _record_path(image_path).unlink(missing_ok=True)


def copy_archive_records(
    source_images_dir: Path,
    target_images_dir: Path,
    *,
    archive_images: Iterable[Path] = (),
) -> int:
    source_root = Path(source_images_dir).resolve()
    target_root = Path(target_images_dir).resolve()
    records: dict[Path, dict[str, object]] = {}
    for record_path in _store_dir().glob("*.json"):
        try:
            with record_path.open("r", encoding="utf-8") as stream:
                record = json.load(stream)
        except (OSError, ValueError) as exc:
            GenLog.write_line("archive", f"Could not read image metadata {record_path.name}: {exc}", level="warning")
            continue
        if isinstance(record, dict) and isinstance(record.get("image_path"), str):
            source = Path(record["image_path"]).resolve()
            if source.is_relative_to(source_root):
                records[source] = record

    # Seed legacy images from their original Archive copy before a relocation changes its creation time.
    for source in archive_images:
        records.setdefault(source.resolve(), {})

    copied = 0
    for source, record in records.items():
        try:
            relative = source.relative_to(source_root)
        except ValueError:
            continue
        destination = target_root / relative
        if destination.is_file():
            if source.is_file():
                record["archive_added_ns"] = _added_ns(record, source.stat())
            _write_record(destination, record)
            copied += 1
    return copied
