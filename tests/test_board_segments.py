from pathlib import Path

import pytest

from job_scout.config import ConfigError, load_companies


@pytest.mark.parametrize(
    "board", ["example.ai", "../example", "a..b", "a%2Fb", "a/b", ".", "a?b"]
)
def test_board_segments(board: str, tmp_path: Path) -> None:
    path = tmp_path / "board.toml"
    for provider in ("ashby", "greenhouse"):
        path.write_text(
            f'[company]\nname="Example"\nboard_id="{board}"\nprovider="{provider}"\n'
        )
        if provider == "ashby" and board == "example.ai":
            assert load_companies(path)[0].board_id == board
        else:
            with pytest.raises(ConfigError):
                load_companies(path)


def test_dotted_ashby_feed() -> None:
    import httpx

    from job_scout.config import Company
    from job_scout.providers.ashby import fetch_jobs

    def get(req: httpx.Request) -> httpx.Response:
        assert req.url.path == "/posting-api/job-board/example.ai"
        return httpx.Response(
            200,
            json={
                "jobs": [
                    {
                        "id": "r1",
                        "jobUrl": "https://jobs.ashbyhq.com/example.ai/r1",
                        "isListed": True,
                        "title": "Researcher",
                        "location": "Boise, ID",
                    }
                ]
            },
        )

    with httpx.Client(transport=httpx.MockTransport(get)) as client:
        result = fetch_jobs(Company("Example", "example.ai", "ashby"), client)
    assert result.jobs[0].location == "Boise, ID"
