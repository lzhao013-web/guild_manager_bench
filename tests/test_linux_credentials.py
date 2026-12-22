import json
import os
import stat
import subprocess
import sys

import pytest
from test_api_profiles import MemoryVault

from guild_manager_bench.api.api_profiles import (
    ApiProfiles,
    CredentialError,
    ProfileWrite,
    SystemVault,
)
from guild_manager_bench.api.workbench_lock import FileLease

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux 工作台凭证")


def profile(key=None, name="测试 API"):
    return ProfileWrite(name=name, base_url="https://example.test/v1", api_key=key)


@pytest.fixture
def creds(monkeypatch):
    # 只模拟 systemd 服务。测试不依赖宿主机拥有主机密钥或用户会话。
    ciphertexts = {}

    def run(args, *, input, **kwargs):
        assert args[0].endswith("systemd-creds")
        assert "--user" in args and "--no-ask-password" in args
        assert args[-2:] == ["-", "-"]
        assert "private-token" not in str(args) and "private-token" not in str(kwargs)
        assert kwargs["timeout"] > 0
        name = next(a for a in args if a.startswith("--name="))
        if args[-3] == "encrypt":
            assert "--with-key=host" in args
            blob = os.urandom(32)
            ciphertexts[name, blob] = input
            return subprocess.CompletedProcess(args, 0, stdout=blob)
        assert "--refuse-null" in args and "--newline=no" in args
        if (name, input) not in ciphertexts:
            raise subprocess.CalledProcessError(1, args, stderr=b"private-token")
        return subprocess.CompletedProcess(args, 0, stdout=ciphertexts[name, input])

    monkeypatch.setattr(subprocess, "run", run)
    return ciphertexts


def test_default_linux_vault_persists_isolated_secrets_and_removes_superseded_files(
    tmp_path, creds
):
    store = ApiProfiles(tmp_path)
    a = store.save(profile("private-token"))
    b = store.save(profile("second-key"))
    directory = tmp_path / "credentials"
    files = list(directory.glob("*.cred"))
    assert len(files) == 2
    assert stat.S_IMODE(directory.stat().st_mode) == 0o700
    assert all(stat.S_IMODE(p.stat().st_mode) == 0o600 for p in files)
    assert all(b"private-token" not in p.read_bytes() for p in [store.path, *files])
    assert "private-token" not in json.dumps(store.list())
    assert ApiProfiles(tmp_path).resolve(a["id"])["api_key"] == "private-token"
    store.save(profile("replacement"), a["id"])
    assert store.resolve(a["id"])["api_key"] == "replacement"
    assert len(list(directory.iterdir())) == 2
    store.delete(b["id"])
    store.save(ProfileWrite(name="清空", clear_api_key=True), a["id"])
    assert not list(directory.iterdir())


def test_swapped_or_missing_ciphertext_never_uses_environment_or_keyring(
    tmp_path, creds, monkeypatch
):
    store = ApiProfiles(tmp_path)
    first = store.save(profile("private-token"))
    store.save(profile("other-key"))
    monkeypatch.setenv("OPENAI_API_KEY", "environment-secret")
    monkeypatch.setattr(SystemVault, "get", lambda *_: pytest.fail("不能回退到旧凭证库"))
    a, b = (tmp_path / "credentials").iterdir()
    one, two = a.read_bytes(), b.read_bytes()
    a.write_bytes(two)
    b.write_bytes(one)
    with pytest.raises(CredentialError) as failure:
        store.resolve(first["id"])
    assert "private-token" not in str(failure.value)
    a.unlink()
    b.unlink()
    with pytest.raises(CredentialError, match="迁移"):
        store.resolve(first["id"])
    assert store.list()[0]["credential_missing"] is True
    store.save(profile("replacement"), first["id"])
    assert store.resolve(first["id"])["api_key"] == "replacement"


