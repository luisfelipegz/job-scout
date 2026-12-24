"""Local Job Scout web interface."""

import sqlite3
from datetime import date

import streamlit as st

from application_bank import (
    CV_LABELS,
    DATABASE,
    STAGES,
    PossibleDuplicate,
    Record,
    archive_application,
    display,
    entry,
    group_applications,
    save_application,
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


def show_group(heading: str, records: list[Record], ids: dict[Record, str]) -> None:
    st.subheader(f"{heading} ({len(records)})", anchor=False)
    for record in records:
        summary, details = entry(record)
        with st.expander(summary, expanded=False):
            st.markdown(details)
            if st.button(":red[Delete]", type="tertiary", key=f"delete_{ids[record]}"):
                confirm_delete(ids[record], record)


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
        visible = visible_applications(DATABASE)
        records = list(visible.values())
        ids = {record: identity for identity, record in visible.items()}
        st.write(f"Total applications: {len(records)}")
        active, rejected, other = group_applications(records)
        left, right = st.columns(2, gap="medium")
        with left:
            show_group(":green[✓] Active Applications", active, ids)
        with right:
            show_group(":red[✕] Rejected Applications", rejected, ids)
        if other:
            with st.container(width=800):
                show_group("Other Applications", other, ids)
else:
    st.title("Job Scout")
    st.write(
        "Find job opportunities, review your matches, and track your applications."
    )
