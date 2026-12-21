"""Files a step declares as `file://<path>` in alcove.yaml.

A step rebuilds when a file it declares changes, and that is all: the file is
not passed to the step's script, nor made importable. It is for code and data
in the project that the step reads itself, such as a Python package shared by
several steps.

The path is relative to alcove.yaml, and must stay inside the folder that holds
it, even through symlinks. A folder stands for every file in it that git doesn't
ignore, whether or not it has been committed yet.
"""

import os
import subprocess
from pathlib import Path
from typing import Iterable, Iterator, Mapping

from alcove.exceptions import StepDefinitionError
from alcove.paths import BASE_DIR, DATA_DIR
from alcove.table_metadata import step_folder_files
from alcove.types import Manifest, StepURI
from alcove.utils import IGNORE_FILES, checksum_file

FILE_SCHEME = "file://"


def tracked_path(uri: str) -> Path:
    "The path in a `file://` dependency, refusing any outside the project."
    path = Path(uri.removeprefix(FILE_SCHEME))
    if path.is_absolute() or ".." in path.parts or path == Path("."):
        raise StepDefinitionError(
            f"{uri} must be a path inside the project, relative to alcove.yaml, "
            f"such as {FILE_SCHEME}src/shared"
        )
    _check_inside_project(path, uri)
    return path


def _check_inside_project(path: Path, uri: str) -> None:
    "Refuse a path that is, or that a symlink leads, somewhere alcove can't track."
    root = BASE_DIR.resolve()
    try:
        real = path.resolve()
    except (OSError, RuntimeError) as e:
        raise StepDefinitionError(f"{uri}: cannot follow {path}: {e}") from e

    via = "" if path == Path(uri.removeprefix(FILE_SCHEME)) else f": {path}"
    if real == root or not real.is_relative_to(root):
        raise StepDefinitionError(f"{uri} leads outside the project{via} -> {real}")
    if real.is_relative_to(DATA_DIR.resolve()) or path.is_relative_to(DATA_DIR):
        raise StepDefinitionError(
            f"{uri} is in {DATA_DIR}/, which alcove manages{via}; depend on the "
            "snapshot, table or artifact instead"
        )
    if ".git" in real.relative_to(root).parts:
        raise StepDefinitionError(f"{uri} is inside git's own folder{via}")


def checksum_tracked(
    files: Mapping[StepURI, Iterable[str]],
) -> dict[StepURI, Manifest]:
    "Checksum the files each step declares, reading each `file://` once."
    manifests: dict[str, Manifest] = {}
    for uris in files.values():
        for uri in uris:
            if uri not in manifests:
                manifests[uri] = {
                    str(path): checksum_file(path) for path in tracked_files(uri)
                }

    return {
        step: {path: c for uri in uris for path, c in manifests[uri].items()}
        for step, uris in files.items()
    }


def tracked_files(uri: str) -> list[Path]:
    "Every file a `file://` dependency stands for."
    path = tracked_path(uri)
    if path.is_dir():
        found = list(_folder_files(path, uri))
        if not found:
            raise StepDefinitionError(f"{uri} has no files that git doesn't ignore")
        return found

    if not path.is_file():
        raise StepDefinitionError(f"{uri} does not exist")
    if _git(path.parent, "check-ignore", "-q", "--", path.name) is not None:
        raise StepDefinitionError(
            f"{uri} is ignored by git, so other clones won't have it"
        )
    return [path]


def _folder_files(
    folder: Path, uri: str, inside: tuple[Path, ...] = ()
) -> Iterator[Path]:
    "The files in a folder that git doesn't ignore, following symlinked folders."
    _check_inside_project(folder, uri)
    real = folder.resolve()
    if real in inside:
        raise StepDefinitionError(f"Symlink cycle at {folder}")

    listing = _git(
        folder, "ls-files", "-z", "--cached", "--others", "--exclude-standard"
    )
    if listing is None:
        # not in a git repo, so go by the rules for a step folder
        for path in step_folder_files(folder):
            _check_inside_project(path, uri)
            yield path
        return

    for name in sorted({name for name in listing.split("\0") if name}):
        path = folder / name
        if "__pycache__" in path.parts or path.name in IGNORE_FILES:
            continue
        if path.is_dir():
            # git lists a symlinked folder, submodule or nested repo as one entry
            yield from _folder_files(path, uri, (*inside, real))
        elif path.exists():
            _check_inside_project(path, uri)
            yield path
        elif path.is_symlink():
            raise StepDefinitionError(f"Dangling symlink: {path}")
        # otherwise it was deleted, but the deletion isn't committed yet


def _git(cwd: Path, *args: str) -> str | None:
    "What git prints when run in a folder, or None if it fails or isn't there."
    # set when alcove runs from a git hook, and would point git at the wrong place
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_PREFIX")
    }
    try:
        result = subprocess.run(
            ["git", *args], cwd=cwd, env=env, capture_output=True, text=True
        )
    except FileNotFoundError:
        return None
    return result.stdout if result.returncode == 0 else None
