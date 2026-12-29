"""Keep internal Python helpers on the backend's interpreter and isolation mode."""

import sys


def module_command(module: str, *args: str) -> list[str]:
    # Helpers often start in a session's repository (companion shells, pane
    # logs). -m puts the cwd first on sys.path, so a planted duckterm/ there
    # would run as the owner; -P (implied by -I) leaves it off.
    flags = ["-I"] if sys.flags.isolated else ["-P"]
    if sys.dont_write_bytecode:
        flags.append("-B")
    return [sys.executable, *flags, "-m", module, *args]
