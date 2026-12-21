import random
import sys
from typing import Any, Optional

import polars as pl
import pytest
from alcove import init_alcove, main, plan_and_run
from alcove.core import Alcove
from alcove.exceptions import StepDefinitionError
from alcove.paths import SNAPSHOT_DIR, TABLE_DIR, TABLE_SCRIPT_DIR
from alcove.storage import StorageConfig
from alcove.tables import _metadata_path, build_table
from alcove.types import StepURI
from alcove.utils import checksum_file, load_yaml, save_yaml


# Fixture now moved to conftest.py


def test_generate_without_deps(setup_test_environment):
    # Create dummy dependencies
    data = {"dim_col1": [1, 3], "col2": [2, 4]}
    expected_df = pl.DataFrame(data)

    # Create dummy script
    uri = StepURI.parse("table://dataset/latest")
    script_path = TABLE_SCRIPT_DIR / "dataset/latest.py"
    script_path.parent.mkdir(parents=True, exist_ok=True)
    script_path.write_text(
        """#!/usr/bin/env python3
import sys
import polars as pl

data = {
    "dim_col1": [1, 3],
    "col2": [2, 4]
}

df = pl.DataFrame(data)

output_file = sys.argv[-1]
df.write_parquet(output_file)
"""
    )
    script_path.chmod(0o755)

    # Create TableStep instance
    uri = StepURI.parse("table://dataset/latest")

    build_table(uri, [])

    # Check data frame content
    dest_file = TABLE_DIR / "dataset/latest.parquet"
    assert dest_file.exists()
    result_df = pl.read_parquet(dest_file)
    assert result_df.equals(expected_df)


def test_generate_without_dimension_col(setup_test_environment):
    "dim_ columns are optional; without any, there is no key to enforce."
    uri = StepURI.parse("table://dataset/latest")
    script_path = TABLE_SCRIPT_DIR / "dataset/latest.py"
    script_path.parent.mkdir(parents=True, exist_ok=True)
    script_path.write_text(
        """#!/usr/bin/env python3
import sys
import polars as pl

data = {
    "col1": [1, 3],
    "col2": [2, 4]
}

df = pl.DataFrame(data)

output_file = sys.argv[-1]
df.write_parquet(output_file)
"""
    )
    script_path.chmod(0o755)

    uri = StepURI.parse("table://dataset/latest")

    build_table(uri, [])
    assert pl.read_parquet(TABLE_DIR / "dataset/latest.parquet").columns == [
        "col1",
        "col2",
    ]


def test_generate_with_deps(setup_test_environment):
    dep1 = add_mock_snapshot()
    dep2 = add_mock_snapshot()
    deps = [dep1, dep2]

    # Create dummy script
    uri = StepURI.parse("table://dataset/latest")
    script_path = TABLE_SCRIPT_DIR / "dataset/latest.py"
    script_path.parent.mkdir(parents=True, exist_ok=True)
    script_path.write_text(
        """#!/usr/bin/env python3
import sys
import polars as pl

data = {
    "dim_col1": [1, 3],
    "col2": [2, 4]
}

df = pl.DataFrame(data)

output_file = sys.argv[-1]
df.write_parquet(output_file)
"""
    )
    script_path.chmod(0o755)

    build_table(uri, deps)


def test_generate_with_single_dep(setup_test_environment):
    expected_metadata = {
        "name": "Huzzah",
        "source_name": "Huzzah",
        "source_url": "https://a.com/b/c",
    }
    dep = add_mock_snapshot(expected_metadata)
    deps = [dep]

    # Create dummy script
    uri = StepURI.parse("table://dataset/latest")
    script_path = TABLE_SCRIPT_DIR / "dataset/latest.py"
    script_path.parent.mkdir(parents=True, exist_ok=True)
    script_path.write_text(
        """#!/usr/bin/env python3
import sys
import polars as pl

data = {
    "dim_col1": [1, 3],
    "col2": [2, 4]
}

df = pl.DataFrame(data)

output_file = sys.argv[-1]
df.write_parquet(output_file)
"""
    )
    script_path.chmod(0o755)

    build_table(uri, deps)

    metadata = load_yaml(_metadata_path(uri))
    for key, value in expected_metadata.items():
        assert metadata[key] == value


def test_generate_with_sql_step(setup_test_environment):
    # Create dummy dependencies
    data = {"dim_col1": [1, 3], "col2": [2, 4]}
    expected_df = pl.DataFrame(data)

    # Create dummy SQL script
    uri = StepURI.parse("table://dataset/latest")
    script_path = TABLE_SCRIPT_DIR / "dataset/latest.sql"
    script_path.parent.mkdir(parents=True, exist_ok=True)
    script_path.write_text(
        """
SELECT
    1 AS dim_col1,
    2 AS col2
UNION ALL
SELECT
    3 AS dim_col1,
    4 AS col2
"""
    )

    # Create TableStep instance
    uri = StepURI.parse("table://dataset/latest")

    build_table(uri, [])

    # Check data frame content
    dest_file = TABLE_DIR / "dataset/latest.parquet"
    assert dest_file.exists()
    result_df = pl.read_parquet(dest_file)
    assert result_df.equals(expected_df)


