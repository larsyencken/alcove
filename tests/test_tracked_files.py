import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from alcove import Alcove, audit_alcove, init_alcove, main, plan_and_run
from alcove.exceptions import StepDefinitionError, ValidationError
from alcove.paths import ARTIFACT_SCRIPT_DIR, TABLE_SCRIPT_DIR
from alcove.rename import rename_dataset
from alcove.storage import StorageConfig
from alcove.tracked import tracked_files
from alcove.types import StepURI
from alcove.utils import load_yaml

TABLE = StepURI.parse("table://numbers/latest")
SHARED = Path("src/shared")


@pytest.fixture
def project(offline) -> Path:
    "An alcove in a git repo, with a shared package and a table that declares it."
    subprocess.run(["git", "init", "-q"], check=True)
    init_alcove(StorageConfig("local"))
    SHARED.mkdir(parents=True)
    (SHARED / "__init__.py").write_text("")
    (SHARED / "curves.py").write_text("A = 1\n")
    script = TABLE_SCRIPT_DIR / "numbers/latest.sql"
    script.parent.mkdir(parents=True)
    script.write_text("SELECT 1 AS dim_id")
    declare("table://numbers/latest", "file://src/shared")
    return offline


def declare(step: str, *deps: str) -> None:
    config = yaml.safe_load(Path("alcove.yaml").read_text())
    config["steps"][step] = list(deps)
    Path("alcove.yaml").write_text(yaml.safe_dump(config, sort_keys=False))


def built(capsys, **kwargs) -> bool:
    "Run alcove; did it build anything?"
    capsys.readouterr()
    plan_and_run(Alcove(), **kwargs)
    return "Already up to date" not in capsys.readouterr().out


def test_changes_to_a_declared_folder_rebuild_the_step(project, capsys):
    assert built(capsys)
    assert not built(capsys)

    (SHARED / "curves.py").write_text("A = 2\n")
    assert built(capsys)
    assert not built(capsys)

    (SHARED / "new.py").write_text("")
    assert built(capsys)
    assert not built(capsys)

    (SHARED / "new.py").unlink()
    assert built(capsys)
    assert not built(capsys)


def test_ignored_files_are_not_tracked(project, capsys):
    Path(".gitignore").write_text("*.log\nbuild/\n")
    assert built(capsys)

    (SHARED / "run.log").write_text("x")
    (SHARED / "build").mkdir()
    (SHARED / "build/out.py").write_text("x")
    (SHARED / "__pycache__").mkdir()
    (SHARED / "__pycache__/curves.pyc").write_text("x")
    assert not built(capsys)


def test_a_file_deleted_from_disk_but_not_from_git_is_left_out(project):
    subprocess.run(["git", "add", "src"], check=True)
    (SHARED / "curves.py").unlink()
    assert tracked_files("file://src/shared") == [SHARED / "__init__.py"]


def test_changing_the_declaration_rebuilds_the_step(project, capsys):
    assert built(capsys)
    declare(str(TABLE), "file://src/shared/curves.py")
    assert built(capsys)
    assert not built(capsys)
    declare(str(TABLE))
    assert built(capsys)
    assert not built(capsys)


def test_files_are_not_passed_to_the_script(project, capsys):
    script = ARTIFACT_SCRIPT_DIR / "report/latest.py"
    script.parent.mkdir(parents=True)
    script.write_text(
        "import sys, pathlib\n"
        "*deps, out = sys.argv[1:]\n"
        "text = pathlib.Path('src/shared/curves.py').read_text()\n"
        "(pathlib.Path(out) / 'out.txt').write_text(f'{len(deps)} {text}')\n"
    )
    script.chmod(0o755)
    declare("artifact://report/latest", "file://src/shared", str(TABLE))
    assert built(capsys)
    out = Path("data/artifacts/report/latest/out.txt")
    assert out.read_text() == "1 A = 1\n"
    assert not built(capsys)

    (SHARED / "curves.py").write_text("A = 2\n")
    assert built(capsys)
    assert out.read_text() == "1 A = 2\n"


def test_a_wildcard_step_tracks_files_for_every_version(project, capsys):
    for day in ("2026-01-01", "2026-01-02"):
        script = TABLE_SCRIPT_DIR / f"raw/{day}.sql"
        script.parent.mkdir(exist_ok=True)
        script.write_text("SELECT 1 AS dim_id")
        declare(f"table://raw/{day}")
    (TABLE_SCRIPT_DIR / "clean.sql").write_text("SELECT * FROM '{raw}'")
    declare("table://clean/*", "table://raw/*", "file://src/shared/curves.py")
    assert built(capsys)

    (SHARED / "curves.py").write_text("A = 2\n")
    plan_and_run(Alcove(), regex="clean")
    out = capsys.readouterr().out
    assert "table://clean/2026-01-01" in out
    assert "table://clean/2026-01-02" in out


