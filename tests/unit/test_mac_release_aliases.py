"""Two app downloads must preserve each installed profile's own update assets."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.skipif(os.name == "nt", reason="Mac release shell")
@pytest.mark.parametrize("verification_fails", [False, True])
def test_release_stages_two_app_downloads_and_preserves_three_profile_updates(
    tmp_path, verification_fails
):
    archives = tmp_path / "archives"
    archives.mkdir()
    originals = {}
    for edition in ("Lite", "Code", "Full"):
        for ext in ("zip", "dmg"):
            path = archives / f"DuckTerm-{edition}-0.4.999-macos-arm64.{ext}"
            originals[path] = f"{edition}:{ext}".encode()
            path.write_bytes(originals[path])
    driver = tmp_path / "python-fixture"
    driver.write_text(
        f"#!{sys.executable}\n"
        "import json,os,pathlib,sys\n"
        "args=sys.argv[1:]\n"
        "with open(os.environ['CALLS'],'a') as f: f.write(json.dumps(args)+'\\n')\n"
        "if args[0].endswith('verify_mac_installers.py'):\n"
        "    sys.exit(int(os.environ['VERIFY_FAIL']))\n"
        "out=pathlib.Path(args[args.index('--output')+1]); out.mkdir()\n"
        "for edition in ('lite','code','full'):\n"
        "    (out/f'appcast-{edition}-arm64.xml').write_text(edition)\n"
    )
    driver.chmod(0o755)
    release = (ROOT / "scripts/release.sh").read_text()
    block = release[release.index("MAC_ASSETS=()") : release.index('echo "==> building wheel')]
    script = tmp_path / "assets.sh"
    script.write_text(block + '\nprintf "%s\\n" "${MAC_ASSETS[@]}"\n')
    calls = tmp_path / "calls.jsonl"
    result = subprocess.run(
        ["/bin/bash", "-eu", str(script)],
        capture_output=True,
        text=True,
        env={
            "PATH": "/usr/bin:/bin",
            "HOME": str(tmp_path),
            "TMPDIR": str(tmp_path),
            "CHANNEL": "prod",
            "VERSION": "0.4.999",
            "PY": str(driver),
            "DUCKTERM_MAC_RELEASE_DIR": str(archives),
            "DUCKTERM_SPARKLE_SIGN_TOOL": "/fixture/signer",
            "CALLS": str(calls),
            "VERIFY_FAIL": str(int(verification_fails)),
        },
    )
    assert all(path.read_bytes() == content for path, content in originals.items())
    steps = [json.loads(line) for line in calls.read_text().splitlines()]
    assert [step[0] for step in steps] == [
        "scripts/build_update_feeds.py",
        "scripts/verify_mac_installers.py",
    ]
    assert not any("--notice-feeds" in step for step in steps)
    if verification_fails:
        assert result.returncode != 0
        assert not list(tmp_path.rglob("DuckTeams-macos-arm64.*"))
        assert not list(tmp_path.rglob("DuckWorks-macos-arm64.*"))
        assert not list(tmp_path.rglob("Fjord-*-macos-arm64.*"))
        return
    assert result.returncode == 0, result.stderr
    assets = [Path(line) for line in result.stdout.splitlines()]
    assert len(assets) == len(set(assets)) == 23
    assert all(path.is_absolute() and path.is_file() for path in assets)
    assert set(originals).issubset(assets)
    by_name = {path.name: path for path in assets}
    for edition in ("Lite", "Code", "Full"):
        assert by_name[f"appcast-{edition.lower()}-arm64.xml"].read_text() == edition.lower()
        for ext in ("zip", "dmg"):
            source = edition
            assert by_name[f"DuckTerm-{edition}-macos-arm64.{ext}"].read_bytes() == (
                f"{source}:{ext}".encode()
            )
    for ext in ("zip", "dmg"):
        assert by_name[f"DuckTeams-macos-arm64.{ext}"].read_bytes() == f"Code:{ext}".encode()
        assert by_name[f"DuckWorks-macos-arm64.{ext}"].read_bytes() == f"Full:{ext}".encode()

        assert by_name[f"Fjord-Teams-macos-arm64.{ext}"].read_bytes() == f"Code:{ext}".encode()
        assert by_name[f"Fjord-Works-macos-arm64.{ext}"].read_bytes() == f"Full:{ext}".encode()