def test_generate_with_duplicate_dim_rows(setup_test_environment):
    """Tables with duplicate dim_ rows should fail validation."""
    uri = StepURI.parse("table://dataset/latest")
    script_path = TABLE_SCRIPT_DIR / "dataset/latest.py"
    script_path.parent.mkdir(parents=True, exist_ok=True)
    script_path.write_text(
        """#!/usr/bin/env python3
import sys
import polars as pl

data = {
    "dim_col1": [1, 1, 3],
    "col2": [2, 2, 4]
}

df = pl.DataFrame(data)

output_file = sys.argv[-1]
df.write_parquet(output_file)
"""
    )
    script_path.chmod(0o755)

    with pytest.raises(Exception, match="duplicate rows"):
        build_table(uri, [])


def add_mock_snapshot(metadata: Optional[dict[str, Any]] = None) -> StepURI:
    # choose the uri
    uri = StepURI("snapshot", random_path())

    # make the matching data file
    fill = "\n".join(random_string() for _ in range(5))
    dest_path = (SNAPSHOT_DIR / uri.path).with_suffix(".txt")
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    dest_path.write_text(fill)

    # make the matching metadata file
    metadata_path = dest_path.with_suffix(".meta.yaml")
    save_yaml(
        {
            "uri": str(uri),
            "version": 1,
            "checksum": checksum_file(dest_path),
            "extension": ".txt",
            "snapshot_type": "file",
            **(metadata or {}),
        },
        metadata_path,
    )

    return uri


def random_string() -> str:
    return "".join(random.choices("abcdefghijklmnopqrstuvwxyz", k=80))


def random_path() -> str:
    # return a path between 1 and 5 segments deep
    n_segments = random.randint(1, 5)
    parts = []
    for _ in range(n_segments):
        parts.append(random.choice(["a", "b", "c", "d", "e"]))

    if random.random() < 0.5:
        parts.append("latest")
    else:
        parts.append(random_date())

    return "/".join(parts)


def random_date() -> str:
    return f"{random.randint(2000, 2021)}-{random.randint(1, 12):02d}-{random.randint(1, 28):02d}"


def test_step_killed_by_signal_says_so(setup_test_environment, monkeypatch, capfd):
    uri = StepURI.parse("table://dataset/latest")
    script_path = TABLE_SCRIPT_DIR / "dataset/latest.py"
    script_path.parent.mkdir(parents=True, exist_ok=True)
    script_path.write_text(
        """#!/usr/bin/env python3
import os
import signal

os.kill(os.getpid(), signal.SIGKILL)
"""
    )
    script_path.chmod(0o755)
    Alcove.init().new_table(uri.path, [])

    monkeypatch.setattr(sys, "argv", ["alcove", "run"])
    with pytest.raises(SystemExit) as exc:
        main()

    assert exc.value.code == 128 + 9
    err = capfd.readouterr().err
    assert "killed by SIGKILL" in err
    assert "Traceback" not in err


def _sql_table(sql: str) -> Alcove:
    init_alcove(StorageConfig("local"))
    alcove = Alcove()
    alcove.steps[StepURI.parse("table://dataset/latest")] = []
    alcove.save()
    script = TABLE_SCRIPT_DIR / "dataset/latest.sql"
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_text(sql)
    return Alcove()


def test_a_damaged_table_is_rebuilt(offline, capsys):
    alcove = _sql_table("SELECT 1 AS dim_id")
    plan_and_run(alcove)
    table = TABLE_DIR / "dataset/latest.parquet"
    table.write_text("junk")

    plan_and_run(alcove)
    assert pl.read_parquet(table)["dim_id"].to_list() == [1]

    capsys.readouterr()
    plan_and_run(alcove)
    assert "Already up to date" in capsys.readouterr().out


@pytest.mark.parametrize("sql", ["{'a': 1}", "'{4}'", "'}'", "{}"])
def test_undoubled_braces_in_sql_are_explained(offline, sql):
    alcove = _sql_table(f"SELECT {sql} AS dim_id")
    with pytest.raises(StepDefinitionError, match="Write any other braces twice"):
        plan_and_run(alcove)


def test_doubled_braces_in_sql_reach_duckdb(offline):
    plan_and_run(_sql_table("SELECT 1 AS dim_id, {{'a': 2}} AS s"))
    df = pl.read_parquet(TABLE_DIR / "dataset/latest.parquet")
    assert df["s"].to_list() == [{"a": 2}]


def test_the_cli_explains_a_bad_sql_template(offline, monkeypatch, capsys):
    _sql_table("SELECT {'a': 1} AS dim_id")
    monkeypatch.setattr(sys, "argv", ["alcove", "run"])
    with pytest.raises(SystemExit) as e:
        main()
    assert e.value.code == 1
    assert capsys.readouterr().err.startswith("alcove: error: Cannot fill in")
