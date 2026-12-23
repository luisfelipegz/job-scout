"""Additive daily registry. Original jobs, scans and tracking remain authoritative."""

import sqlite3
from urllib.parse import urlsplit

from job_scout.config import Company
from job_scout.models import JobPosting

SCHEMA = """
CREATE TABLE IF NOT EXISTS employers(
    id INTEGER PRIMARY KEY, official_name TEXT UNIQUE COLLATE NOCASE NOT NULL);
CREATE TABLE IF NOT EXISTS aliases(
    name TEXT PRIMARY KEY COLLATE NOCASE, employer INTEGER NOT NULL REFERENCES employers);
CREATE TABLE IF NOT EXISTS sources(
    source TEXT, board TEXT, employer INTEGER NOT NULL REFERENCES employers,
    careers_url TEXT, verified_at TEXT, mechanism TEXT DEFAULT 'public_board',
    status TEXT DEFAULT 'active', access TEXT DEFAULT 'public', restrictions TEXT DEFAULT '',
    PRIMARY KEY(source,board));
CREATE TABLE IF NOT EXISTS areas(
    employer INTEGER REFERENCES employers, category TEXT, PRIMARY KEY(employer,category));
CREATE TABLE IF NOT EXISTS discovery(
    job INTEGER REFERENCES jobs, category TEXT, evidence TEXT, PRIMARY KEY(job,category));
CREATE TABLE IF NOT EXISTS checkpoints(
    run INTEGER REFERENCES runs, signature TEXT, source TEXT, board TEXT, summary TEXT,
    PRIMARY KEY(run,source,board));
CREATE TABLE IF NOT EXISTS job_links(
    first_id INTEGER REFERENCES jobs, second_id INTEGER REFERENCES jobs, evidence TEXT,
    PRIMARY KEY(first_id,second_id));
CREATE INDEX IF NOT EXISTS scans_by_source ON scans(source,board,run);
CREATE VIEW IF NOT EXISTS health AS
 SELECT s.*,e.official_name,
 (SELECT status FROM scans a WHERE a.source=s.source AND a.board=s.board ORDER BY run DESC LIMIT 1) latest,
 (SELECT max(started) FROM scans a JOIN runs r ON r.id=a.run WHERE a.source=s.source AND a.board=s.board AND a.status='complete') last_success,
 (SELECT count(*) FROM scans a WHERE a.source=s.source AND a.board=s.board AND a.status!='complete') failures
 FROM sources s JOIN employers e ON e.id=s.employer;
"""

HOSTS = {
    "recruitee": set(),
    "workable": {"apply.workable.com"},
    "greenhouse": {
        "job-boards.greenhouse.io",
        "job-boards.eu.greenhouse.io",
        "boards.greenhouse.io",
    },
    "lever": {"jobs.lever.co"},
    "ashby": {"jobs.ashbyhq.com"},
    "smartrecruiters": {"jobs.smartrecruiters.com"},
}


def register(db: sqlite3.Connection, companies: list[Company]) -> list[Company]:
    active = []
    for company in companies:
        key = company.provider, company.board_id
        name = company.name
        old = db.execute(
            "SELECT employer FROM sources WHERE source=? AND board=?", key
        ).fetchone()
        alias = db.execute(
            "SELECT employer FROM aliases WHERE name=?", (name,)
        ).fetchone()
        if not old and not alias:
            db.execute(
                "INSERT OR IGNORE INTO employers(official_name) VALUES(?)", (name,)
            )
            employer = db.execute(
                "SELECT id FROM employers WHERE official_name=?", (name,)
            ).fetchone()[0]
        else:
            employer = (old or alias)[0]
        if alias and alias[0] != employer:
            raise ValueError("Conflicting board ownership. Review registry aliases.")
        for label in (name, *company.aliases):
            db.execute("INSERT OR IGNORE INTO aliases VALUES(?,?)", (label, employer))
            if (
                db.execute(
                    "SELECT employer FROM aliases WHERE name=?", (label,)
                ).fetchone()[0]
                != employer
            ):
                raise ValueError(
                    "Employer alias already registered to another identity."
                )
        db.executemany(
            "INSERT OR IGNORE INTO areas VALUES(?,?)",
            [(employer, k) for k in company.areas],
        )
        db.execute(
            "INSERT OR IGNORE INTO sources(source,board,employer) VALUES(?,?,?)",
            (*key, employer),
        )
        if db.execute(
            """SELECT 1 FROM sources WHERE source=? AND board=? AND status='active'
                     AND mechanism='public_board' AND access='public'""",
            key,
        ).fetchone():
            active.append(company)
    return active


