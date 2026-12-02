"""Verify a downloaded Docker kit and paste its output into a native text control."""

import argparse
import hashlib
import io
import os
import re
import secrets
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path
from urllib.request import Request, urlopen

from classroom import paste


def fetch_kit(directory: Path) -> None:
    formula = (Path(__file__).resolve().parents[1] / "Formula/terminal-copy.rb").read_text()

    def field(name: str) -> str:
        match = re.search(rf'^  {name} "([^"]+)"', formula, re.MULTILINE)
        if not match:
            raise ValueError(f"Missing {name} in the public formula")
        return match[1]

    version = field("version")
    wheel_url = field("url")
    expected_wheel = wheel_url.rsplit("/", 1)[1]
    url = wheel_url.rsplit("/", 1)[0] + f"/terminal-copy-docker-{version}.zip"
    request = Request(url, headers={"User-Agent": f"terminal-copy/{version} release-check"})
    with urlopen(request, timeout=45) as response:
        data = response.read()
    names = {"Dockerfile", "desktop_bridge.py", "terminal-copy", "terminal-copy.ps1", expected_wheel}
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        assert set(archive.namelist()) == names and len(archive.namelist()) == len(names)
        for name in names:
            (directory / name).write_bytes(archive.read(name))
    assert hashlib.sha256((directory / expected_wheel).read_bytes()).hexdigest() == field("sha256")
    (directory / "terminal-copy").chmod(0o755)
    print(f"Downloaded Docker kit {version} and verified its wheel against the tap formula.", flush=True)


def docker_output_fixture(directory: Path) -> None:
    """Stand in for a Linux container on native runners without a Linux daemon."""
    if sys.platform == "win32":
        # The published PowerShell launcher invokes a real executable with redirected byte streams.
        program = """
using System;
using System.IO;
class DockerOutput {
  public static int Main(string[] args) {
    if (args.Length < 3 || args[args.Length-3] != "/opt/terminal-copy/desktop_bridge.py") return 2;
    if (args[args.Length-1].EndsWith("/missing")) return 1;
    using (var text = File.OpenRead(Environment.GetEnvironmentVariable("TC_FIXTURE")))
      text.CopyTo(Console.OpenStandardOutput());
    return 0;
  }
}
"""
        (directory / "fixture.cs").write_text(program, encoding="utf-8")
        subprocess.run(["powershell", "-NoProfile", "-Command",
                        "Add-Type -Path fixture.cs -OutputAssembly docker.exe -OutputType ConsoleApplication"],
                       cwd=directory, check=True)
    else:
        stub = directory / "docker"
        stub.write_text('#!/bin/sh\nfor arg do last="$arg"; done\n'
                        'case "$last" in */missing) exit 1;; esac\ncat "$TC_FIXTURE"\n')
        stub.chmod(0o755)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host-bridge-only", action="store_true",
                        help="Use controlled container stdout while testing the real host clipboard launcher.")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="docker-classroom-") as name:
        directory = Path(name)
        kit = directory / "kit"
        kit.mkdir()
        fetch_kit(kit)
        sample = directory / "source file.txt"
        source = "\t// café λ 🍏\r\nlast line\n\n".encode()
        sample.write_bytes(source)
        unique = secrets.token_hex(6)
        account = "docker-check-" + unique
        image = "terminal-copy-check:" + unique
        volume = "terminal-copy-check-" + unique
        env = dict(os.environ, TERMINAL_COPY_DOCKER_IMAGE=image, TERMINAL_COPY_DOCKER_VOLUME=volume)
        env.pop("TERMINAL_COPY_SERVER", None)
        env.pop("TERMINAL_COPY_DOCKER_NETWORK", None)
        if args.host_bridge_only:
            docker_output_fixture(directory)
            env.update(PATH=str(directory) + os.pathsep + env["PATH"], TC_FIXTURE=str(sample))
        else:
            subprocess.run(["docker", "build", "-t", image, str(kit)], check=True, timeout=360)

        try:
            if sys.platform == "win32":
                launchers = [[shell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                              str(kit / "terminal-copy.ps1")] for shell in ("powershell", "pwsh")]
            else:
                launchers = [[str(kit / "terminal-copy")]]
            for launcher in launchers:
                address = account + "/demo"
                if not args.host_bridge_only:
                    result = subprocess.run([*launcher, "pushtext", "demo", str(sample)], env=env,
                                            input=(account + "\n").encode(), capture_output=True,
                                            timeout=120, cwd=directory)
                    assert result.returncode == 0, result.stderr.decode(errors="replace")
                    assert result.stdout.strip() == ("pulltext " + address).encode()
                subprocess.run([*launcher, "pulltext", address], env=env, cwd=directory,
                               timeout=90, check=True)
                # GUI editors normalize platform newlines, including a source with mixed LF and CRLF.
                expected = source.replace(b"\r\n", b"\n")
                assert paste().replace(b"\r\n", b"\n") == expected
                missing = subprocess.run([*launcher, "pulltext", account + "/missing"], env=env,
                                         cwd=directory, timeout=90)
                assert missing.returncode != 0
                assert paste().replace(b"\r\n", b"\n") == expected
        finally:
            if not args.host_bridge_only:
                subprocess.run(["docker", "volume", "rm", volume], check=False)
                subprocess.run(["docker", "image", "rm", image], check=False)
        mode = "host launcher with controlled container stdout" if args.host_bridge_only else "real Docker client and public service"
        print(f"Passed native editor paste and failed-pull preservation using {mode}.")


if __name__ == "__main__":
    main()
