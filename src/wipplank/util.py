"""Small shared helpers."""
import os
import re
from pathlib import Path

# C0 controls (except tab/newline), DEL, C1 controls (ESC-free CSI etc.)
_CTRL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f\x80-\x9f]")
# bidi overrides/isolates + marks: make "invoice‮fdp.exe" look like a pdf
_BIDI = re.compile(r"[‎‏‪-‮⁦-⁩؜]")
_BAD_NAME = re.compile(r"[/\\:]")

DEFAULT_FILES_DIR = Path.home() / "Downloads" / "wipplank"


def clean_text(value, keep_newlines: bool = True) -> str:
    """Mail text is written by strangers. Before it reaches a terminal, drop
    escape sequences (hidden links, clipboard writes, cursor tricks), other
    control characters and bidi overrides."""
    s = str(value or "")
    s = s.replace("\r\n", "\n").replace("\r", "\n")
    if not keep_newlines:
        s = s.replace("\n", " ").replace("\t", " ")
    s = _CTRL.sub("", s)
    return _BIDI.sub("", s)


def safe_filename(name: str, fallback: str = "attachment", max_bytes: int = 200) -> str:
    """Attachment names come from strangers. Keep a plain basename only:
    no folders, no '..', no hidden files, no control or bidi characters,
    and short enough for the file system."""
    raw = str(name or "")
    raw = re.split(r"[/\\]", raw)[-1]  # last path piece for / and \
    clean = _BAD_NAME.sub("_", clean_text(raw, keep_newlines=False)).strip().strip(".")
    if not clean or clean in (".", ".."):
        clean = fallback
    if len(clean.encode("utf-8")) > max_bytes:
        stem, dot, ext = clean.rpartition(".")
        if not dot or len(ext.encode()) > 16:
            stem, ext = clean, ""
        room = max_bytes - (len(ext.encode()) + 1 if ext else 0)
        cut = stem.encode("utf-8")[:room].decode("utf-8", "ignore").rstrip() or fallback
        clean = f"{cut}.{ext}" if ext else cut
    return clean


def is_inside(path: Path, root: Path) -> bool:
    """True if path (after resolving links) is root or below it."""
    try:
        path.expanduser().resolve().relative_to(root.expanduser().resolve())
        return True
    except ValueError:
        return False


def files_dir() -> Path:
    """The one folder agents may save attachments into and attach files from."""
    from . import config as cfgmod

    custom = cfgmod.load_config().get("files_dir")
    return Path(custom).expanduser() if custom else DEFAULT_FILES_DIR


def private_dir(path: Path, tighten: bool = True) -> Path:
    """mkdir -p, owner-only (0700). tighten=False leaves an existing folder's
    mode alone (never chmod a folder we did not make for ourselves)."""
    existed = path.exists()
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    if tighten or not existed:
        try:
            os.chmod(path, 0o700)
        except OSError:
            pass
    return path


def private_file(path: Path) -> None:
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def write_private(path: Path, text: str, tighten_parent: bool = True) -> None:
    """Atomic write, owner-only (0600) from the first byte."""
    private_dir(path.parent, tighten=tighten_parent)
    tmp = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w") as f:
            f.write(text)
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()
    private_file(path)
