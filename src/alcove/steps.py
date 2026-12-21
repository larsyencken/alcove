import re
from typing import Collection, Iterable, List, Mapping

import graphlib

from alcove import artifacts, snapshots, tables
from alcove.types import Dag, Manifest, StepURI

# the checksums of the `file://` files that steps declare, for those with any
type Tracked = Mapping[StepURI, Manifest]


def matching_steps(dag: Dag, regex: str) -> set[StepURI]:
    "The steps whose URI matches the regex, and every step built from them."
    downstream: dict[StepURI, list[StepURI]] = {}
    for step, deps in dag.items():
        for dep in deps:
            downstream.setdefault(dep, []).append(step)

    matches = [step for step in dag if re.search(regex, str(step))]
    return _reachable(matches, downstream)


def with_inputs(dag: Dag, steps: set[StepURI]) -> Dag:
    """The part of the DAG needed to build these steps: them and everything
    they are built from, but not the other steps built from the same inputs."""
    return {step: dag[step] for step in _reachable(steps, dag)}


def _reachable(
    start: Iterable[StepURI], links: Mapping[StepURI, list[StepURI]]
) -> set[StepURI]:
    "The starting steps and every step reached by following links from them."
    seen: set[StepURI] = set()
    queue = list(start)
    while queue:
        step = queue.pop()
        if step not in seen:
            seen.add(step)
            queue.extend(links.get(step, []))
    return seen


def prune_completed(
    dag: Dag, force: Collection[StepURI] = (), tracked: Tracked = {}
) -> Dag:
    "Remove steps that do not need executing, other than those in `force`."
    is_dirty = {}

    # walk the graph in topological order
    for step in graphlib.TopologicalSorter(dag).static_order():
        # a step needs re-running if any of its deps are dirty
        deps = dag[step]
        is_dirty[step] = (
            step in force
            or any(is_dirty[dep] for dep in deps)
            or not is_completed(step, deps, tracked.get(step))
        )

    include = {step for step, dirty in is_dirty.items() if dirty}
    sub_dag = {step: dag[step] for step in include}
    return sub_dag


def is_completed(
    step: StepURI, deps: list[StepURI], tracked: Manifest | None = None
) -> bool:
    if step.scheme == "snapshot":
        return snapshots.is_completed(step)

    elif step.scheme == "table":
        return tables.is_completed(step, deps, tracked)

    elif step.scheme == "artifact":
        return artifacts.is_completed(step, deps, tracked)

    raise ValueError(f"Unknown scheme {step.scheme}")


def execute_dag(
    dag: Dag,
    dry_run: bool = False,
    jobs: int = snapshots.DEFAULT_FETCH_JOBS,
    tracked: Tracked = {},
) -> None:
    "Execute the DAG, downloading up to `jobs` snapshot files at once."
    to_execute = in_topological_order(dag)
    print(f"Executing {len(to_execute)} steps")
    if dry_run:
        for step in to_execute:
            print(step)
        return

    # snapshots depend on nothing, so every one can be fetched up front, many
    # files at a time, instead of one file at a time in step order
    to_fetch = [step for step in to_execute if step.scheme == "snapshot"]
    for step in to_fetch:
        print(step)
    if to_fetch:
        snapshots.fetch_snapshots(
            [snapshots.Snapshot.load(step.path) for step in to_fetch], jobs
        )

    for step in to_execute:
        if step.scheme != "snapshot":
            print(step)
            execute_step(step, dag[step], tracked.get(step))


def execute_step(
    step: StepURI, dependencies: List[StepURI], tracked: Manifest | None = None
) -> None:
    "Execute a single step."
    if step.scheme == "snapshot":
        return snapshots.Snapshot.load(step.path).fetch()

    elif step.scheme == "table":
        return tables.build_table(step, dependencies, tracked)

    elif step.scheme == "artifact":
        return artifacts.build_artifact(step, dependencies, tracked)

    else:
        raise ValueError(f"Unknown scheme {step.scheme}")


def in_topological_order(dag: Dag) -> List[StepURI]:
    # we need to retain dependencies, but not consider them as steps
    # included for execution
    return [
        step for step in graphlib.TopologicalSorter(dag).static_order() if step in dag
    ]


def in_dataset_order(dag: Dag) -> List[StepURI]:
    """Steps with each dataset after the datasets it depends on, and every
    version of a dataset together, e.g. for `alcove list`.

    A dataset's depth is the longest chain of datasets that feeds it, so
    snapshots come first. Ties are broken by URI. If datasets feed each other
    in a cycle, this falls back to sorting by URI.
    """
    feeds: dict[tuple[str, str], set[tuple[str, str]]] = {}
    for step, deps in dag.items():
        key = _dataset_key(step)
        feeds.setdefault(key, set())
        for dep in deps:
            dep_key = _dataset_key(dep)
            feeds.setdefault(dep_key, set())
            # one version of a dataset may be built from an earlier one
            if dep_key != key:
                feeds[key].add(dep_key)

    try:
        order = list(graphlib.TopologicalSorter(feeds).static_order())
    except graphlib.CycleError:
        # two datasets can each be built from a version of the other without
        # any step depending on itself; there's no dataset order to give then
        return sorted(dag)

    depth: dict[tuple[str, str], int] = {}
    for key in order:
        depth[key] = 1 + max((depth[d] for d in feeds[key]), default=-1)

    return sorted(dag, key=lambda s: (depth[_dataset_key(s)], s.uri))


def _dataset_key(step: StepURI) -> tuple[str, str]:
    "Every version of a dataset, `latest` and `*` included, shares this key."
    return (step.scheme, step.base_path)
