"""Local Job Scout web interface."""

import streamlit as st

from application_bank import Record, entry, group_applications, history


def show_group(heading: str, records: list[Record]) -> None:
    st.subheader(f"{heading} ({len(records)})", anchor=False)
    for record in records:
        summary, details = entry(record)
        with st.expander(summary, expanded=False):
            st.markdown(details)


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
        st.header("Applications", anchor=False)
        records = history()
        st.write(f"Total applications: {len(records)}")
        active, rejected, other = group_applications(records)
        left, right = st.columns(2, gap="medium")
        with left:
            show_group(":green[✓] Active Applications", active)
        with right:
            show_group(":red[✕] Rejected Applications", rejected)
        if other:
            with st.container(width=800):
                show_group("Other Applications", other)
else:
    st.title("Job Scout")
    st.write(
        "Find job opportunities, review your matches, and track your applications."
    )
