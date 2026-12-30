"""Dépôt puis relecture contre un vrai MinIO démarré avec storage/compose.yaml.

Test opt-in : il ne s'exécute que si T05_MINIO_INTEGRATION=1. Il lit les
identifiants dans le .env local de la racine (non commité), démarre un projet
Compose isolé sur d'autres ports, puis supprime conteneurs et volume à la fin,
même en cas d'échec.
"""

import hashlib
import os
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import SkipTest, TestCase, main

from dotenv import dotenv_values
from minio import Minio


STORAGE = Path(__file__).resolve().parent
ROOT = STORAGE.parent
ENV_FILE = Path(os.getenv("T05_ENV_FILE", ROOT / ".env"))
PROJECT = f"t05-integration-{os.getpid()}"
API_PORT = os.getenv("T05_TEST_API_PORT", "19000")
CONSOLE_PORT = os.getenv("T05_TEST_CONSOLE_PORT", "19001")
CONTENT = b"customer_id,montant\nSYN-0001,12.50\nSYN-0002,7.00\n"


def compose(*args, check=True):
    command = [
        "docker", "compose", "-p", PROJECT, "--env-file", str(ENV_FILE),
        "-f", str(STORAGE / "compose.yaml"), *args,
    ]
    print("$", " ".join(command[4:]), file=sys.stderr, flush=True)
    result = subprocess.run(command, env=compose_env(), capture_output=True, text=True)
    if check and result.returncode != 0:
        raise AssertionError(f"{' '.join(args)} a échoué :\n{result.stdout}{result.stderr}")
    return result


def init_buckets():
    # Au premier plan : « compose wait » échoue quand minio-init a déjà terminé.
    compose("run", "--rm", "minio-init")


def compose_env():
    return {**os.environ, "MINIO_API_PORT": API_PORT, "MINIO_CONSOLE_PORT": CONSOLE_PORT}


def transfer(*args):
    env = {**os.environ, "MINIO_ENDPOINT": f"http://127.0.0.1:{API_PORT}"}
    result = subprocess.run(
        [sys.executable, str(STORAGE / "transfer.py"), *args],
        env=env, capture_output=True, text=True, cwd=ROOT,
    )
    if result.returncode != 0:
        raise AssertionError(f"transfer.py {args[0]} a échoué :\n{result.stdout}{result.stderr}")
    return result.stdout.strip()


class MinioIntegrationTest(TestCase):
    @classmethod
    def setUpClass(cls):
        if os.getenv("T05_MINIO_INTEGRATION") != "1":
            raise SkipTest("Définir T05_MINIO_INTEGRATION=1 pour démarrer MinIO.")
        if shutil.which("docker") is None:
            raise SkipTest("Docker est introuvable.")
        if not ENV_FILE.is_file():
            raise SkipTest(f"{ENV_FILE} est absent : le créer à partir de .env.example.")
        cls.settings = dotenv_values(ENV_FILE, encoding="utf-8-sig")
        # Appelé même si setUpClass échoue après ce point.
        cls.addClassCleanup(compose, "down", "--volumes", "--remove-orphans", check=False)
        compose("up", "--detach", "--build", "--wait", "minio")
        init_buckets()

    def client(self):
        return Minio(
            f"127.0.0.1:{API_PORT}",
            self.settings["MINIO_ACCESS_KEY"],
            self.settings["MINIO_SECRET_KEY"],
            secure=False,
        )

    def test_put_get_sha256_provenance_and_restart(self):
        digest = hashlib.sha256(CONTENT).hexdigest()
        with TemporaryDirectory() as directory:
            source = Path(directory) / "exemple.csv"
            source.write_bytes(CONTENT)

            uri = transfer("put", "bronze", "telco", "essai-01", "synthetic", "original", str(source))
            key = f"telco/essai-01/synthetic/original/{digest}/exemple.csv"
            self.assertEqual(uri, f"s3://bronze/{key}")

            # Un second dépôt identique est idempotent.
            self.assertEqual(transfer("put", "bronze", "telco", "essai-01", "synthetic", "original",
                                      str(source)), uri)

            client = self.client()
            stat = client.stat_object("bronze", key)
            self.assertEqual(stat.size, len(CONTENT))
            provenance = {
                name: stat.metadata.get(f"x-amz-meta-{name}")
                for name in ("sha256", "source", "batch", "origin", "role")
            }
            self.assertEqual(provenance, {
                "sha256": digest, "source": "telco", "batch": "essai-01",
                "origin": "synthetic", "role": "original",
            })
            self.assertEqual(len(list(client.list_objects("bronze", recursive=True))), 1)

            copy = Path(directory) / "exemple-relu.csv"
            transfer("get", "bronze", key, str(copy))
            self.assertEqual(copy.read_bytes(), CONTENT)
            self.assertEqual(hashlib.sha256(copy.read_bytes()).hexdigest(), digest)

            # Redémarrage : le volume persiste et minio-init doit pouvoir être rejoué.
            compose("down")
            compose("up", "--detach", "--wait", "minio")
            init_buckets()
            again = Path(directory) / "exemple-relu-2.csv"
            transfer("get", "bronze", key, str(again))
            self.assertEqual(again.read_bytes(), CONTENT)


if __name__ == "__main__":
    main()
