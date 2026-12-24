"""Local Job Scout web interface."""

import sqlite3
from datetime import date

import streamlit as st

from application_bank import (
    CV_LABELS,
    DATABASE,
    EDIT_STAGES,
    STAGES,
    PossibleDuplicate,
    Record,
    StageEvent,
    application_locations,
    application_progress,
    archive_application,
    display,
    entry,
    filter_applications,
    group_applications,
    save_application,
    stage_events,
    update_application,
    update_stage,
    visible_applications,
)


@st.dialog("Add Application")
def add_application() -> None:
    with st.form("add_application", border=False, enter_to_submit=False):
        company = st.text_input("Company *")
        position = st.text_input("Position *")
        location = st.text_input("Location")
        url = st.text_input("Job URL", placeholder="https://…").strip()
        applied = st.date_input("Date Applied *", value=date.today())
        cv = st.selectbox("CV Used", list(CV_LABELS.values()), index=None)
        stage = st.selectbox("Stage", list(STAGES))
        with st.container(horizontal=True, horizontal_alignment="right"):
            cancel = st.form_submit_button("Cancel")
            save = st.form_submit_button("Save", type="primary")

    if cancel:
        st.rerun()
    if save:
        draft = (company, position, location, url, applied, cv, stage)
        confirmed = st.session_state.pop("repeat_application", None) == draft
        try:
            save_application(DATABASE, *draft, confirmed=confirmed)
        except PossibleDuplicate as error:
            st.session_state["repeat_application"] = draft
            st.warning(str(error))
            return
        except ValueError as error:
            st.error(str(error))
            return
        except sqlite3.Error:
            st.error(
                "Could not save the application. Check database access and try again."
            )
            return
        st.session_state["application_saved"] = True
        st.rerun()


@st.dialog("Edit Application")
def edit_application(identity: str, record: Record) -> None:
    company, position, location, url, day, cv, _ = record
    options = ["", *CV_LABELS]
    if cv and cv not in options:
        options.append(cv)
    with st.form(f"details_{identity}", border=False, enter_to_submit=False):
        company = st.text_input("Company *", value=company)
        position = st.text_input("Position *", value=position)
        if "\n" in location:
            location = st.text_area("Location", value=location, height=80)
        else:
            location = st.text_input("Location", value=location)
        url = st.text_area(
            "Job URL", value=url, height=80, placeholder="One URL per line"
        )
        applied = st.date_input(
            "Date Applied *", value=date.fromisoformat(day) if day else None
        )
        selection = st.selectbox(
            "CV Used",
            options,
            index=options.index(cv),
            format_func=lambda code: CV_LABELS.get(code, code or "Unspecified CV"),
        )
        with st.container(horizontal=True, horizontal_alignment="right"):
            cancel = st.form_submit_button("Cancel")
            save = st.form_submit_button("Save Changes", type="primary")
    if cancel:
        st.rerun()
        return
    if save:
        try:
            changed = update_application(
                DATABASE,
                identity,
                record,
                company,
                position,
                location,
                url,
                applied,
                selection,
            )
        except ValueError as error:
            st.error(str(error))
            return
        except sqlite3.Error:
            st.error(
                "Could not update the application. Check database access and try again."
            )
            return
        st.session_state["details_result"] = (
            "Application updated." if changed else "No changes made."
        )
        st.rerun()


@st.dialog("Delete Application")
def confirm_delete(identity: str, record: Record) -> None:
    fields = display(record)
    st.markdown(
        f"**Position:** {fields['Position']}  \n**Company:** {fields['Company']}"
    )
    st.warning(
        "This application will be removed from the active tracker. Its history will be preserved."
    )
    with st.container(horizontal=True, horizontal_alignment="right"):
        cancel = st.button("Cancel")
        remove = st.button(":red[Delete Application]", key=f"confirm_{identity}")
    if cancel:
        st.rerun()
    elif remove:
        try:
            archive_application(DATABASE, identity)
        except sqlite3.Error:
            st.error("Could not remove the application. Please try again.")
            return
        st.rerun()


@st.dialog("Edit Stage")
def edit_stage(identity: str, record: Record) -> None:
    fields = display(record)
    current = record[-1]
    st.markdown(
        f"**Position:** {fields['Position']}  \n**Company:** {fields['Company']}  \n"
        f"**Current stage:** {fields['Stage']}"
    )
    with st.form(f"stage_{identity}", border=False, enter_to_submit=False):
        stage = st.selectbox(
            "New stage",
            EDIT_STAGES,
            index=EDIT_STAGES.index(current) if current in EDIT_STAGES else None,
        )
        with st.container(horizontal=True, horizontal_alignment="right"):
            cancel = st.form_submit_button("Cancel")
            save = st.form_submit_button("Save Stage", type="primary")
    if cancel:
        st.rerun()
    elif save:
        try:
            changed = update_stage(DATABASE, identity, current, stage)
        except ValueError as error:
            st.error(str(error))
            return
        except sqlite3.Error:
            st.error("Could not save the stage. Check database access and try again.")
            return
        st.session_state["stage_result"] = (
            "Stage updated." if changed else "Stage unchanged."
        )
        st.rerun()


def clear_filters() -> None:
    st.session_state.update(
        bank_search="", bank_stage=None, bank_cv=None, bank_location=None
    )