def test_systemd_failure_does_not_replace_old_profile_or_publish_unreadable_key(
    tmp_path, creds, monkeypatch
):
    store = ApiProfiles(tmp_path)
    saved = store.save(profile("private-token"))
    before = store.path.read_bytes()
    with monkeypatch.context() as m:
        real_run = subprocess.run

        def broken_read(args, **kwargs):
            if "decrypt" in args:
                raise subprocess.TimeoutExpired(args, 10, output=b"private-token")
            return real_run(args, **kwargs)

        m.setattr(subprocess, "run", broken_read)
        with pytest.raises(CredentialError, match="systemd-creds") as failure:
            store.save(profile("new-key"), saved["id"])
        assert "private-token" not in str(failure.value)
    assert store.path.read_bytes() == before
    assert len(list((tmp_path / "credentials").iterdir())) == 1
    assert store.resolve(saved["id"])["api_key"] == "private-token"


def test_migration_is_explicit_resumable_and_does_not_rewrite_profiles(
    tmp_path, creds, monkeypatch, capsys
):
    from guild_manager_bench.api.migrate_credentials import main

    old = MemoryVault()
    legacy = ApiProfiles(tmp_path, old)
    a = legacy.save(profile("private-token"))
    b = legacy.save(profile("second-key", "第二个"))
    legacy.save(profile())
    before = legacy.path.read_bytes()
    store = ApiProfiles(tmp_path)
    args = ["--root", str(tmp_path)]
    assert main(args) == 0
    assert not creds
    with monkeypatch.context() as m:
        m.setattr("getpass.getpass", lambda _: next(answers))
        answers = iter(["private-token", "incorrect"])
        assert main([*args, "--prompt"]) != 0
    assert store.resolve(a["id"])["api_key"] == "private-token"
    assert store.list()[1]["credential_missing"]
    with FileLease(tmp_path / "api_profiles.lock"), pytest.raises(OSError):
        store.restore_credential(b["id"], "second-key")
    monkeypatch.setattr(SystemVault, "get", lambda self, ref: old.get(ref))
    monkeypatch.setattr("guild_manager_bench.api.migrate_credentials.check_keyring", lambda: None)
    assert main([*args, "--from-keyring"]) == 0
    assert store.resolve(b["id"])["api_key"] == "second-key"
    assert main([*args, "--prompt"]) == 0
    assert store.path.read_bytes() == before
    assert len(old.values) == len(creds) == 2
    captured = capsys.readouterr()
    for value in ("private-token", "second-key", "incorrect", *old.values.keys()):
        assert value not in captured.out + captured.err


def test_locked_keyring_or_no_tty_never_prompts_on_desktop_or_accepts_visible_input(
    tmp_path, creds, monkeypatch
):
    import getpass
    from unittest.mock import Mock

    import keyring
    import secretstorage
    from keyring.backends.SecretService import Keyring

    from guild_manager_bench.api.migrate_credentials import main

    legacy = ApiProfiles(tmp_path, MemoryVault())
    legacy.save(profile("private-token"))
    args = ["--root", str(tmp_path)]
    monkeypatch.setattr(keyring, "get_keyring", Keyring)
    monkeypatch.setattr(secretstorage, "dbus_init", Mock)
    collection = Mock()
    collection.is_locked.return_value = True
    monkeypatch.setattr(secretstorage, "Collection", lambda *_: collection)
    monkeypatch.setattr(SystemVault, "get", lambda *_: pytest.fail("不能触发解锁窗口"))
    assert main([*args, "--from-keyring"]) == 1

    def no_tty(_):
        import warnings

        warnings.warn("cannot hide input", getpass.GetPassWarning, stacklevel=2)
        pytest.fail("不能回退到可见输入")

    monkeypatch.setattr(getpass, "getpass", no_tty)
    assert main([*args, "--prompt"]) == 1
    assert not creds


def test_invalid_reference_cannot_escape_directory(tmp_path, creds):
    outside = tmp_path / "victim.cred"
    outside.write_bytes(b"keep")
    with pytest.raises(CredentialError):
        ApiProfiles(tmp_path).vault.delete("../victim")
    assert outside.read_bytes() == b"keep"
