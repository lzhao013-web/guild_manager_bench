"""工作台凭证存储。Linux 使用绑定主机和用户的 systemd 凭证。"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Protocol


class CredentialError(RuntimeError):
    pass


class Vault(Protocol):
    def get(self, reference: str) -> str: ...
    def set(self, reference: str, secret: str) -> None: ...
    def delete(self, reference: str) -> None: ...


class SystemdVault:
    def __init__(self, root: Path) -> None:
        self.directory = root / "credentials"

    def _path(self, reference: str) -> Path:
        if not re.fullmatch(r"[0-9a-f]{32}", reference):
            raise CredentialError("API 凭证引用无效")
        path = self.directory / f"{reference}.cred"
        if self.directory.is_symlink() or path.is_symlink():
            raise CredentialError("凭证目录和凭证文件不能使用符号链接")
        return path

    def contains(self, reference: str) -> bool:
        return self._path(reference).is_file()

    @staticmethod
    def _run(reference: str, data: bytes, *, encrypt: bool) -> bytes:
        # --name 将密文绑定到凭证引用。明文只通过管道传递，不使用参数、环境变量或临时文件。
        operation = (
            ["--with-key=host", "encrypt"]
            if encrypt
            else ["--refuse-null", "--newline=no", "decrypt"]
        )
        try:
            result = subprocess.run(
                [
                    "systemd-creds",
                    "--user",
                    "--no-ask-password",
                    f"--name=gmb-api-{reference}",
                    *operation,
                    "-",
                    "-",
                ],
                input=data,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                check=True,
                timeout=10,
            )
        except (OSError, subprocess.SubprocessError):
            raise CredentialError(
                "无法处理加密凭证，请检查 systemd-creds 版本（要求 259 及以上）、主机、用户和密文是否正确"
            ) from None
        if not result.stdout:
            raise CredentialError("systemd-creds 返回的凭证为空")
        return result.stdout

    def get(self, reference: str) -> str:
        try:
            encrypted = self._path(reference).read_bytes()
        except FileNotFoundError:
            raise CredentialError("缺少加密凭证，请迁移旧密钥或重新填写 API Key") from None
        except OSError:
            raise CredentialError("无法读取加密凭证，请检查凭证目录权限") from None
        try:
            return self._run(reference, encrypted, encrypt=False).decode("utf-8")
        except UnicodeDecodeError:
            raise CredentialError("加密凭证内容无效，请重新填写 API Key") from None

    def set(self, reference: str, secret: str) -> None:
        path = self._path(reference)
        plain = secret.encode("utf-8")
        encrypted = self._run(reference, plain, encrypt=True)
        # 验证当前服务用户确实能解密，再让读者看到新文件。
        if self._run(reference, encrypted, encrypt=False) != plain:
            raise CredentialError("加密凭证回读校验失败，未保存")
        self.directory.mkdir(mode=0o700, exist_ok=True)
        with NamedTemporaryFile(dir=self.directory, delete=False) as stream:
            temporary = Path(stream.name)
            try:
                stream.write(encrypted)
                stream.flush()
                os.fsync(stream.fileno())
                temporary.replace(path)
            finally:
                temporary.unlink(missing_ok=True)

    def delete(self, reference: str) -> None:
        self._path(reference).unlink(missing_ok=True)


class SystemVault:
    service = "guild-manager-bench/api-profiles"

    def get(self, reference: str) -> str:
        import keyring
        from keyring.errors import KeyringError

        try:
            secret = keyring.get_password(self.service, reference)
        except KeyringError as exc:
            raise CredentialError("无法访问系统凭证库，请使用保存配置时的系统用户") from exc
        if not secret:
            raise CredentialError("系统凭证库中的密钥不存在或为空，请重新填写并保存")
        return secret

    def set(self, reference: str, secret: str) -> None:
        import keyring
        from keyring.errors import KeyringError

        try:
            keyring.set_password(self.service, reference, secret)
        except KeyringError as exc:
            raise CredentialError(
                "无法保存到系统凭证库，请配置可用的 keyring 后端。不会退回明文保存"
            ) from exc

    def delete(self, reference: str) -> None:
        import keyring
        from keyring.errors import KeyringError, PasswordDeleteError

        try:
            try:
                keyring.delete_password(self.service, reference)
            except PasswordDeleteError:
                # 用户可能已经在系统凭证管理器中删除了旧凭证。
                # 仅在确认不存在时视为清理完成，其它失败仍然报错。
                if keyring.get_password(self.service, reference) is not None:
                    raise
        except KeyringError as exc:
            raise CredentialError("无法删除系统凭证，请检查系统凭证库") from exc
