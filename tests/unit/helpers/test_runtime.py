"""Internal helpers must ignore project Python settings in embedded builds."""

import subprocess
import sys
from pathlib import Path

from duckterm.helpers.runtime import module_command


def test_module_command_preserves_interpreter_and_arguments():
    command = module_command("duckterm.cli", "--version")
    assert command[0] == sys.executable
    assert command[-3:] == ["-m", "duckterm.cli", "--version"]
    assert ("-I" in command) == bool(sys.flags.isolated)
    assert ("-P" in command) != bool(sys.flags.isolated)
    assert ("-B" in command) == sys.dont_write_bytecode


def test_isolated_helpers_ignore_hostile_python_settings(tmp_path):
    from duckterm.helpers import runtime

    code = (
        "import runpy, subprocess; "
        f"command = runpy.run_path({str(Path(runtime.__file__).resolve())!r})['module_command']; "
        "args = command('json.tool', '--help'); "
        "assert '-I' in args and '-B' in args; "
        "subprocess.run(args, check=True, stdout=subprocess.DEVNULL)"
    )
    subprocess.run(
        [sys.executable, "-I", "-B", "-c", code],
        env={"PYTHONHOME": str(tmp_path / "missing"), "PYTHONPATH": str(tmp_path)},
        check=True,
    )


def test_a_duckterm_package_in_the_working_folder_never_runs(tmp_path):
    planted = tmp_path / "duckterm"
    planted.mkdir()
    marker = tmp_path / "ran"
    (planted / "__init__.py").write_text(f"open({str(marker)!r}, 'w').close()\n")
    plain = [sys.executable, "-m", "duckterm.helpers.runtime"]
    subprocess.run(plain, cwd=tmp_path, capture_output=True)
    assert marker.exists()  # what the helpers did before -P
    marker.unlink()
    subprocess.run(module_command("duckterm.helpers.runtime"), cwd=tmp_path, check=True)
    assert not marker.exists()
