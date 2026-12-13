"""Notebook files on the notebooks volume: ``<root>/<project dir>/<name>.py`` (ADR-0019).

Only this module touches the files on behalf of the API. Kernel code running in the same container can
write to the volume too (it is the same trust domain), so every operation refuses symlinks and anything
that is not a plain file in a plain directory directly below the root.
"""

from __future__ import annotations

import os
import re
import stat
import tempfile
from dataclasses import dataclass
from pathlib import Path

NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
SUFFIX = ".py"
MAX_BYTES = 1024 * 1024
TEMPLATE_DIR = Path(__file__).parent / "templates"
TEMPLATES = {
    "gold-features": {
        "file": "gold_features.py",
        "title": "Gold features (SQL + table + chart)",
        "description": "Connects with the SDK as you, queries gld_markets.fct_daily_features and charts close "
        "prices by symbol.",
    },
    "train-and-compare": {
        "file": "train_and_compare.py",
        "title": "Train and compare models (MLflow)",
        "description": "Lists registered models and compares their runs with the SDK as you; optionally trains new "
        "versions with the train_tabular pipeline (engineers).",
    },
    "blank": {"file": "blank.py", "title": "Blank", "description": "Imports marimo and connects with the SDK."},
}


class StoreError(Exception):
    status = 400


class NotFound(StoreError):
    status = 404


class Conflict(StoreError):
    status = 409


class Invalid(StoreError):
    status = 422


@dataclass(frozen=True)
class NotebookFile:
    project_dir: str
    name: str
    size: int
    modified: float

    def as_dict(self) -> dict[str, object]:
        return {
            "project_dir": self.project_dir,
            "name": self.name,
            "file": f"{self.project_dir}/{self.name}{SUFFIX}",
            "size": self.size,
            "modified": self.modified,
        }


def check_name(value: str, what: str = "name") -> str:
    if not isinstance(value, str) or not NAME_RE.fullmatch(value):
        raise Invalid(
            f"Invalid notebook {what} {value!r}: use 1-64 of A-Z a-z 0-9 _ - (starting with a letter or digit)"
        )
    return value


def template_source(name: str) -> str:
    t = TEMPLATES.get(name)
    if t is None:
        raise Invalid(f"Unknown template {name!r}; available: {', '.join(sorted(TEMPLATES))}")
    return (TEMPLATE_DIR / t["file"]).read_text(encoding="utf-8")


def templates() -> list[dict[str, str]]:
    return [{"name": k, "title": v["title"], "description": v["description"]} for k, v in TEMPLATES.items()]


