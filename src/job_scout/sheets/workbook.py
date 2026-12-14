"""Inspect the tracker contract and build narrow literal-only writes."""

from datetime import date
from typing import Any

from job_scout.sheets.google import Data

LEADS = "Job Scout Leads"
APPS = "Applications"
ACTIVITY = "Activity Log"
CV = "CV Versions"
HEADERS = [
    "Date Applied",
    "Company",
    "Job Title",
    "Career Track",
    "City / State",
    "Work Type",
    "Source",
    "Job URL",
    "Priority",
    "CV ID",
    "Cover Letter",
    "Stage",
    "Compensation",
    "Days Since Applied (auto)",
    "Notes",
]
LOG = [
    "Date",
    "Company",
    "Job Title",
    "Event Type",
    "Contact",
    "Channel",
    "Summary",
    "Next Action",
    "Due Date",
]
FEEDBACK = "Feedback / Rejection Reason"
COLUMNS = [
    "Job Scout ID",
    "First discovered",
    "Employer",
    "Job title",
    "Career category",
    "Location",
    "Technical fit",
    "Application priority",
    "Queue",
    "Original publication",
    "Age (days)",
    "Date confidence",
    "Urgency",
    "Application URL",
    "Lead status",
    "Last synchronized",
    FEEDBACK,
]
STAGES = {
    "Applied": "applied",
    "Recruiter Screen": "recruiter_screen",
    "Assessment": "assessment",
    "Interview": "interview",
    "Offer": "offer",
    "Rejected": "rejected",
    "Withdrawn": "withdrawn",
    "On Hold": "on_hold",
}
STATUS = {
    "New": "unseen",
    "Interested": "interested",
    "Revisit": "revisit",
    "Dismissed": "dismissed",
}
EPOCH = date(1899, 12, 30)


class Tab:
    def __init__(self, sheet: Data):
        props = sheet["properties"]
        self.name = props["title"]
        self.id = int(props["sheetId"])
        self.size = int(props["gridProperties"]["rowCount"])
        self.cells: dict[tuple[int, int], Data] = {}
        for block in sheet.get("data", []):
            for r, line in enumerate(
                block.get("rowData", []), block.get("startRow", 0) + 1
            ):
                for c, cell in enumerate(
                    line.get("values", []), block.get("startColumn", 0)
                ):
                    if cell:
                        self.cells.setdefault((r, c), {}).update(cell)

    def cell(self, r: int, c: int) -> Data:
        return self.cells.get((r, c), {})

    def val(self, r: int, c: int) -> Any:
        v = next(iter(self.cell(r, c).get("userEnteredValue", {}).values()), "")
        return int(v) if isinstance(v, float) and v.is_integer() else v

    def row(self, r: int, width: int) -> list[Any]:
        return [self.val(r, c) for c in range(width)]

    def choices(self, r: int, c: int) -> list[str]:
        rule = self.cell(r, c).get("dataValidation", {}).get("condition", {})
        if rule.get("type") != "ONE_OF_LIST":
            raise ValueError(f"Inspect {self.name} {chr(65 + c)}{r} dropdown.")
        return [v["userEnteredValue"] for v in rule["values"]]

    def expect(self, r: int, headers: list[str]) -> None:
        if self.row(r, len(headers)) != headers:
            raise ValueError(f"Unexpected {self.name} headers in row {r}.")


class Book:
    def __init__(self, data: Data, book: str):
        if data["spreadsheetId"] != book:
            raise ValueError("Workbook identity mismatch.")
        self.timezone = data.get("properties", {}).get("timeZone", "UTC")
        self.tabs = {t.name: t for t in map(Tab, data["sheets"])}
        self.apps = self.tabs[APPS]
        self.apps.expect(4, HEADERS)
        self.tabs[ACTIVITY].expect(4, LOG)
        self.tabs[CV].expect(4, ["CV ID"])
        self.cvs = {
            str(self.tabs[CV].val(r, 0)) for r in range(5, self.tabs[CV].size + 1)
        } - {""}
        if "Lists" not in self.tabs:
            raise ValueError("Missing Lists.")
        dashboard = self.tabs["Dashboard"]
        if dashboard.val(4, 1) != "=COUNT(Applications!A5:A)":
            raise ValueError("Review Dashboard B4 formula.")
        cell = dashboard.cell(4, 1)
        self.total = int(
            cell.get("effectiveValue", {}).get(
                "numberValue", cell.get("formattedValue", -1)
            )
        )
        self.records = {}
        self.last = 4
        for r in range(5, self.apps.size + 1):
            values = self.apps.row(r, 15)
            if any(v != "" for i, v in enumerate(values) if i != 13):
                self.last = r
                if (
                    not isinstance(values[0], (int, float))
                    or not values[1]
                    or not values[2]
                ):
                    raise ValueError(f"Incomplete application row {r}.")
                values[7] = self.apps.cell(r, 7).get("hyperlink") or values[7]
                self.records[r] = values
        if self.total != len(self.records):
            raise ValueError("Dashboard B4 differs from dated applications.")
        if LEADS in self.tabs:
            leads = self.tabs[LEADS]
            leads.expect(1, COLUMNS[:16])
            if leads.val(1, 16) or any(
                c == 16 and "userEnteredValue" in cell
                for (_, c), cell in leads.cells.items()
            ):
                leads.expect(1, COLUMNS)

    def validate(self, row: int, cv: str, track: str) -> None:
        a = self.apps
        if row > a.size or any(
            a.val(row, i) != "" or a.cell(row, i).get("note")
            for i in range(15)
            if i != 13
        ):
            raise ValueError("No empty formatted application row available.")
        if a.val(row, 13) != f'=IF(A{row}="","",TODAY()-A{row})':
            raise ValueError(f"Unexpected Days Since Applied formula in N{row}.")
        if (
            a.cell(row, 0)
            .get("userEnteredFormat", {})
            .get("numberFormat", {})
            .get("type")
            != "DATE"
        ):
            raise ValueError(f"Check date format in A{row}.")
        if cv not in self.cvs or cv not in a.choices(row, 9):
            raise ValueError(
                "CV ID must be in CV Versions and the application dropdown."
            )
        if track not in a.choices(row, 3) or "Applied" not in a.choices(row, 11):
            raise ValueError("Invalid career track or stage.")


