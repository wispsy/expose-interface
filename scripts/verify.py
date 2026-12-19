"""Qualify the Python 3.11 floor and keep newer Peaches checks independent."""
import argparse
import hashlib
import json
from pathlib import Path
import os
import subprocess
import sys
from tempfile import TemporaryDirectory
import venv

ROOT = Path(__file__).resolve().parents[1]


def main():
    argp = argparse.ArgumentParser(description=__doc__)
    argp.add_argument("--reports", type=Path, default=ROOT / ".pilot-reports")
    argp.add_argument("--mode", choices=("all", "tests", "distribution"), default="all")
    argp.add_argument("--hidden-moves", type=Path)
    argp.add_argument("--tag")
    args = argp.parse_args()
    if subprocess.check_output(["git", "status", "--porcelain"], cwd=ROOT):
        argp.error("Use a clean worktree")
    report = args.reports.resolve()
    report.mkdir(exist_ok=True, parents=True)
    env = {k: v for k, v in os.environ.items() if k not in {"VIRTUAL_ENV", "PYTHONPATH"}}

    def run(*command):
        subprocess.run(tuple(map(str, command)), cwd=ROOT, check=True, env=env)

    with TemporaryDirectory(prefix="expose-interface-tools-") as temp:
        tools = Path(temp) / "env"
        venv.EnvBuilder(with_pip=True).create(tools)
        bin_dir = tools / ("Scripts" if os.name == "nt" else "bin")
        suffix = ".exe" if os.name == "nt" else ""
        python, ev = (bin_dir / (name + suffix) for name in ("python", "ev"))
        pip_module = ("-m", "pip")
        if os.name == "nt":
            # pip may block the wheel ZIP codec's first import during install.
            pip_module = ("-I", "-c", "import encodings.cp437; import runpy; runpy.run_module('pip', run_name='__main__')")
        pip = (python, *pip_module, "--isolated", "--disable-pip-version-check")
        for requirement in ("bootstrap",):
            run(*pip, "install", "--index-url", "https://pypi.org/simple/", "--only-binary=:all:",
                "--require-hashes", "-r", ROOT / ".ci" / f"{requirement}.txt")
        if args.mode != "distribution":
            run(ev, "install")
            run(ev, "env", "verify")
            run(ev, "exec", "python", "-W", "error::ResourceWarning", "-m", "unittest", "discover", "-s", "tests", "-v")
            if sys.version_info >= (3, 12):
                run(*pip, "install", "--index-url", "https://pypi.org/simple/", "--only-binary=:all:",
                    "--require-hashes", "-r", ROOT / ".ci" / "peaches.txt")
                run(*pip, "install", "--no-deps", "--no-build-isolation", ROOT)
                peaches = bin_dir / ("peaches" + suffix)
                run(peaches, "check", "src", "tests")
                run(peaches, "lint", "--profile", "wispsy-core-v1", "src", "tests")
                run(peaches, "test", "tests", "--backend", "unittest")
        if args.mode != "tests":
            cmd = [python, "scripts/check_distribution.py", "--ev", ev, "--dist", report / "dist"]
            if args.hidden_moves:
                cmd += ["--hidden-moves", args.hidden_moves.resolve()]
            if args.tag:
                cmd += ["--tag", args.tag]
            run(*cmd)
    artifacts = {file.name: hashlib.sha256(file.read_bytes()).hexdigest()
                 for file in (report / "dist").glob("*") if file.is_file()}
    (report / "verification.json").write_text(json.dumps({
        "commit": subprocess.check_output(["git", "rev-parse", "HEAD"], text=True, cwd=ROOT).strip(),
        "python": sys.version, "sha256": artifacts,
    }, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
