"""The command line."""
import logging

import pytest

import quorum.__main__ as cli
from quorum import __version__
from quorum.__main__ import parser


def test_version_flag_prints_the_version(capsys):
    with pytest.raises(SystemExit) as done:
        parser().parse_args(["--version"])
    assert done.value.code == 0
    assert capsys.readouterr().out.strip() == f"Quorum {__version__}"


def test_defaults_keep_the_dashboard_local():
    args = parser().parse_args([])
    assert (args.host, args.port, args.no_browser) == ("127.0.0.1", 8420, False)


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "::1"])
def test_local_hosts_need_no_password(host):
    from quorum.__main__ import refuse_unprotected
    assert refuse_unprotected(host, None) is None


def test_network_hosts_need_a_password():
    from quorum.__main__ import refuse_unprotected
    assert "QUORUM_PASSWORD" in refuse_unprotected("0.0.0.0", None)
    assert "QUORUM_PASSWORD" in refuse_unprotected("192.168.1.10", "")
    assert refuse_unprotected("0.0.0.0", "long-password") is None


def test_request_urls_stay_out_of_the_log(monkeypatch, tmp_path):
    """Telegram puts the bot token in the URL, and httpx logs every URL at INFO."""
    monkeypatch.setattr("sys.argv", ["quorum", "--no-browser", "--data", str(tmp_path)])
    monkeypatch.setattr(cli.uvicorn, "run", lambda *a, **k: None)
    monkeypatch.setattr(logging.getLogger("httpx"), "level", logging.NOTSET)
    cli.main()
    assert logging.getLogger("httpx").level == logging.WARNING
