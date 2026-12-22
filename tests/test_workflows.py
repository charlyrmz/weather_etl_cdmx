"""
Pruebas de los workflows de GitHub Actions: que los secretos no queden expuestos.

Un secreto del repositorio lo puede leer cualquier workflow de cualquier rama. Uno de un
environment limitado a main, solo los jobs que corren en main y declaran ese environment.
"""

import re
from pathlib import Path

WORKFLOWS = Path(__file__).resolve().parent.parent / ".github" / "workflows"


def _workflows() -> dict[str, str]:
    """Texto de cada workflow, sin las lineas de comentario."""
    return {
        path.name: re.sub(r"^\s*#.*\n", "", path.read_text(encoding="utf-8"), flags=re.MULTILINE)
        for path in WORKFLOWS.glob("*.y*ml")
    }


def _jobs(text: str) -> dict[str, str]:
    """Separa los jobs por su sangria de dos espacios, sin depender de PyYAML."""
    _, _, body = text.partition("\njobs:\n")
    parts = re.split(r"^  ([\w-]+):\s*\n", body, flags=re.MULTILINE)
    return dict(zip(parts[1::2], parts[2::2], strict=True))


def test_database_url_is_not_a_github_secret():
    # La conexion a la base vive solo en Secret Manager, que la entrega al Cloud Run Job.
    for name, text in _workflows().items():
        assert "secrets.DATABASE_URL" not in text, name


def test_jobs_with_secrets_use_the_production_environment():
    with_secrets = set()
    for name, text in _workflows().items():
        jobs = _jobs(text)
        # Un secreto fuera de los jobs (env global) llegaria a todos, tambien en un PR.
        assert text.count("secrets.") == sum(job.count("secrets.") for job in jobs.values()), name
        for job, body in jobs.items():
            if "secrets." in body:
                with_secrets.add((name, job))
                assert re.search(r"^    environment: produccion$", body, re.MULTILINE), (name, job)

    # Si esta lista crece, revisa que el job nuevo de verdad necesite un secreto.
    assert with_secrets == {("ci.yml", "deploy")}
