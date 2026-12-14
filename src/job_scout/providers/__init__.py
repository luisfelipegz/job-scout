"""All adapters accept a company and an HTTP client and return a FetchResult."""

from . import ashby, greenhouse, lever, smartrecruiters
from .common import Provider

PROVIDERS: dict[str, Provider] = {
    "greenhouse": greenhouse.fetch_jobs,
    "lever": lever.fetch_jobs,
    "ashby": ashby.fetch_jobs,
    "smartrecruiters": smartrecruiters.fetch_jobs,
}
