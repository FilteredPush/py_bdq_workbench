"""Where the files of an archive or package are: a zip file or a directory.

Members are named with ``/`` and are never extracted, so a name that climbs out
of the archive (``..``), an absolute path or a URL is refused instead of resolved.
"""

import hashlib
import zipfile
from pathlib import Path, PurePosixPath
from typing import IO

MAX_DESCRIPTOR_BYTES = 16 * 1024 * 1024


def _clean(name: str) -> str:
    return str(PurePosixPath(name.replace("\\", "/")))


class Container:
    """A zip file or directory holding the files of one dataset."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.is_zip = path.is_file()
        if self.is_zip and not zipfile.is_zipfile(path):
            raise ValueError(f"{path} is not a zip file")
        self._names: list[str] | None = None

    def names(self) -> list[str]:
        """Every file in the container, as ``/``-separated names relative to its root."""
        if self._names is None:
            if self.is_zip:
                with zipfile.ZipFile(self.path) as archive:
                    found = [_clean(i.filename) for i in archive.infolist() if not i.is_dir()]
            else:
                found = [
                    p.relative_to(self.path).as_posix()
                    for p in self.path.rglob("*")
                    if p.is_file() and not p.is_symlink()
                ]
            self._names = sorted(n for n in found if not n.startswith("__MACOSX/"))
        return self._names

    def find(self, filename: str) -> str | None:
        """The shallowest member called ``filename`` (any case), shorter names first."""
        wanted = filename.lower()
        matches = [n for n in self.names() if PurePosixPath(n).name.lower() == wanted]
        return min(matches, key=lambda n: (n.count("/"), len(n), n)) if matches else None

    def resolve(self, base: str, relative: str) -> str:
        """The member named by ``relative`` from the directory ``base`` (``""`` for the root).

        Raises ``ValueError`` for URLs, absolute paths and paths that leave the container,
        and ``FileNotFoundError`` for a name that is not there.
        """
        text = relative.strip()
        if "://" in text or text.startswith(("/", "\\")) or PurePosixPath(text).drive:
            raise ValueError(
                f"{text!r} is not a path inside the dataset (only relative paths are read)"
            )
        parts: list[str] = [p for p in base.split("/") if p]
        for part in text.replace("\\", "/").split("/"):
            if part in ("", "."):
                continue
            if part == "..":
                if not parts:
                    raise ValueError(f"{text!r} leaves the dataset")
                parts.pop()
            else:
                parts.append(part)
        name = "/".join(parts)
        if not self.is_zip and name and (self.path / name).is_file():
            return name
        if name in self.names():
            return name
        lowered = {n.lower(): n for n in self.names()}
        if name.lower() in lowered:
            return lowered[name.lower()]
        raise FileNotFoundError(f"{text} is not in {self.path.name}")

    def open(self, member: str) -> IO[bytes]:
        """A new binary stream over a member; the caller closes it."""
        if not self.is_zip:
            return open(self.path / member, "rb")  # noqa: SIM115
        archive = zipfile.ZipFile(self.path)
        try:
            stream = archive.open(member)
        finally:
            archive.close()  # the stream keeps the file open until it is closed
        return stream

    def read(self, member: str, limit: int = MAX_DESCRIPTOR_BYTES) -> bytes:
        with self.open(member) as stream:
            data = stream.read(limit + 1)
        if len(data) > limit:
            raise ValueError(f"{member} is larger than {limit} bytes")
        return data


def path_sha256(path: Path) -> str:
    """SHA-256 of a file, or of a directory's file names and contents in name order."""
    digest = hashlib.sha256()

    def feed(file: Path) -> None:
        with open(file, "rb") as handle:
            for chunk in iter(lambda: handle.read(1 << 20), b""):
                digest.update(chunk)

    if path.is_dir():
        for file in sorted(p for p in path.rglob("*") if p.is_file()):
            digest.update(file.relative_to(path).as_posix().encode() + b"\0")
            feed(file)
    else:
        feed(path)
    return digest.hexdigest()
