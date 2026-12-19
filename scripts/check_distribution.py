"""Build and verify installed library/consumer wheels outside their source trees."""

import argparse
import os
from pathlib import Path
from email.parser import BytesParser
import tomllib
import venv
import zipfile
import subprocess
import sys
from tempfile import TemporaryDirectory


def run(*command, cwd, environment, status=0, output=None):
    result = subprocess.run(command, cwd=cwd, env=environment, text=True, capture_output=True)
    if result.returncode != status or (output is not None and output not in result.stdout):
        raise RuntimeError(f"Command failed: {command!r}\nstatus={result.returncode}\n{result.stdout}\n{result.stderr}")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hidden-moves", type=Path, help="Optional actual consumer checkout for installed-wheel conformance.")
    parser.add_argument("--ev", type=Path, required=True)
    parser.add_argument("--dist", type=Path, required=True)
    parser.add_argument("--tag")
    arguments = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    project = tomllib.loads((root / "pyproject.toml").read_text())["project"]
    if arguments.tag and arguments.tag != "v" + project["version"]:
        parser.error("Tag must match the version")
    library_dist = arguments.dist.resolve()
    if library_dist.exists() and any(library_dist.iterdir()):
        parser.error("Output directory must be empty")
    ev = str(arguments.ev)
    environment = dict(os.environ)
    environment.pop("PYTHONPATH", None)
    environment.pop("VIRTUAL_ENV", None)
    with TemporaryDirectory(prefix="expose-distribution-") as directory:
        temporary = Path(directory)
        run(ev, "build", "--backend", "declared", "--dist", str(library_dist), str(root), cwd=temporary, environment=environment)
        wheel, = library_dist.glob("*.whl")
        sdist, = library_dist.glob("*.tar.gz")
        with zipfile.ZipFile(wheel) as archive:
            meta = BytesParser().parsebytes(archive.read(next(x for x in archive.namelist() if x.endswith("/METADATA"))))
            assert meta["Name"] == project["name"] and meta["Version"] == project["version"]
            assert meta["Requires-Python"] == ">=3.11" and not meta.get_all("Requires-Dist")
            assert meta.get_payload(decode=True).decode("utf-8").strip() == (root / project["readme"]).read_text().strip()
        source_env = temporary / "source-env"
        venv.EnvBuilder(with_pip=True).create(source_env)
        source_python = str(source_env / ("Scripts/python.exe" if os.name == "nt" else "bin/python"))
        run(source_python, "-m", "pip", "--isolated", "install", "--index-url", "https://pypi.org/simple/",
            "--no-deps", str(sdist), cwd=temporary, environment=environment)
        run(source_python, "-m", "pip", "check", cwd=temporary, environment=environment)
        run(source_python, "-I", "-c", "import expose_interface; import sys; from pathlib import Path; assert Path(expose_interface.__file__).is_relative_to(Path(sys.prefix))",
            cwd=temporary, environment=environment)
        run(source_python, "-I", "-m", "unittest", "discover", "-s", str(root / "tests"), "-v",
            cwd=temporary, environment=environment)
        source_cli = source_env / ("Scripts/expose-interface.exe" if os.name == "nt" else "bin/expose-interface")
        run(str(source_cli), "--help", cwd=temporary, environment=environment)
        consumer = temporary / "consumer"
        source = consumer / "src" / "fixture_consumer"
        source.mkdir(parents=True)
        (consumer / "pyproject.toml").write_text('''[project]
name = "fixture-consumer"
version = "0.0.0"
requires-python = ">=3.11"
dependencies = ["expose-interface=={version}"]
[project.scripts]
expose-fixture = "fixture_consumer:main"
ef = "fixture_consumer:main"
[build-system]
requires = ["evok-build==0.2.0"]
build-backend = "evok_build.backend"
'''.format(version=project["version"]))
        (source / "__init__.py").write_text('''from expose_interface import CommandError, Interface, flag
app = Interface("fixture", description="Installed consumer interface.")
@app.program(name=None)
def root():
    print("ready")
@app.program
def echo(value: int):
    print(value + 1)
@app.program
def fail():
    raise CommandError("fixture failed")
@app.program
@flag("--color", mtd=lambda: print("color selected"))
def show(value: int, color: bool = False):
    print(value)
main = app.main
''')
        (source / "__main__.py").write_text("from . import main\nmain()\n")
        consumer_dist = temporary / "consumer-dist"
        run(ev, "build", "--backend", "declared", "--dist", str(consumer_dist), str(consumer), cwd=temporary, environment=environment)
        wheel_env = temporary / "wheel-env"
        venv.EnvBuilder(with_pip=True).create(wheel_env)
        binaries = wheel_env / ("Scripts" if os.name == "nt" else "bin")
        python = str(binaries / ("python.exe" if os.name == "nt" else "python"))
        wheels = [*library_dist.glob("*.whl"), *consumer_dist.glob("*.whl")]
        if len(wheels) != 2:
            raise RuntimeError("Expected one library wheel and one consumer wheel.")
        run(python, "-m", "pip", "--isolated", "install", "--no-index", *map(str, wheels), cwd=temporary, environment=environment)
        run(python, "-m", "pip", "check", cwd=temporary, environment=environment)
        run(python, "-I", "-c", "from pathlib import Path; from importlib.metadata import distribution; import expose_interface; import sys; assert not distribution('expose-interface').requires; assert not Path(expose_interface.__file__).is_relative_to(Path(sys.argv[1]))", str(root), cwd=temporary, environment=environment)
        run(python, "-m", "unittest", "discover", "-s", str(root / "tests"), "-v", cwd=temporary, environment=environment)
        for name in ("expose-fixture", "ef"):
            command = str(binaries / (name + ".exe" if os.name == "nt" else name))
            run(command, cwd=temporary, environment=environment, output="ready")
            run(command, "--help", cwd=temporary, environment=environment, output="Installed consumer interface.")
            run(command, "echo", "4", cwd=temporary, environment=environment, output="5")
            failed = run(command, "fail", cwd=temporary, environment=environment, status=1)
            if "Error: fixture failed" not in failed.stderr:
                raise RuntimeError("Expected terminal failure diagnostic.")
            invalid = run(command, "show", "--color", "bad", cwd=temporary, environment=environment, status=2)
            if invalid.stdout or "Traceback" in invalid.stderr:
                raise RuntimeError("Invalid input executed a callback or leaked a traceback.")
        run(python, "-I", "-m", "fixture_consumer", "echo", "6", cwd=temporary, environment=environment, output="7")
        launch = str(binaries / ("expose-interface.exe" if os.name == "nt" else "expose-interface"))
        run(launch, "fixture_consumer:app", "echo", "7", cwd=temporary, environment=environment, output="8")
        if arguments.hidden_moves is not None:
            consumer_environment = dict(environment)
            consumer_environment["PYTHONPATH"] = os.pathsep.join((str(root / "examples"), str(arguments.hidden_moves.resolve() / "src")))
            run(python, "-m", "unittest", "discover", "-s", str(root / "consumer_tests"), "-v", cwd=temporary, environment=consumer_environment)
            run(launch, "hidden_moves_cli:app", "moves", "list", "--json", cwd=temporary, environment=consumer_environment, output="[]")
            print("Installed-wheel Hidden Moves conformance passed.")
        print("Wheel/sdist, installed core tests, consumer aliases, launcher and terminal errors passed.")


if __name__ == "__main__":
    main()