@pytest.mark.parametrize(
    "uri",
    [
        "file:///etc/hosts",
        "file:////etc/hosts",
        "file://../secret.txt",
        "file://src/../../secret.txt",
        "file://src/shared/..",
        "file://.",
        "file://./",
        "file://data/tables",
        "file://src/../data/tables",
        "file://.git/config",
    ],
)
def test_paths_outside_the_project_are_refused_on_loading(project, uri):
    (project.parent / "secret.txt").write_text("secret")
    declare(str(TABLE), uri)
    with pytest.raises(StepDefinitionError):
        Alcove()


@pytest.mark.parametrize("uri", ["file://~/x", "file://localhost/etc/hosts"])
def test_other_ways_to_spell_an_outside_path_are_just_missing_files(project, uri):
    with pytest.raises(StepDefinitionError, match="does not exist"):
        tracked_files(uri)


@pytest.mark.parametrize("in_git", [True, False])
@pytest.mark.parametrize("kind", ["file", "folder"])
def test_a_symlink_out_of_the_project_is_refused(offline, kind, in_git):
    if in_git:
        subprocess.run(["git", "init", "-q"], check=True)
    outside = offline.parent / "outside"
    outside.mkdir()
    (outside / "x.py").write_text("")
    SHARED.mkdir(parents=True)
    target = outside / "x.py" if kind == "file" else outside
    (SHARED / "link").symlink_to(target)

    # both when it is the path declared, and when it is inside that folder
    for uri in ("file://src/shared/link", "file://src/shared"):
        with pytest.raises(StepDefinitionError, match="leads outside the project"):
            tracked_files(uri)


def test_a_symlink_into_data_is_refused(project):
    (SHARED / "link").symlink_to(Path("data").resolve())
    with pytest.raises(StepDefinitionError, match="which alcove manages"):
        tracked_files("file://src/shared")


def test_a_symlink_inside_the_project_is_followed(project):
    Path("lib").mkdir()
    Path("lib/a.py").write_text("")
    (SHARED / "lib").symlink_to(os.path.abspath("lib"))
    assert SHARED / "lib/a.py" in tracked_files("file://src/shared")


def test_a_symlink_cycle_is_refused(project):
    (SHARED / "loop").symlink_to(SHARED.resolve())
    with pytest.raises(StepDefinitionError, match="cycle"):
        tracked_files("file://src/shared")


def test_missing_ignored_and_empty_paths_are_refused(project):
    Path(".gitignore").write_text("*.log\n")
    (SHARED / "run.log").write_text("x")
    Path("empty").mkdir()
    for uri, message in [
        ("file://src/nope", "does not exist"),
        ("file://src/shared/run.log", "ignored by git"),
        ("file://empty", "no files"),
    ]:
        with pytest.raises(StepDefinitionError, match=message):
            tracked_files(uri)
        declare(str(TABLE), uri)
        with pytest.raises(ValidationError, match=message):
            audit_alcove(Alcove())


def test_folders_work_outside_a_git_repo(offline):
    SHARED.mkdir(parents=True)
    (SHARED / "a.py").write_text("")
    (SHARED / ".swp").write_text("")
    assert tracked_files("file://src/shared") == [SHARED / "a.py"]


def test_the_environment_of_a_git_hook_does_not_mislead_git(project, monkeypatch):
    Path(".gitignore").write_text("*.log\n")
    (SHARED / "run.log").write_text("x")
    monkeypatch.setenv("GIT_DIR", ".git")
    assert SHARED / "run.log" not in tracked_files("file://src/shared")


def test_new_steps_can_declare_files(project):
    alcove = Alcove()
    alcove.new_table("other/latest", [str(TABLE), "file://src/shared"])
    assert load_yaml(Path("alcove.yaml"))["steps"]["table://other/latest"] == [
        str(TABLE),
        "file://src/shared",
    ]
    with pytest.raises(StepDefinitionError):
        alcove.new_table("third/latest", ["file://src/nope"])


def test_a_rename_keeps_files_and_follows_those_it_moves(project, capsys):
    helper = TABLE_SCRIPT_DIR / "numbers/helper.csv"
    helper.write_text("a")
    declare(str(TABLE), "file://src/shared", f"file://{helper}")
    rename_dataset(Alcove(), "table://numbers", "table://digits")
    assert load_yaml(Path("alcove.yaml"))["steps"]["table://digits/latest"] == [
        "file://src/shared",
        "file://src/steps/tables/digits/helper.csv",
    ]
    assert built(capsys)


def test_the_cli_refuses_an_outside_path_without_a_traceback(
    project, monkeypatch, capsys
):
    declare(str(TABLE), "file:///etc/hosts")
    monkeypatch.setattr(sys, "argv", ["alcove", "list"])
    with pytest.raises(SystemExit) as e:
        main()
    assert e.value.code == 1
    assert capsys.readouterr().err.startswith(
        "alcove: error: file:///etc/hosts must be a path inside the project"
    )
