"""All adapters accept a company and an HTTP client and return a FetchResult."""

from . import ashby, greenhouse, lever, recruitee, smartrecruiters, workable
from .common import Provider

PROVIDERS: dict[str, Provider] = {
    "greenhouse": greenhouse.fetch_jobs,
    "lever": lever.fetch_jobs,
    "recruitee": recruitee.fetch_jobs,
    "workable": workable.fetch_jobs,
    "ashby": ashby.fetch_jobs,
    "smartrecruiters": smartrecruiters.fetch_jobs,
}
