"""
Pruebas de los scripts de despliegue (deploy/deploy_job.sh y deploy_window.sh).

No tocan GCP ni Docker: ponen al principio del PATH versiones falsas de gcloud, docker,
date y sleep que anotan como las llamaron. Asi se prueba lo que mas importa y no se puede
ensayar en produccion: que un despliegue malo se detenga a tiempo o se deshaga.
"""

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
BASH = shutil.which("bash")

# En Windows, C:\Windows\System32\bash.exe es WSL: otro sistema, sin estas rutas.
pytestmark = pytest.mark.skipif(
    BASH is None or "system32" in BASH.lower(), reason="requiere bash (en Windows, Git Bash)"
)

IMAGE = "us-east4-docker.pkg.dev/weather-etl-cdmx/weather-etl/weather-etl"

FAKE_GCLOUD = r"""#!/usr/bin/env bash
echo "gcloud $*" >> "$CALLS"
case "$*" in
  *"jobs describe"*"--format=export"*)
    printf 'kind: Job\nmetadata:\n  name: weather-etl\n'
    printf "  namespace: '758425025334'\nspec: definicion-anterior\n" ;;
  *"jobs describe"*)
    if [ -n "${FAKE_DESCRIBE_ERROR:-}" ]; then echo "$FAKE_DESCRIBE_ERROR" >&2; exit 1; fi
    echo "$FAKE_DEPLOYED_IMAGE" ;;
  *"jobs deploy"*) exit "${FAKE_DEPLOY_EXIT:-0}" ;;
  *"jobs execute"*) exit "${FAKE_EXECUTE_EXIT:-0}" ;;
  *"jobs replace"*)
    # Con namespace, gcloud consulta el proyecto, y etl-deployer no tiene ese permiso.
    if grep -q "namespace:" "$4"; then echo "PERMISSION_DENIED" >&2; exit 1; fi
    echo "replace-recibio $(tr '\n' ' ' < "$4")" >> "$CALLS"
    exit "${FAKE_REPLACE_EXIT:-0}" ;;
  *"jobs update"*) exit "${FAKE_UPDATE_EXIT:-0}" ;;
esac
"""

FAKE_DOCKER = r"""#!/usr/bin/env bash
echo "docker $*" >> "$CALLS"
if [ "$1" = run ]; then exit "${FAKE_DRY_RUN_EXIT:-0}"; fi
"""

# Anota el limite de cada comando y lo ejecuta.
FAKE_TIMEOUT = r"""#!/usr/bin/env bash
echo "timeout $*" >> "$CALLS"
shift 2
exec "$@"
"""

FAKE_DATE = '#!/usr/bin/env bash\necho "${FAKE_TIME:-30 00}"\n'
FAKE_SLEEP = '#!/usr/bin/env bash\necho "sleep $*" >> "$CALLS"\n'


class Sandbox:
    """Repositorio git temporal con los scripts reales y comandos externos falsos."""

    def __init__(self, tmp_path: Path):
        self.repo = tmp_path / "repo"
        self.bin = tmp_path / "bin"
        self.calls_file = tmp_path / "calls.log"
        self.bin.mkdir()
        self.calls_file.touch()
        for name, body in {
            "gcloud": FAKE_GCLOUD,
            "docker": FAKE_DOCKER,
            "timeout": FAKE_TIMEOUT,
            "date": FAKE_DATE,
            "sleep": FAKE_SLEEP,
        }.items():
            path = self.bin / name
            path.write_text(body, encoding="utf-8", newline="\n")
            path.chmod(0o755)

        shutil.copytree(REPO / "deploy", self.repo / "deploy")
        shutil.copy(REPO / ".gitignore", self.repo)
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.email", "prueba@example.com")
        self.git("config", "user.name", "Prueba")
        self.git("config", "core.autocrlf", "false")
        self.commit("run_etl.py", "version 1")
        self.first_commit = self.head()

    def git(self, *args: str) -> str:
        result = subprocess.run(
            ["git", *args], cwd=self.repo, check=True, capture_output=True, text=True
        )
        return result.stdout.strip()

    def head(self) -> str:
        return self.git("rev-parse", "--short", "HEAD")

    def commit(self, name: str, content: str) -> None:
        (self.repo / name).write_text(content, encoding="utf-8")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", f"cambia {name}")

    def deploy(self, deployed: str, **fake_env: str) -> subprocess.CompletedProcess:
        env = {
            **os.environ,
            "PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}",
            "CALLS": self.calls_file.as_posix(),
            "OPENWEATHER_API_KEY": "llave-de-prueba",
            "FAKE_DEPLOYED_IMAGE": f"{IMAGE}:{deployed}",
            **fake_env,
        }
        return subprocess.run(
            [BASH, "deploy/deploy_job.sh"], cwd=self.repo, env=env, capture_output=True, text=True
        )

    @property
    def calls(self) -> str:
        return self.calls_file.read_text(encoding="utf-8")


