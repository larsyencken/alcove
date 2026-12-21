from pathlib import Path

import pytest
from alcove import Alcove, init_alcove, plan_and_run
from alcove.paths import TABLE_SCRIPT_DIR
from alcove.steps import matching_steps, with_inputs
from alcove.storage import StorageConfig
from alcove.types import Dag, StepURI

# source -> a -> dash, which also reads other; source -> b -> report
STEPS = {
    "table://source/latest": [],
    "table://other/latest": [],
    "table://a/latest": ["source"],
    "table://b/latest": ["source"],
    "table://dash/latest": ["a", "other"],
    "table://report/latest": ["b"],
}


def uri(name: str) -> StepURI:
    return StepURI.parse(f"table://{name}/latest")


DAG: Dag = {
    StepURI.parse(step): [uri(dep) for dep in deps] for step, deps in STEPS.items()
}


def names(steps) -> set[str]:
    return {step.base_path for step in steps}


@pytest.mark.parametrize(
    "regex, wanted, needed",
    [
        ("^table://a/", "a dash", "a dash source other"),
        ("^table://dash/", "dash", "dash a source other"),
        ("^table://report/", "report", "report b source"),
        (
            "^table://source/",
            "source a b dash report",
            "source a b dash report other",
        ),
        ("//(a|report)/", "a dash report", "a dash report b source other"),
        ("nothing", "", ""),
    ],
)
def test_selection_leaves_out_unrelated_steps(regex, wanted, needed):
    matched = matching_steps(DAG, regex)
    assert names(matched) == set(wanted.split())

    dag = with_inputs(DAG, matched)
    assert names(dag) == set(needed.split())
    # every step comes with all of its dependencies
    assert all(dag[step] == DAG[step] for step in dag)


@pytest.fixture
def built(offline) -> Alcove:
    "An alcove with the steps above, all up to date."
    init_alcove(StorageConfig("local"))
    alcove = Alcove()
    alcove.steps = dict(DAG)
    alcove.save()
    for step in DAG:
        write_sql(step.base_path, "SELECT 1 AS dim_id")
    plan_and_run(alcove)
    return alcove


def write_sql(name: str, sql: str) -> None:
    script = TABLE_SCRIPT_DIR / f"{name}/latest.sql"
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_text(sql)


def ran(alcove: Alcove, capsys, **kwargs) -> set[str]:
    "Run alcove, returning the names of the tables it built."
    capsys.readouterr()
    plan_and_run(alcove, **kwargs)
    out = capsys.readouterr().out
    return {name for name in names(DAG) if str(uri(name)) in out.splitlines()}


def test_force_with_a_regex_leaves_inputs_alone(built, capsys):
    assert ran(built, capsys, regex="^table://a/", force=True) == {"a", "dash"}


def test_force_with_a_regex_still_builds_a_stale_input(built, capsys):
    write_sql("source", "SELECT 2 AS dim_id")
    assert ran(built, capsys, regex="^table://dash/", force=True) == {
        "source",
        "a",
        "dash",
    }


def test_force_without_a_regex_rebuilds_everything(built, capsys):
    assert ran(built, capsys, force=True) == names(DAG)


def test_dry_run_lists_the_same_steps(built, capsys):
    listed = ran(built, capsys, regex="^table://a/", force=True, dry_run=True)
    assert listed == {"a", "dash"}


def test_a_broken_unrelated_step_does_not_stop_a_filtered_run(built, capsys):
    write_sql("b", "SELECT nonsense FROM nowhere")
    write_sql("a", "SELECT 3 AS dim_id")
    assert ran(built, capsys, regex="^table://a/") == {"a", "dash"}
    assert Path("data/tables/report/latest.parquet").exists()
