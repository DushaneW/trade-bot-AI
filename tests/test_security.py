"""The key that decrypts the saved API keys."""
import os
import stat

import pytest

from quorum.security import Vault


def test_secrets_survive_a_restart(tmp_path):
    token = Vault(tmp_path).seal({"api_key": "abc"})
    assert "abc" not in token
    assert Vault(tmp_path).open(token) == {"api_key": "abc"}


@pytest.mark.skipif(os.name == "nt", reason="Windows has no group and other permission bits")
def test_only_the_owner_can_read_the_key(tmp_path):
    Vault(tmp_path)
    key_file = tmp_path / "secret.key"
    assert stat.S_IMODE(key_file.stat().st_mode) == 0o600
    key_file.chmod(0o644)
    Vault(tmp_path)
    assert stat.S_IMODE(key_file.stat().st_mode) == 0o600