def literal(value: Any) -> Data:
    return {
        "userEnteredValue": {"numberValue": value}
        if isinstance(value, (float, int))
        else {"stringValue": str(value)}
    }


def write(sheet: int, row: int, col: int, values: list[Any]) -> Data:
    return {
        "updateCells": {
            "start": {"sheetId": sheet, "rowIndex": row - 1, "columnIndex": col},
            "rows": [{"values": [literal(v) for v in values]}],
            "fields": "userEnteredValue",
        }
    }


def create(sheet: int, rows: int) -> list[Data]:
    header = {
        "sheetId": sheet,
        "startRowIndex": 0,
        "endRowIndex": 1,
        "startColumnIndex": 0,
        "endColumnIndex": 17,
    }
    return [
        {
            "addSheet": {
                "properties": {
                    "title": LEADS,
                    "sheetId": sheet,
                    "gridProperties": {
                        "rowCount": rows,
                        "columnCount": 17,
                        "frozenRowCount": 1,
                        "frozenColumnCount": 1,
                    },
                }
            }
        },
        write(sheet, 1, 0, COLUMNS),
        {
            "repeatCell": {
                "range": header,
                "cell": {
                    "userEnteredFormat": {
                        "textFormat": {"bold": True},
                        "backgroundColor": {"red": 0.9, "green": 0.93, "blue": 0.96},
                    }
                },
                "fields": "userEnteredFormat(textFormat,backgroundColor)",
            }
        },
        {
            "setBasicFilter": {
                "filter": {
                    "range": {
                        "sheetId": sheet,
                        "startRowIndex": 0,
                        "startColumnIndex": 0,
                        "endColumnIndex": 17,
                    }
                }
            }
        },
        {
            "setDataValidation": {
                "range": {
                    "sheetId": sheet,
                    "startRowIndex": 1,
                    "startColumnIndex": 14,
                    "endColumnIndex": 15,
                },
                "rule": {
                    "condition": {
                        "type": "ONE_OF_LIST",
                        "values": [
                            {"userEnteredValue": v} for v in [*STATUS, "Applied"]
                        ],
                    },
                    "strict": True,
                    "showCustomUi": True,
                },
            }
        },
        {
            "addConditionalFormatRule": {
                "index": 0,
                "rule": {
                    "ranges": [
                        {
                            "sheetId": sheet,
                            "startRowIndex": 1,
                            "startColumnIndex": 0,
                            "endColumnIndex": 17,
                        }
                    ],
                    "booleanRule": {
                        "condition": {
                            "type": "CUSTOM_FORMULA",
                            "values": [{"userEnteredValue": '=$M2="Apply ASAP"'}],
                        },
                        "format": {
                            "backgroundColor": {"red": 1, "green": 0.91, "blue": 0.65},
                            "textFormat": {"bold": True},
                        },
                    },
                },
            }
        },
        *[
            {
                "updateDimensionProperties": {
                    "range": {
                        "sheetId": sheet,
                        "dimension": "COLUMNS",
                        "startIndex": start,
                        "endIndex": end,
                    },
                    "properties": {"pixelSize": width},
                    "fields": "pixelSize",
                }
            }
            for start, end, width in [
                (0, 16, 165),
                (2, 3, 225),
                (3, 4, 410),
                (4, 6, 265),
                (13, 14, 290),
                (15, 16, 245),
                (16, 17, 360),
            ]
        ],
    ]
