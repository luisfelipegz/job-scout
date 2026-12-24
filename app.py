"""Local Job Scout landing page."""

import streamlit as st

st.set_page_config(
    page_title="Job Scout", layout="centered", initial_sidebar_state="auto"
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
    </style>
""")
with st.sidebar.container(key="study_nav", gap="xsmall"):
    st.button("Home", icon=":material/home:", width="stretch", type="primary")

st.title("Job Scout")
st.write("Find job opportunities, review your matches, and track your applications.")