def application_filters(records: list[Record]) -> list[Record]:
    stages = sorted({row[6] for row in records}.difference(EDIT_STAGES))
    cvs = sorted({row[5] for row in records}.difference(CV_LABELS))
    locations = sorted(
        {place for row in records for place in application_locations(row[2])}
    )
    controls = st.container(gap="xsmall")
    query = controls.text_input(
        "Search company or position",
        key="bank_search",
        placeholder="Search company or position...",
        label_visibility="collapsed",
        type="search",
        live=True,
    )
    stage_col, cv_col, location_col = controls.columns(3)
    stage = stage_col.selectbox(
        "Stage",
        [None, *EDIT_STAGES, *stages],
        key="bank_stage",
        format_func=lambda value: (
            "All stages" if value is None else value or "Unspecified stage"
        ),
    )
    cv = cv_col.selectbox(
        "CV Used",
        [None, *CV_LABELS, *cvs],
        key="bank_cv",
        format_func=lambda value: (
            "All CVs"
            if value is None
            else CV_LABELS.get(value, value or "Unspecified CV")
        ),
    )
    location = location_col.selectbox(
        "Location",
        [None, *locations],
        key="bank_location",
        format_func=lambda value: "All locations" if value is None else value,
    )
    return filter_applications(records, query, stage, cv, location)


def show_group(
    heading: str,
    records: list[Record],
    ids: dict[int, str],
    transitions: dict[str, list[StageEvent]],
) -> None:
    st.subheader(f"{heading} ({len(records)})", anchor=False)
    for record in records:
        summary, details = entry(record)
        with st.expander(summary, expanded=False):
            identity = ids[id(record)]
            position, company, remaining = details.split("  \n", 2)
            with st.container(gap=None):
                info_col, actions_col = st.columns(
                    [2, 1], vertical_alignment="center", gap="small"
                )
                with info_col:
                    st.markdown(f"{position}  \n{company}")
                with (
                    actions_col,
                    st.container(horizontal=True, horizontal_alignment="right"),
                ):
                    if st.button(
                        "Edit", type="secondary", key=f"edit_details_{identity}"
                    ):
                        edit_application(identity, record)
                    if st.button(
                        "Delete",
                        icon=":material/delete:",
                        type="secondary",
                        key=f"delete_{identity}",
                    ):
                        confirm_delete(identity, record)
                st.markdown(remaining)
            with st.container(horizontal=True, vertical_alignment="center"):
                st.markdown("**Application Progress**", width="stretch")
                if st.button(
                    "Edit Stage",
                    icon=":material/edit:",
                    type="secondary",
                    key=f"edit_{identity}",
                ):
                    edit_stage(identity, record)
            with st.container(gap=None):
                for stage_label, event_date in application_progress(
                    record, transitions.get(identity, [])
                ):
                    stage_col, date_col = st.columns([3, 2], gap="small")
                    stage_col.markdown(stage_label)
                    date_col.markdown(
                        event_date, width="stretch", text_alignment="right"
                    )


section = st.session_state.get("section", st.query_params.get("page", "Home"))
applications = section == "Applications"

st.set_page_config(
    page_title="Job Scout",
    layout="wide" if applications else "centered",
    initial_sidebar_state="auto",
)
st.sidebar.subheader("Job Scout", anchor=False)
st.html("""
    <style>
    .st-key-study_nav button {
        justify-content: flex-start;
        padding-inline: 0.8rem;
        color: inherit;
        border: none;
    }
    .st-key-study_nav button :is(div, span) { justify-content: flex-start; }
    .st-key-study_nav button:hover { color: inherit; }
    .st-key-applications :is([class*="st-key-edit_"], [class*="st-key-delete_"]) button {
        min-height: 1.875rem;
        padding: 0.125rem 0.625rem;
    }
    .st-key-applications [class*="st-key-delete_"] button {
        color: #ff8585;
        border-color: rgba(255, 133, 133, 0.5);
    }
    .st-key-applications summary strong {
        display: block;
        font-size: 1rem;
        margin-bottom: 0.25rem;
    }
    .st-key-applications summary em {
        font-style: normal;
        font-size: 0.875rem;
        opacity: 0.8;
        margin-right: 0.5rem;
    }
    </style>
""")
with st.sidebar.container(key="study_nav", gap="xsmall"):
    for name, icon in (("Home", "home"), ("Applications", "work")):
        st.button(
            name,
            icon=f":material/{icon}:",
            width="stretch",
            type="primary" if section == name else "tertiary",
            on_click=st.session_state.update,
            args=({"section": name},),
        )

if applications:
    with (
        st.container(horizontal_alignment="center"),
        st.container(width=1600, key="applications"),
    ):
        st.title("Job Scout")
        with st.container(horizontal=True, vertical_alignment="center"):
            st.header("Applications", anchor=False, width="stretch")
            add = st.button("+ Add Application", type="primary")
        if add:
            st.session_state.pop("repeat_application", None)
            add_application()
        if st.session_state.pop("application_saved", False):
            st.success("Application saved.")
        if message := st.session_state.pop("details_result", None):
            st.success(message)
        if result := st.session_state.pop("stage_result", None):
            st.success(result)
        visible = visible_applications(DATABASE)
        records = list(visible.values())
        transitions = stage_events(DATABASE, visible)
        ids = {id(record): identity for identity, record in visible.items()}
        with st.container(horizontal=True, vertical_alignment="center"):
            st.write(f"Total applications: {len(records)}")
            st.button("Clear Filters", type="tertiary", on_click=clear_filters)
        matches = application_filters(records)
        if not matches:
            st.write("No matching applications.")
        active, rejected, other = group_applications(matches)
        left, right = st.columns(2, gap="medium")
        with left:
            show_group(":green[✓] Active Applications", active, ids, transitions)
        with right:
            show_group(":red[✕] Rejected Applications", rejected, ids, transitions)
        if other:
            with st.container(width=800):
                show_group("Other Applications", other, ids, transitions)
else:
    st.title("Job Scout")
    st.write(
        "Find job opportunities, review your matches, and track your applications."
    )
