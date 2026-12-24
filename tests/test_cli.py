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


def test_cli(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    config = tmp_path / "config.toml"
    config.write_text(
        '[company]\nname="Example"\nprovider="greenhouse"\nboard_id="example"'
    )
    data = (Path(__file__).parent / "fixtures/greenhouse_jobs.json").read_bytes()
    with patch.object(
        httpx.Client, "get", return_value=httpx.Response(200, content=data)
    ):
        assert main(["--config", str(config)]) == 0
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


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("time.sleep", lambda _: None)


@pytest.mark.parametrize(
    "extra",
    [
        "provider='other'",
        "provider='lever'\nenabled=1",
        "provider='lever'\nunknown=true",
        "provider='greenhouse'",
    ],
)
def test_invalid_later_board(extra: str, tmp_path: Path) -> None:
    config = tmp_path / "boards.toml"
    config.write_text(
        EXAMPLE.read_text()
        + f"\n[[companies]]\nname='Bad'\nboard_id='examplecapital'\n{extra}\n"
    )
    with patch("httpx.Client") as client, pytest.raises(SystemExit):
        main(["--config", str(config)])
    client.assert_not_called()


def test_disabled(tmp_path: Path) -> None:
    config = tmp_path / "boards.toml"
    config.write_text(EXAMPLE.read_text().replace("enabled = true", "enabled = false"))
    with patch.object(
        httpx.Client,
        "get",
        side_effect=[
            httpx.Response(200, json={"jobs": []}),
            httpx.Response(200, json=[]),
        ],
    ) as get:
        assert main(["--config", str(config)]) == 0
        assert get.call_count == 2


@pytest.mark.parametrize(
    "middle",
    [httpx.Response(403), RuntimeError("private"), httpx.Response(200, json=[{}])],
)
def test_mixed(middle: object, capsys: pytest.CaptureFixture[str]) -> None:
    data = (Path(__file__).parent / "fixtures/greenhouse_jobs.json").read_bytes()
    ashby = {
        "jobs": [
            {
                "id": "a",
                "title": "Scientist",
                "isListed": True,
                "jobUrl": "https://example.org/a",
            }
        ]
    }
    with patch.object(
        httpx.Client,
        "get",
        side_effect=[
            httpx.Response(200, content=data),
            middle,
            httpx.Response(200, json=ashby),
        ],
    ):
        assert main(["--config", str(EXAMPLE)]) == 1
    output = capsys.readouterr()
    assert "Research Engineer" in output.out and "Scientist" in output.out
    assert "Boards 3 | incomplete 1 | postings 2" in output.out
    assert "private" not in output.err


def test_three_providers_success(capsys: pytest.CaptureFixture[str]) -> None:
    greenhouse = (Path(__file__).parent / "fixtures/greenhouse_jobs.json").read_bytes()
    lever = [{"id": "l", "text": "Engineer", "hostedUrl": "https://example.org/l"}]
    ashby = {
        "jobs": [
            {
                "id": "a",
                "title": "Scientist",
                "isListed": True,
                "jobUrl": "https://example.org/a",
            }
        ]
    }
    with patch.object(
        httpx.Client,
        "get",
        side_effect=[
            httpx.Response(200, content=greenhouse),
            httpx.Response(200, json=lever),
            httpx.Response(200, json=ashby),
        ],
    ):
        assert main(["--config", str(EXAMPLE)]) == 0
    output = capsys.readouterr().out
    assert "Boards 3 | incomplete 0 | postings 3" in output
    assert "Example Robotics (lever)" in output


@pytest.mark.parametrize(
    "args",
    [
        [],
        ["auth"],
        ["status"],
        ["reconcile"],
        ["reconcile", "--save-local"],
        ["sync"],
        ["sync", "--dry-run"],
        ["--help"],
    ],
)
def test_retired_sheets_group(
    args: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    with (
        patch.dict("sys.modules", {"job_scout.sheets.cli": None}),
        patch("sqlite3.connect") as connect,
        patch("httpx.Client") as client,
        pytest.raises(SystemExit) as error,
    ):
        main(["sheets", *args])
    assert error.value.code == 2
    assert "Unsupported command 'sheets'" in capsys.readouterr().err
    client.assert_not_called()
    connect.assert_not_called()


def test_local_commands_help(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as result:
        main(["--help"])
    assert result.value.code == 0
    help_text = capsys.readouterr().out
    assert "sheets" not in help_text.lower()
    assert "daily, history, track, registry" in " ".join(help_text.split())
