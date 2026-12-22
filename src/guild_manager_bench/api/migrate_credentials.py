"""Linux API 凭证迁移。默认仅列出状态，不访问旧凭证库。"""

from __future__ import annotations

import argparse
import getpass
import sys
import warnings
from contextlib import closing
from pathlib import Path

from guild_manager_bench.api.api_profiles import ApiProfiles, CredentialError


def check_keyring() -> None:
    # Secret Service 的 get_password 会自动唤起解锁窗口，在 SSH 中可能无限等待。
    import keyring
    from keyring.backends.SecretService import Keyring

    backend = keyring.get_keyring()
    if isinstance(backend, Keyring):
        import secretstorage
        from secretstorage.exceptions import SecretStorageException

        try:
            with closing(secretstorage.dbus_init()) as bus:
                path = getattr(
                    backend, "preferred_collection", "/org/freedesktop/secrets/aliases/default"
                )
                if secretstorage.Collection(bus, path).is_locked():
                    raise CredentialError(
                        "旧凭证库已锁定。请解锁后重试，或使用 --prompt 补录原密钥"
                    )
        except SecretStorageException:
            raise CredentialError("无法访问旧凭证库，请使用 --prompt 补录原密钥") from None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path("runs/.workbench"))
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--from-keyring", action="store_true", help="从已解锁的旧凭证库复制密钥")
    mode.add_argument("--prompt", action="store_true", help="在终端隐藏输入原密钥，回车跳过")
    args = parser.parse_args(argv)
    if sys.platform != "linux":
        parser.error("此迁移仅适用于 Linux")
    store = ApiProfiles(args.root)
    pending = [p for p in store.list() if p.get("credential_missing")]
    print(f"缺少密文的配置：{len(pending)} 份")
    if not pending:
        return 0
    if not (args.from_keyring or args.prompt):
        for profile in pending:
            print(f"  {profile['name']!r}  {profile['base_url']!r}")
        return 0
    if args.from_keyring:
        try:
            check_keyring()
        except CredentialError as exc:
            print(str(exc), file=sys.stderr)
            return 1
    completed = 0
    for profile in pending:
        name = repr(profile["name"])
        try:
            secret = None
            if args.prompt:
                with warnings.catch_warnings():
                    warnings.simplefilter("error", getpass.GetPassWarning)
                    secret = getpass.getpass(
                        f"{name} {profile['base_url']!r} 原 API Key（回车跳过）："
                    )
                if not secret:
                    continue
            store.restore_credential(profile["id"], secret)
            completed += 1
            print(f"{name} 已迁移")
        except CredentialError as exc:
            print(f"{name}：{exc}", file=sys.stderr)
        except (getpass.GetPassWarning, EOFError, KeyboardInterrupt):
            print("已停止输入。请使用支持隐藏输入的交互终端运行。", file=sys.stderr)
            break
        except OSError:
            print("无法写入凭证，请检查权限、磁盘空间或稍后重试。", file=sys.stderr)
            break
    print(f"已迁移 {completed} 份，剩余 {len(pending) - completed} 份")
    return int(completed != len(pending))


if __name__ == "__main__":
    raise SystemExit(main())
