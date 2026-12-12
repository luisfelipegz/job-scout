from pathlib import Path
from unittest.mock import patch

import httpx
import pytest

from job_scout.__main__ import main

EXAMPLE = Path(__file__).parents[1] / "examples/config.example.toml"


@pytest.mark.parametrize(
    "data",
    [
        "[bad",
        "",
        "[company]\nprovider='lever'",
        '[company]\nprovider="greenhouse"\nname="private"\nboard_id="../bad"',
    ],
)
def test_invalid_config(
    data: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "config.toml"
    path.write_text(data)
    with patch("httpx.Client") as client, pytest.raises(SystemExit) as error:
        main(["--config", str(path)])
    assert error.value.code == 2
    client.assert_not_called()
    assert "private" not in capsys.readouterr().err


def test_cli(capsys: pytest.CaptureFixture[str]) -> None:
    data = (Path(__file__).parent / "fixtures/greenhouse_jobs.json").read_bytes()
    with patch.object(
        httpx.Client, "get", return_value=httpx.Response(200, content=data)
    ):
        assert main(["--config", str(EXAMPLE)]) == 0
    output = capsys.readouterr().out
    assert "Research Engineer | Chicago" in output
    assert "complete | received 1 | valid 1 | invalid 0" in output


def test_failed_board(capsys: pytest.CaptureFixture[str]) -> None:
    with patch.object(
        httpx.Client, "get", return_value=httpx.Response(403, text="private")
    ):
        assert main(["--config", str(EXAMPLE)]) == 1
    output = capsys.readouterr()
    assert "failed" in output.out and "private" not in output.err
