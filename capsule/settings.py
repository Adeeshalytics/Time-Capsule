import base64
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from capsule.policies import Embedder, open_embedder
from capsule.privacy import Vault
from capsule.signing import Signer


class MissingKeys(Exception):
    pass


@dataclass(frozen=True)
class Keys:
    """The two secrets that must never be stored in the database."""

    vault: Vault
    signer: Signer

    @classmethod
    def load(cls) -> "Keys":
        """Read keys from the environment, or from the key file `capsule init` creates."""
        master, signing = (
            os.environ.get("CAPSULE_MASTER_KEY"),
            os.environ.get("CAPSULE_SIGNING_KEY"),
        )
        if not (master and signing):
            path = key_file()
            if not path.exists():
                raise MissingKeys(
                    "run `capsule init`, or set CAPSULE_MASTER_KEY and CAPSULE_SIGNING_KEY"
                )
            saved = json.loads(path.read_text())
            master, signing = saved["master_key"], saved["signing_key"]
        return cls(
            Vault(base64.b64decode(master, validate=True)),
            Signer(Ed25519PrivateKey.from_private_bytes(base64.b64decode(signing, validate=True))),
        )

    @staticmethod
    def create() -> bool:
        """Create the key file. Returns False, changing nothing, if there already is one."""
        if os.environ.get("CAPSULE_MASTER_KEY") and os.environ.get("CAPSULE_SIGNING_KEY"):
            return False
        path = key_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        content = {
            "master_key": base64.b64encode(Vault.new_master_key()).decode(),
            "signing_key": base64.b64encode(Signer.generate().key.private_bytes_raw()).decode(),
        }
        try:
            descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            return False
        with os.fdopen(descriptor, "w") as file:
            json.dump(content, file)
        return True


def key_file() -> Path:
    return Path(os.environ.get("CAPSULE_KEY_FILE", ".capsule/keys.json"))


def context_file() -> Path:
    return Path(os.environ.get("CAPSULE_CONTEXT", "contexts/fraud.yaml"))


def generated_folder() -> Path:
    return Path(os.environ.get("CAPSULE_GENERATED", "generated"))


def notice_hosts() -> frozenset[str]:
    """Hosts, or `host:port`, that recall notices may be sent to."""
    listed = os.environ.get("CAPSULE_NOTICE_HOSTS", "").split(",")
    return frozenset(host.strip().lower() for host in listed if host.strip())


def screen_folder() -> Path | None:
    """The built review screen, if there is one."""
    folder = Path(os.environ.get("CAPSULE_SCREEN", "review-ui/dist"))
    return folder if (folder / "index.html").exists() else None


def lineage_url() -> str | None:
    return os.environ.get("OPENLINEAGE_URL")


def anchor_days() -> int:
    """How long anchors stay locked. Keep this as long as decisions can be questioned."""
    return int(os.environ.get("CAPSULE_ANCHOR_DAYS", "1"))


def archive_days() -> int:
    """How long original batches stay locked. Changing it only affects batches saved afterwards."""
    return int(os.environ.get("CAPSULE_ARCHIVE_DAYS", "1"))


def embedder() -> Embedder:
    """The model that compares policy text. Its name can be any that fastembed knows."""
    return open_embedder(os.environ.get("CAPSULE_EMBEDDINGS", ""))


def kafka_servers() -> str:
    return os.environ.get("CAPSULE_KAFKA_SERVERS", "127.0.0.1:9094")


def object_client() -> Any:
    import boto3
    from botocore.config import Config

    return boto3.client(
        "s3",
        endpoint_url=os.environ.get("CAPSULE_S3_ENDPOINT", "http://127.0.0.1:8334"),
        aws_access_key_id=os.environ.get("CAPSULE_S3_ACCESS_KEY", "capsule"),
        aws_secret_access_key=os.environ.get("CAPSULE_S3_SECRET_KEY", "capsule-local-only"),
        region_name=os.environ.get("CAPSULE_S3_REGION", "us-east-1"),
        config=Config(s3={"addressing_style": "path"}, retries={"mode": "standard"}),
    )
