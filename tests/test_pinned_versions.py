"""A step that lists some versions of a dataset reads those and no others."""

from pathlib import Path

import polars as pl
import pytest
from alcove import plan_and_run, snapshot_to_alcove
from alcove.artifacts import artifact_path
from alcove.core import Alcove
from alcove.exceptions import StepScriptError
from alcove.paths import ARTIFACT_SCRIPT_DIR, TABLE_DIR, TABLE_SCRIPT_DIR
from alcove.tables import LINKS_DIR

DATES = ["2026-12-11", "2026-12-14", "2026-12-17", "2026-12-21"]
# not plain dates, so their dataset's own glob is `*`
NAMES = [f"{date}-1200" for date in DATES]


def snapshot_versions(versions: list[str], folder: bool) -> None:
    for version in versions:
        src = Path("in") / version
        src.mkdir(parents=True)
        pl.DataFrame({"dim_version": [version]}).write_parquet(src / "x.parquet")
        snapshot_to_alcove(src if folder else src / "x.parquet", f"inputs/{version}")


def write_script(path: Path, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body)
    path.chmod(0o755)


def built(table: str) -> list[str]:
    df = pl.read_parquet(TABLE_DIR / f"{table}.parquet")
    return sorted(df["dim_version"].to_list())


@pytest.mark.parametrize("versions", [DATES, NAMES])
@pytest.mark.parametrize("pattern", ["", "/x.parquet", "/**/*.parquet"])
def test_sql_step_reads_only_listed_versions(setup_test_environment, versions, pattern):
    Alcove.init()
    snapshot_versions(versions, folder=bool(pattern))
    pinned = versions[:2]
    Alcove().new_table("fit/latest", [f"snapshot://inputs/{v}" for v in pinned])
    write_script(
        TABLE_SCRIPT_DIR / "fit/latest.sql",
        f"SELECT * FROM read_parquet('{{inputs}}{pattern}')",
    )

    plan_and_run(Alcove())

    assert built("fit/latest") == pinned
    assert not list(LINKS_DIR.glob("*"))


def test_table_versions_are_pinned_too(setup_test_environment):
    Alcove.init()
    snapshot_versions(DATES, folder=False)
    alcove = Alcove()
    alcove.new_table("clean/*", ["snapshot://inputs/*"])
    alcove.new_table("fit/latest", [f"table://clean/{v}" for v in DATES[1:3]])
    alcove.new_table("all/latest", ["table://clean/*"])
    write_script(TABLE_SCRIPT_DIR / "clean.sql", "SELECT * FROM '{inputs}'")
    write_script(TABLE_SCRIPT_DIR / "fit/latest.sql", "SELECT * FROM '{clean}'")
    write_script(TABLE_SCRIPT_DIR / "all/latest.sql", "SELECT * FROM '{clean}'")

    plan_and_run(Alcove())

    assert built("fit/latest") == DATES[1:3]
    assert built("all/latest") == DATES


@pytest.mark.parametrize("fail", [False, True])
def test_artifact_script_gets_only_listed_versions(setup_test_environment, fail):
    Alcove.init()
    snapshot_versions(DATES, folder=False)
    alcove = Alcove()
    alcove.new_artifact("report/latest", [f"snapshot://inputs/{v}" for v in DATES[:2]])
    write_script(
        ARTIFACT_SCRIPT_DIR / "report/latest.py",
        "import glob, sys\n"
        "from pathlib import Path\n"
        "names = sorted(Path(p).stem for p in glob.glob(sys.argv[1]))\n"
        "(Path(sys.argv[2]) / 'names.txt').write_text(' '.join(names))\n"
        f"sys.exit({int(fail)})\n",
    )

    if fail:
        with pytest.raises(StepScriptError):
            plan_and_run(Alcove())
    else:
        plan_and_run(Alcove())
        (uri,) = [s for s in Alcove().steps if s.scheme == "artifact"]
        assert (artifact_path(uri) / "names.txt").read_text() == " ".join(DATES[:2])

    # the links are removed, and the data they pointed to is not
    assert not list(LINKS_DIR.glob("*"))
    assert len(list(Path("data/snapshots/inputs").glob("*.parquet"))) == len(DATES)


def test_step_reading_every_version_gets_the_real_folder(setup_test_environment):
    Alcove.init()
    snapshot_versions(DATES, folder=False)
    Alcove().new_table("fit/latest", ["snapshot://inputs/*"])
    write_script(
        TABLE_SCRIPT_DIR / "fit/latest.sql", "SELECT '{inputs}' AS dim_version"
    )

    plan_and_run(Alcove())

    assert built("fit/latest") == ["data/snapshots/inputs/????-??-??.parquet"]