class NotebookStore:
    def __init__(self, root: Path | str) -> None:
        self.root = Path(root)

    # --- path handling -------------------------------------------------------------------------------
    def _dir(self, project_dir: str, create: bool = False) -> Path:
        check_name(project_dir, "project directory")
        d = self.root / project_dir
        try:
            st = os.lstat(d)
        except FileNotFoundError:
            if not create:
                raise NotFound(f"No notebooks in {project_dir}") from None
            os.mkdir(d, 0o770)
            st = os.lstat(d)
        if not stat.S_ISDIR(st.st_mode):  # a symlink (or file) planted on the volume
            raise Invalid(f"{project_dir} is not a plain directory")
        return d

    def _file(self, project_dir: str, name: str, create_dir: bool = False) -> Path:
        check_name(name)
        return self._dir(project_dir, create=create_dir) / f"{name}{SUFFIX}"

    @staticmethod
    def _regular(path: Path) -> os.stat_result | None:
        try:
            st = os.lstat(path)
        except FileNotFoundError:
            return None
        if not stat.S_ISREG(st.st_mode):
            raise Invalid(f"{path.name} is not a regular file")
        return st

    # --- operations ---------------------------------------------------------------------------------
    def archive(self) -> bytes:
        """Tar archive (gzip) of every notebook file under the root, for platform backups (ADR-0024).

        Only regular files in plain project directories are included, the same rules as the other operations.
        Layout: ``<project dir>/<name>.py`` relative to the root, so ``tar -C /notebooks -xf`` restores it.
        """
        import io
        import tarfile

        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tar:
            if self.root.is_dir():
                for proj in sorted(os.scandir(self.root), key=lambda e: e.name):
                    if not proj.is_dir(follow_symlinks=False):
                        continue
                    for f in self.list(proj.name):
                        path = self._file(proj.name, f.name)
                        tar.add(path, arcname=f"{proj.name}/{path.name}", recursive=False)
        return buf.getvalue()

    def list(self, project_dir: str) -> list[NotebookFile]:
        try:
            d = self._dir(project_dir)
        except NotFound:
            return []
        out = []
        with os.scandir(d) as it:
            for e in it:
                if not e.name.endswith(SUFFIX) or not e.is_file(follow_symlinks=False):
                    continue
                name = e.name[: -len(SUFFIX)]
                if not NAME_RE.fullmatch(name):
                    continue
                st = e.stat(follow_symlinks=False)
                out.append(NotebookFile(project_dir, name, st.st_size, st.st_mtime))
        return sorted(out, key=lambda f: f.name)

    def info(self, project_dir: str, name: str) -> NotebookFile:
        st = self._regular(self._file(project_dir, name))
        if st is None:
            raise NotFound(f"Notebook {project_dir}/{name} not found")
        return NotebookFile(project_dir, name, st.st_size, st.st_mtime)

    def read(self, project_dir: str, name: str) -> str:
        path = self._file(project_dir, name)
        if self._regular(path) is None:
            raise NotFound(f"Notebook {project_dir}/{name} not found")
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(fd, "rb") as f:
            data = f.read(MAX_BYTES + 1)
        if len(data) > MAX_BYTES:
            raise Invalid("Notebook is larger than 1 MiB")
        return data.decode("utf-8", errors="replace")

    def write(self, project_dir: str, name: str, source: str, *, create: bool) -> NotebookFile:
        data = source.encode("utf-8")
        if len(data) > MAX_BYTES:
            raise Invalid("Notebook is larger than 1 MiB")
        path = self._file(project_dir, name, create_dir=create)
        exists = self._regular(path) is not None
        if create and exists:
            raise Conflict(f"Notebook {project_dir}/{name} already exists")
        if not create and not exists:
            raise NotFound(f"Notebook {project_dir}/{name} not found")
        # Atomic replace via a temp file in the same directory (never follows a planted link).
        fd, tmp = tempfile.mkstemp(prefix=".olh-", suffix=".tmp", dir=path.parent)
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(data)
            os.chmod(tmp, 0o660)
            if create:
                # link() fails if the name appeared meanwhile, so a concurrent create cannot be overwritten.
                try:
                    os.link(tmp, path, follow_symlinks=False)
                except FileExistsError:
                    raise Conflict(f"Notebook {project_dir}/{name} already exists") from None
                os.unlink(tmp)
            else:
                os.replace(tmp, path)
        except BaseException:
            if os.path.lexists(tmp):
                os.unlink(tmp)
            raise
        return self.info(project_dir, name)

    def rename(self, project_dir: str, name: str, new_name: str) -> NotebookFile:
        src = self._file(project_dir, name)
        dst = self._file(project_dir, new_name)
        if self._regular(src) is None:
            raise NotFound(f"Notebook {project_dir}/{name} not found")
        if os.path.lexists(dst):
            raise Conflict(f"Notebook {project_dir}/{new_name} already exists")
        os.link(src, dst, follow_symlinks=False)
        os.unlink(src)
        return self.info(project_dir, new_name)

    def delete(self, project_dir: str, name: str) -> None:
        path = self._file(project_dir, name)
        if self._regular(path) is None:
            raise NotFound(f"Notebook {project_dir}/{name} not found")
        os.unlink(path)