@pytest.fixture
def sandbox(tmp_path):
    return Sandbox(tmp_path)


@pytest.mark.parametrize(
    ("minute", "second", "expected"),
    [
        ("04", "59", 0),
        ("05", "00", 900),
        ("08", "30", 690),  # 08 y 09: bash los leeria como octales invalidos
        ("17", "00", 180),
        ("19", "59", 1),
        ("20", "00", 0),
        ("59", "59", 0),
    ],
)
def test_seconds_until_window(minute, second, expected):
    result = subprocess.run(
        [BASH, "-c", f"source deploy/deploy_window.sh; seconds_until_window {minute} {second}"],
        cwd=REPO,
        capture_output=True,
        text=True,
    )
    assert result.stdout.strip() == str(expected), result.stderr


def test_deploys_and_verifies_new_version(sandbox):
    sandbox.commit("run_etl.py", "version 2")
    result = sandbox.deploy(deployed=sandbox.first_commit)

    assert result.returncode == 0, result.stderr
    steps = ["docker build", "docker run", "docker push", "jobs deploy", "jobs execute"]
    positions = [sandbox.calls.index(step) for step in steps]
    assert positions == sorted(positions)
    assert f"--image={IMAGE}:{sandbox.head()}" in sandbox.calls
    assert "--update-env-vars=ETL_TRIGGER=deploy" in sandbox.calls
    assert "jobs replace" not in sandbox.calls
    assert "llave-de-prueba" not in sandbox.calls + result.stdout + result.stderr


def test_waits_for_safe_window_before_updating(sandbox):
    sandbox.commit("run_etl.py", "version 2")
    result = sandbox.deploy(deployed=sandbox.first_commit, FAKE_TIME="16 00")

    assert result.returncode == 0, result.stderr
    assert sandbox.calls.index("sleep 240") < sandbox.calls.index("jobs deploy")


def test_skips_when_nothing_in_the_image_changed(sandbox):
    sandbox.commit("README.md", "solo documentacion")
    result = sandbox.deploy(deployed=sandbox.first_commit)

    assert result.returncode == 0, result.stderr
    assert "docker" not in sandbox.calls
    assert "jobs deploy" not in sandbox.calls


def test_does_not_replace_a_newer_version(sandbox):
    sandbox.commit("run_etl.py", "version 2")
    newer = sandbox.head()
    sandbox.git("checkout", "-q", sandbox.first_commit)
    result = sandbox.deploy(deployed=newer)

    assert result.returncode == 0, result.stderr
    assert "jobs deploy" not in sandbox.calls


def test_failed_dry_run_stops_before_push(sandbox):
    sandbox.commit("run_etl.py", "version 2")
    result = sandbox.deploy(deployed=sandbox.first_commit, FAKE_DRY_RUN_EXIT="2")

    assert result.returncode != 0
    assert "docker push" not in sandbox.calls
    assert "jobs deploy" not in sandbox.calls


