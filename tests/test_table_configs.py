import sys

import pytest
from alcove import Alcove, audit_alcove, init_alcove, main, plan_and_run
from alcove.exceptions import ValidationError
from alcove.paths import TABLE_DIR, TABLE_SCRIPT_DIR
from alcove.storage import StorageConfig
from alcove.table_metadata import load_table_config
from alcove.types import StepURI
from alcove.utils import load_yaml

CONFIG = TABLE_SCRIPT_DIR / "numbers/latest.meta.yaml"
TABLE = TABLE_DIR / "numbers/latest.parquet"


@pytest.fixture
def alcove(offline) -> Alcove:
    "An alcove with one table and no config for it yet."
    init_alcove(StorageConfig("local"))
    alcove = Alcove()
    alcove.steps[StepURI.parse("table://numbers/latest")] = []
    alcove.save()
    CONFIG.parent.mkdir(parents=True)
    (TABLE_SCRIPT_DIR / "numbers/latest.sql").write_text("SELECT 1 AS dim_id")
    return alcove


@pytest.mark.parametrize(
    "text, message",
    [
        (
            "overrides:\n  name: x\n",
            "unknown key 'overrides'; did you mean 'override'?",
        ),
        ("override:\n  nme: x\n", "unknown key 'override.nme'; did you mean 'name'?"),
        (
            "validation:\n  unique_column: [a]\n",
            "unknown key 'validation.unique_column'; did you mean 'unique_columns'?",
        ),
        (
            "inherit:\n  table://a/latest:\n    fields: [name]\n    feilds: [name]\n",
            "unknown key 'inherit.table://a/latest.feilds'; did you mean 'fields'?",
        ),
        (
            "zzz: 1\n",
            "unknown key 'zzz'; expected one of inherit, override, schema, validation",
        ),
        ("override:\n  name: 3\n", "override.name: 3 is not of type 'string'"),
        ("override: [\n", "is not valid YAML"),
        ("", "None is not of type 'object'"),
    ],
)
def test_an_invalid_config_is_explained(tmp_path, text, message):
    path = tmp_path / "latest.meta.yaml"
    path.write_text(text)
    with pytest.raises(ValidationError) as e:
        load_table_config(path)
    assert message in str(e.value)
    assert str(path) in str(e.value)


def test_every_problem_is_listed(tmp_path):
    path = tmp_path / "latest.meta.yaml"
    path.write_text("overrides: {}\nvalidations: {}\noverride:\n  name: 3\n")
    with pytest.raises(ValidationError) as e:
        load_table_config(path)
    assert len(str(e.value).splitlines()) == 4


def test_a_config_may_use_every_known_key(tmp_path):
    path = tmp_path / "latest.meta.yaml"
    path.write_text("""\
inherit:
  snapshot://a/2024-01-01:
    fields: [license]
override:
  name: a
  description: b
  source_name: c
  source_url: https://example.com
  date_accessed: "2024-01-01"
  access_notes: d
  license: e
  license_url: https://example.com
schema:
  dim_id: integer
validation:
  required_columns: [dim_id]
  unique_columns: [dim_id]
  not_null: [dim_id]
  require_dimension_prefix: true
""")
    assert set(load_table_config(path)) == {
        "inherit",
        "override",
        "schema",
        "validation",
    }


def test_run_refuses_a_bad_config_and_keeps_the_last_build(alcove):
    plan_and_run(alcove)
    built = TABLE.read_bytes()
    CONFIG.write_text("overrides:\n  name: Numbers\n")

    with pytest.raises(ValidationError, match="did you mean 'override'"):
        plan_and_run(alcove)
    assert TABLE.read_bytes() == built

    CONFIG.write_text("override:\n  name: Numbers\n")
    plan_and_run(alcove)
    metadata = load_yaml(TABLE.with_suffix(".meta.yaml"))
    assert metadata["name"] == "Numbers"


def test_audit_lists_every_bad_config(alcove):
    audit_alcove(alcove)

    CONFIG.write_text("overrides: {}\n")
    # a config shared by every version of a table
    (TABLE_SCRIPT_DIR / "daily.meta.yaml").write_text("inherits: {}\n")
    with pytest.raises(ValidationError) as e:
        audit_alcove(alcove)
    assert str(CONFIG) in str(e.value)
    assert "daily.meta.yaml" in str(e.value)


def test_audit_leaves_files_inside_a_step_folder_alone(alcove):
    folder = TABLE_SCRIPT_DIR / "other/latest"
    (folder / "nested").mkdir(parents=True)
    (folder / "__main__.py").write_text("")
    (folder / "nested" / "lookup.meta.yaml").write_text("anything: goes\n")
    audit_alcove(alcove)


@pytest.mark.parametrize("command", ["audit", "run"])
def test_the_cli_reports_a_bad_config_without_a_traceback(
    alcove, monkeypatch, capsys, command
):
    CONFIG.write_text("overrides: {}\n")
    monkeypatch.setattr(sys, "argv", ["alcove", command])
    with pytest.raises(SystemExit) as e:
        main()
    assert e.value.code == 1
    assert capsys.readouterr().err == (
        f"alcove: error: Invalid table config {CONFIG}:\n"
        "  unknown key 'overrides'; did you mean 'override'?\n"
    )
