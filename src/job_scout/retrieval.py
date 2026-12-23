"""One in-flight board per provider. No database access in network threads."""

import time
from collections import defaultdict, deque
from collections.abc import Iterator
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from pathlib import Path

import httpx

from job_scout.config import Company
from job_scout.models import FetchResult
from job_scout.providers import PROVIDERS
from job_scout.providers.common import DailyClient, failure

INTERVAL = {
    "recruitee": 1.0,
    "workable": 1.0,
    "greenhouse": 1.0,
    "ashby": 1.0,
    "lever": 1.5,
    "smartrecruiters": 0.65,
}


class Pacer:
    def __init__(self, interval: float):
        self.interval = interval
        self.ready = 0.0
        self.deferred = False

    def before(self, request: httpx.Request) -> None:
        if self.deferred:
            raise httpx.RequestError("Provider cooldown")
        delay = self.ready - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        self.ready = time.monotonic() + self.interval

    def after(self, response: httpx.Response) -> None:
        if response.status_code in (429, 503):
            value = response.headers.get("Retry-After", "1")
            if (
                not value.isascii()
                or not value.isdigit()
                or len(value) > 2
                or int(value) > 10
            ):
                self.deferred = True
            else:
                self.ready = max(self.ready, time.monotonic() + int(value))


def fetch(company: Company, pacer: Pacer) -> FetchResult:
    if pacer.deferred:
        return failure("Provider cooldown. Retry deferred.")
    try:
        with DailyClient(
            event_hooks={"request": [pacer.before], "response": [pacer.after]}
        ) as client:
            if company.focused:
                client.cache = Path("private/wide/http")
                client.cache.mkdir(mode=0o700, exist_ok=True, parents=True)
            result = PROVIDERS[company.provider](company, client)
            if client.cache:
                with client.cache.with_suffix(".tsv").open("a") as f:
                    print(
                        int(time.time()),
                        company.provider,
                        company.board_id,
                        client.transferred,
                        result.status,
                        result.received_count,
                        sep="\t",
                        file=f,
                    )
            return result
    except Exception as exc:  # noqa: BLE001 - isolate each remote feed
        return failure(f"Provider failure ({type(exc).__name__})")


def retrieve(companies: list[Company]) -> Iterator[tuple[Company, FetchResult]]:
    queues: dict[str, deque[Company]] = defaultdict(deque)
    for company in companies:
        queues[company.provider].append(company)
    clocks = {key: Pacer(INTERVAL[key]) for key in queues}
    with ThreadPoolExecutor(max_workers=len(PROVIDERS)) as pool:
        pending = {
            pool.submit(board, q.popleft(), clocks[key]): key
            for key, q in queues.items()
        }
        while pending:
            done, _ = wait(pending, return_when=FIRST_COMPLETED)
            for future in done:
                key = pending.pop(future)
                company, result = future.result()
                if queues[key]:
                    pending[pool.submit(board, queues[key].popleft(), clocks[key])] = (
                        key
                    )
                yield company, result


def board(company: Company, pacer: Pacer) -> tuple[Company, FetchResult]:
    return company, fetch(company, pacer)
