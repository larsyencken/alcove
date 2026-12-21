from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

import jsonschema

from alcove.partitions import discover_partitions
from alcove.schemas import ALCOVE_SCHEMA, check_step_uri
from alcove.storage import StorageConfig
from alcove.tracked import FILE_SCHEME, tracked_files, tracked_path
from alcove.types import Dag, StepURI
from alcove.utils import load_yaml, save_yaml

DEFAULT_ALCOVE_PATH = Path("alcove.yaml")


def is_file(dependency: str) -> bool:
    return dependency.startswith(FILE_SCHEME)


@dataclass
class Alcove:
    config_file: Path
    steps: Dag = field(default_factory=dict)
    version: int = 1
    # partitions of wildcard snapshot datasets, found on disk rather than
    # declared in alcove.yaml; never written back to it
    discovered: set[StepURI] = field(default_factory=set)
    # the `file://` dependencies of each step that has any, kept apart from
    # `steps` because they are not steps
    files: dict[StepURI, list[str]] = field(default_factory=dict)
    storage: StorageConfig = field(default_factory=StorageConfig)
    # keys of alcove.yaml besides the steps, kept as they are when saving
    settings: dict = field(default_factory=dict)

    def __init__(self, config_file: Path = DEFAULT_ALCOVE_PATH):
        "Load an existing alcove.yaml file from disk."
        if not config_file.exists():
            raise FileNotFoundError("alcove.yaml not found")

        self.config_file = config_file
        self.refresh()

    def refresh(self) -> None:
        config = load_yaml(self.config_file)
        jsonschema.validate(config, ALCOVE_SCHEMA)

        self.version = config["version"]
        self.storage = StorageConfig.parse(config.get("storage"))
        self.settings = {k: v for k, v in config.items() if k != "steps"}
        self.steps = {
            StepURI.parse(s): [StepURI.parse(d) for d in deps if not is_file(d)]
            for s, deps in config["steps"].items()
        }
        self.files = {
            StepURI.parse(s): files
            for s, deps in config["steps"].items()
            if (files := [d for d in deps if is_file(d)])
        }
        for uris in self.files.values():
            for uri in uris:
                tracked_path(uri)

        # a snapshot declared as `snapshot://foo/*` is date-partitioned: its
        # partitions are discovered from their metadata files on disk
        self.discovered = set()
        for step in list(self.steps):
            if step.scheme == "snapshot" and step.is_wildcard:
                for version in discover_partitions(step.base_path):
                    partition = step.with_version(version)
                    if partition not in self.steps:
                        self.steps[partition] = []
                        self.discovered.add(partition)

    @staticmethod
    def init(
        alcove_file: Path = DEFAULT_ALCOVE_PATH,
        storage: StorageConfig | None = None,
    ) -> "Alcove":
        if not alcove_file.exists():
            config: dict = {"version": 1, "data_dir": "data"}
            if storage is not None:
                config["storage"] = storage.to_yaml()
            config["steps"] = {}
            save_yaml(config, alcove_file)
        else:
            print(f"{alcove_file} already exists")
            if storage is not None:
                existing = StorageConfig.load(alcove_file)
                if existing != storage:
                    raise ValueError(
                        f"{alcove_file} already keeps its data in {existing}, "
                        f"not {storage}; edit its `storage` key to change that"
                    )

        return Alcove()

    def save(self) -> None:
        config = {**self.settings, "version": self.version}
        if "storage" in self.settings or self.storage != StorageConfig():
            config["storage"] = self.storage.to_yaml()
        config["steps"] = {
            str(k): [*map(str, vs), *self.files.get(k, [])]
            for k, vs in sorted(self.steps.items())
            if k not in self.discovered
        }
        jsonschema.validate(config, ALCOVE_SCHEMA)
        save_yaml(config, self.config_file)

    def new_step(
        self, scheme: Literal["table", "artifact"], path: str, dependencies: list[str]
    ) -> None:
        "Register a derived step and its dependencies in alcove.yaml."
        uri = StepURI(scheme, path)
        if uri in self.steps:
            raise ValueError(f"{scheme.capitalize()} already exists in alcove: {uri}")

        step_deps = [d for d in dependencies if not is_file(d)]
        file_deps = [d for d in dependencies if is_file(d)]
        for name in [str(uri), *step_deps]:
            check_step_uri(name)
        for name in file_deps:
            tracked_files(name)

        self.steps[uri] = [StepURI.parse(dep) for dep in step_deps]
        if file_deps:
            self.files[uri] = file_deps
        self.save()

    def new_table(self, table_path: str, dependencies: list[str]) -> None:
        self.new_step("table", table_path, dependencies)

    def new_artifact(self, artifact_path: str, dependencies: list[str]) -> None:
        self.new_step("artifact", artifact_path, dependencies)

    def files_of(self, step: StepURI) -> list[str]:
        "The `file://` dependencies of a step, or of the wildcard it came from."
        return [
            *self.files.get(step, []),
            *(
                self.files.get(step.with_version("*"), [])
                if not step.is_wildcard
                else []
            ),
        ]

    def is_partitioned(self, step: StepURI) -> bool:
        "Is this a version of a dataset declared as partitioned (`foo/*`)?"
        return step.scheme == "snapshot" and step.with_version("*") in self.steps

    def versions(self, step: StepURI) -> list[str]:
        """The concrete versions of the dataset `step` belongs to, oldest first.

        `step` can be any version of the dataset, e.g. `snapshot://foo/*`;
        only exact siblings count, not `foo_v2/...` or `foo/bar/...`. Covers
        steps listed in alcove.yaml and discovered snapshot partitions; the
        per-partition versions of a wildcard table only exist once `alcove
        run` expands it, so they are not included.
        """
        return sorted(
            s.version
            for s in self.steps
            if s.scheme == step.scheme
            and s.base_path == step.base_path
            and not s.is_wildcard
        )

    def get_latest_version(self, step: StepURI) -> StepURI:
        assert step.path.endswith("/latest")
        versions = self.versions(step)
        if not versions:
            raise ValueError(
                f"Cannot resolve {step}: no versions of {step.base_path} found"
            )

        return step.with_version(versions[-1])
