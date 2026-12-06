"""Give in-process tests a valid disposable access key so the start gate passes.

The key is signed by a throwaway test issuer, never Nick's. tests/test_access.py
covers the refusal paths explicitly.
"""
import pytest

from pre_vnc import access

TEST_SEED = bytes(range(32))
TEST_PUBLIC = access.public_key(TEST_SEED).hex()
TEST_KEY = access.issue_key(TEST_SEED, {'v': 1, 'kid': 'testfixture0', 'sub': 'Test',
                                        'iat': 1, 'exp': None})


@pytest.fixture(autouse=True)
def disposable_access_key(monkeypatch):
    monkeypatch.setattr(access, 'ISSUER_PUBLIC_KEY', TEST_PUBLIC)
    monkeypatch.setattr(access, '_fetch', lambda url, timeout: (_ for _ in ()).throw(OSError('offline')))
    monkeypatch.setenv(access.KEY_ENV, TEST_KEY)


@pytest.fixture(autouse=True)
def isolated_vnc_settings(monkeypatch, tmp_path_factory):
    """Never read the real C:\\ProgramData\\UltraVNC settings of the PC running the tests."""
    monkeypatch.setenv("ProgramData", str(tmp_path_factory.mktemp("program-data")))
