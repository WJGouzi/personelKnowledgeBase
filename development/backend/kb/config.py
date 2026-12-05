import os
import re
import subprocess
from pathlib import Path

from cryptography.fernet import Fernet
from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

NAS_CANONICAL_MOUNT = Path("/Volumes/wangjun_dataHouse")


def locate_nas_mount(mounts=None):
    """Find the one mounted instance of the configured SMB share on macOS."""
    if mounts is None:
        try:
            mounts = subprocess.check_output(["/sbin/mount"], text=True, timeout=5)
        except (OSError, subprocess.SubprocessError):
            return NAS_CANONICAL_MOUNT
    candidates = []
    for line in mounts.splitlines():
        match = re.fullmatch(r"(.+) on (/Volumes/wangjun_dataHouse(?:-\d+)?) \(smbfs,.*", line)
        if match and match.group(1).rsplit("/", 1)[-1] == "wangjun_dataHouse":
            candidates.append(Path(match.group(2)))
    if NAS_CANONICAL_MOUNT in candidates:
        return NAS_CANONICAL_MOUNT
    return candidates[0] if len(candidates) == 1 else NAS_CANONICAL_MOUNT


NAS_MOUNT = locate_nas_mount()
NAS_ROOT = NAS_MOUNT / "knowledgeBase"
PROJECT_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="KB_", env_file=PROJECT_ROOT / ".env", extra="ignore"
    )
    database_url: str = "postgresql+psycopg://root@127.0.0.1:5432/knowledgebase"
    runtime_dir: Path = Path.home() / "Library/Application Support/KnowledgeBase"
    frontend_origin: str = "http://127.0.0.1:5173"
    access_token: str = ""
    max_upload_bytes: int = 100 * 1024 * 1024
    start_worker: bool = True
    feishu_app_id: str = ""
    feishu_app_secret: SecretStr = SecretStr("")

    def cipher(self) -> Fernet:
        self.runtime_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        key_path = self.runtime_dir / "master.key"
        try:
            descriptor = os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            pass
        else:
            with os.fdopen(descriptor, "wb") as output:
                output.write(Fernet.generate_key())
        return Fernet(key_path.read_bytes())