@pytest.mark.parametrize("failure", ["FAKE_DEPLOY_EXIT", "FAKE_EXECUTE_EXIT"])
def test_restores_previous_definition_on_failure(sandbox, failure):
    sandbox.commit("run_etl.py", "version 2")
    result = sandbox.deploy(deployed=sandbox.first_commit, **{failure: "1"})

    assert result.returncode != 0
    assert "name: weather-etl spec: definicion-anterior" in sandbox.calls
    assert "jobs update" not in sandbox.calls
    assert "Version anterior restaurada" in result.stderr


def test_falls_back_to_previous_image_if_replace_fails(sandbox):
    sandbox.commit("run_etl.py", "version 2")
    result = sandbox.deploy(
        deployed=sandbox.first_commit, FAKE_EXECUTE_EXIT="1", FAKE_REPLACE_EXIT="1"
    )

    assert result.returncode != 0
    assert f"jobs update weather-etl --image={IMAGE}:{sandbox.first_commit}" in sandbox.calls
    assert "Version anterior restaurada" not in result.stderr
    assert "solo se restauro la imagen" in result.stderr


def test_says_so_when_nothing_could_be_restored(sandbox):
    sandbox.commit("run_etl.py", "version 2")
    result = sandbox.deploy(
        deployed=sandbox.first_commit,
        FAKE_EXECUTE_EXIT="1",
        FAKE_REPLACE_EXIT="1",
        FAKE_UPDATE_EXIT="1",
    )

    assert result.returncode != 0
    assert "URGENTE" in result.stderr


def test_worst_case_ends_before_the_hourly_run(sandbox):
    # Todo lo que toca el job tiene limite, y la suma cabe entre el cierre de la ventana
    # (minuto 05) y la corrida del minuto 17, aunque cada paso agote su tiempo.
    sandbox.commit("run_etl.py", "version 2")
    sandbox.deploy(deployed=sandbox.first_commit, FAKE_EXECUTE_EXIT="1", FAKE_REPLACE_EXIT="1")

    limits = re.findall(
        r"^timeout --kill-after=(\d+) (\d+) gcloud run jobs (\w+)", sandbox.calls, re.MULTILINE
    )
    assert [step for _, _, step in limits] == ["deploy", "execute", "replace", "update"]
    assert sum(int(kill) + int(limit) for kill, limit, _ in limits) < (17 - 5) * 60


def test_aborts_when_current_job_cannot_be_read(sandbox):
    result = sandbox.deploy(deployed="", FAKE_DESCRIBE_ERROR="PERMISSION_DENIED")

    assert result.returncode != 0
    assert "PERMISSION_DENIED" in result.stderr
    assert "docker" not in sandbox.calls


def test_first_deploy_creates_job_without_restoring(sandbox):
    result = sandbox.deploy(
        deployed="",
        FAKE_DESCRIBE_ERROR="ERROR: Cannot find job [weather-etl].",
        FAKE_EXECUTE_EXIT="1",
    )

    assert result.returncode != 0
    assert "jobs deploy" in sandbox.calls
    assert "jobs replace" not in sandbox.calls


def test_rejects_uncommitted_changes(sandbox):
    (sandbox.repo / "run_etl.py").write_text("sin commit", encoding="utf-8")
    result = sandbox.deploy(deployed=sandbox.first_commit)

    assert result.returncode != 0
    assert sandbox.calls == ""


def test_actions_credentials_do_not_dirty_the_tree(sandbox):
    # google-github-actions/auth deja este archivo en la raiz del repositorio.
    (sandbox.repo / "gha-creds-abc123.json").write_text("{}", encoding="utf-8")
    sandbox.commit("run_etl.py", "version 2")
    result = sandbox.deploy(deployed=sandbox.first_commit)

    assert "gha-creds" not in sandbox.git("ls-files")
    assert result.returncode == 0, result.stderr
    assert "gha-creds-*.json" in (REPO / ".dockerignore").read_text(encoding="utf-8")