def observe(
    db: sqlite3.Connection,
    key: int,
    job: JobPosting,
    evidence: dict[str, str],
    stamp: str,
) -> None:
    db.execute("DELETE FROM discovery WHERE job=?", (key,))
    db.executemany(
        "INSERT INTO discovery VALUES(?,?,?)",
        [(key, k, v) for k, v in evidence.items()],
    )
    db.executemany(
        """INSERT OR IGNORE INTO areas SELECT employer,? FROM sources
                   WHERE source=? AND board=?""",
        [(k, job.source, job.board_id) for k in evidence],
    )
    # Validate the board root against a posting from that provider's own feed.
    url = urlsplit(job.url)
    path = url.path.strip("/").split("/")
    if (
        url.scheme == "https"
        and url.netloc in HOSTS[job.source]
        and len(path) >= 2
        and path[0].casefold() == job.board_id.casefold()
        and (
            path[-1] == job.job_id
            or (
                job.source == "smartrecruiters"
                and path[-1].startswith(job.job_id + "-")
            )
        )
    ):
        db.execute(
            """UPDATE sources SET careers_url=?,verified_at=?
        WHERE source=? AND board=? AND careers_url IS NULL""",
            (f"https://{url.netloc}/{path[0]}", stamp, job.source, job.board_id),
        )


def link(
    db: sqlite3.Connection, *, persist: bool = True
) -> tuple[dict[int, int], list[str]]:
    """Rebuild reversible evidence groups. Never combine distinct requisitions."""
    rows = db.execute("""SELECT id,employer,source,board,canonical,json_extract(posting,'$.title') title,json_extract(posting,'$.description') description,
        json_extract(posting,'$.requisition_id') req FROM jobs JOIN sources USING(source,board)
        ORDER BY id""").fetchall()
    parent = {r["id"]: r["id"] for r in rows}
    requirements = {r["id"]: r["req"] for r in rows}
    boards = {r["id"]: {(r["source"], r["board"])} for r in rows}
    edges = []

    def root(i: int) -> int:
        while i != parent[i]:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    records = {r["id"]: r for r in rows}
    for field in ("req", "canonical"):
        seen: dict[tuple[int, str, str], int] = {}
        for row in rows:
            value = row[field]
            if not value or value.lower() in {
                "unknown",
                "n/a",
                "none",
                "tbd",
                "-",
                "0",
            }:
                continue
            if (
                field == "canonical"
                and value.endswith("?")
                and (
                    "/" not in value
                    or value.split("/")[-1].lower()
                    in {"jobs?", "careers?", "apply?", "openings?"}
                )
            ):
                continue
            key = row["id"]
            title = " ".join(row["title"].casefold().split())
            other = seen.setdefault((row["employer"], value, title), key)
            if other == key:
                continue
            if field == "req" and row["canonical"] != records[other]["canonical"]:
                first, second = records[other]["description"], row["description"]
                if first and second and first.split() != second.split():
                    continue
            a, b = root(other), root(key)
            if a == b:
                continue
            if boards[a] & boards[b] and not (
                field == "req"
                and row["description"]
                and row["description"] == records[other]["description"]
            ):
                continue
            if (
                requirements[a]
                and requirements[b]
                and requirements[a] != requirements[b]
            ):
                continue
            if a > b:
                a, b = b, a
            parent[b] = a
            boards[a].update(boards[b])
            requirements[a] = requirements[a] or requirements[b]
            edges.append((other, key, field))
    if persist:
        db.execute("DELETE FROM job_links")
        db.executemany("INSERT INTO job_links VALUES(?,?,?)", edges)
    return {i: root(i) for i in parent}, [f"{a},{b} ({field})" for a, b, field in edges]


def coverage(db: sqlite3.Connection) -> str:
    """Current active observations per overlapping tag, including audit rows."""
    from job_scout.discovery import AREAS

    data = {
        r[0]: tuple(r)[1:]
        for r in db.execute("""
        SELECT category,count(*),count(DISTINCT employer),sum(queue='priority'),
               sum(queue='review'),sum(queue='audit'),sum(feedback='interested')
        FROM discovery d JOIN jobs j ON j.id=d.job JOIN sources USING(source,board)
        WHERE misses=0 GROUP BY category""")
    }
    lines = ["Area | postings | employers | priority | review | audit | interested"]
    for name in AREAS:
        lines.append(" | ".join([name, *map(str, data.get(name, (0,) * 6))]))
    return "\n".join(lines)
