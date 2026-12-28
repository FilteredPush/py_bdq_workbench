import pytest

from bdq_workbench import __version__
from bdq_workbench.cli import main


def test_library_is_available_through_its_public_api():
    from bdq_qc.ffdq import discover

    assert len(discover()) > 0


def test_version_option(capsys):
    with pytest.raises(SystemExit) as stop:
        main(["--version"])
    assert stop.value.code == 0
    assert __version__ in capsys.readouterr().out
