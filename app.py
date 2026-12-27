"""Local Job Scout web interface."""

import json
import os
import sqlite3
import subprocess
from collections import Counter
from collections.abc import Iterable
from datetime import date

import streamlit as st

import gmail_auth
import web_shadow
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
    plain,
    save_application,
    stage_events,
    update_application,
    update_stage,
    visible_applications,
)
from lead_bank import (
    ARCHIVE_REASONS,
    FEEDBACK,
    LEADS,
    RATINGS,
    Lead,
    apply_lead,
    archive_lead,
    feedback_text,
    lead_entry,
    lead_overview,
    model_action,
    queues,
    run_discovery,
    save_feedback,
    search_leads,
    suggested_cv,
    update_lead,
)
from skill_bank import (
    LEVELS,
    Skill,
    add_skill,
    load_skills,
    remove_skill,
    save_levels,
    search_skills,
)


@st.dialog("Add Application")
def add_application(lead: Lead | None = None) -> None:
    initial = lead or {}
    form_id = "add_application"
    if lead:
        form_id = f"apply_{lead['Job Scout ID']}"
        st.caption(
            "Job Scout only records applications locally. Submit separately with the employer first."
        )
        link = display(("", "", "", lead["Application URL"], "", "", ""))["Job URL"]
        if link:
            st.markdown(f"**Employer application:** {link}")
    choices = list(CV_LABELS.values())
    suggestion = suggested_cv(lead) if lead else ""
    rating = None
    explanation = ""
    submitted = False
    with st.form(form_id, border=False, enter_to_submit=False):
        company = st.text_input("Company *", value=initial.get("Employer", ""))
        position = st.text_input("Position *", value=initial.get("Job title", ""))
        location = st.text_input("Location", value=initial.get("Location", ""))
        url = st.text_input(
            "Job URL", value=initial.get("Application URL", ""), placeholder="https://…"
        ).strip()
        applied = st.date_input("Date Applied *", value=date.today())
        cv = st.selectbox(
            "CV Used",
            choices,
            index=choices.index(suggestion) if suggestion in choices else None,
        )
        stage = st.selectbox("Stage", list(STAGES))
        if lead:
            st.markdown("**My Feedback**")
            if previous := feedback_text(lead):
                st.markdown(previous)
            if lead.get("Fit rating") not in RATINGS:
                st.warning(
                    "A fit rating is required before saving and archiving this lead."
                )
                rating = st.radio("Fit rating", RATINGS, index=None)
                explanation = st.text_area("Explanation (optional)")
            submitted = st.checkbox("I submitted this application to the employer.")
        with st.container(horizontal=True, horizontal_alignment="right"):
            cancel = st.form_submit_button("Cancel")
            save = st.form_submit_button("Save", type="primary")

    if cancel:
        st.rerun()
    if save:
        draft = (company, position, location, url, applied, cv, stage)
        request = (form_id, draft)
        confirmed = st.session_state.pop("repeat_application", None) == request
        try:
            if lead:
                apply_lead(
                    DATABASE,
                    LEADS,
                    lead,
                    *draft,
                    submitted=submitted,
                    rating=rating,
                    explanation=explanation,
                    confirmed=confirmed,
                )
            else:
                save_application(DATABASE, *draft, confirmed=confirmed)
        except PossibleDuplicate as error:
            st.session_state["repeat_application"] = request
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
        if lead:
            st.session_state["lead_result"] = (
                "Application saved. Lead archived as Applied."
            )
        else:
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


@st.dialog("Edit Lead")
def edit_lead(lead: Lead, group: str) -> None:
    current = suggested_cv(lead)
    options = ["", *CV_LABELS.values()]
    if current not in options:
        options.append(current)
    with st.form(f"lead_{lead['Job Scout ID']}", border=False, enter_to_submit=False):
        company = st.text_input("Company", value=lead["Employer"])
        position = st.text_input("Position", value=lead["Job title"])
        location = st.text_input("Location", value=lead["Location"])
        url = st.text_input("Job URL", value=lead["Application URL"])
        cv = st.selectbox(
            "Suggested CV",
            options,
            index=options.index(current),
            format_func=lambda v: v or "Unspecified CV",
        )
        statuses = ["Priority", "Review"]
        status = st.selectbox("Status", statuses, index=statuses.index(group))
        notes = st.text_area("Notes", value=lead.get("Notes", ""), height=80)
        concerns = st.text_area(
            "Qualification Concerns", value=lead["Qualification check"], height=80
        )
        with st.container(horizontal=True, horizontal_alignment="right"):
            cancel = st.form_submit_button("Cancel")
            save = st.form_submit_button("Save Changes", type="primary")
    if cancel:
        st.rerun()
        return
    if save:
        try:
            changed = update_lead(
                LEADS,
                lead,
                company=company,
                position=position,
                location=location,
                url=url,
                cv=cv,
                group=status,
                notes=notes,
                concerns=concerns,
            )
        except ValueError as error:
            st.error(str(error))
            return
        except sqlite3.Error:
            st.error("Could not update the lead. Check database access and try again.")
            return
        st.session_state["lead_result"] = (
            "Lead updated." if changed else "No changes made."
        )
        st.rerun()


@st.dialog("Archive Job")
def confirm_archive(lead: Lead) -> None:
    st.markdown(
        f"**Position:** {plain(lead['Job title'])}  \n**Company:** {plain(lead['Employer'])}"
    )
    st.write(
        "Archiving removes this job from the active queue and keeps its details and feedback. Choosing Applied does not create an application."
    )
    with st.form(
        f"archive_job_{lead['Job Scout ID']}", border=False, enter_to_submit=False
    ):
        reason = st.radio("Archive reason", ARCHIVE_REASONS, index=None)
        with st.container(horizontal=True, horizontal_alignment="right"):
            cancel = st.form_submit_button("Cancel")
            confirm = st.form_submit_button("Archive Job", type="primary")
    if cancel:
        st.rerun()
        return
    if confirm:
        try:
            archive_lead(LEADS, lead, reason)
        except ValueError as error:
            st.error(str(error))
            return
        except sqlite3.Error:
            st.error("Could not archive the job. Check database access and try again.")
            return
        st.session_state["lead_result"] = "Job archived."
        st.rerun()


@st.dialog("My Feedback")
def lead_feedback(lead: Lead) -> None:
    current = lead.get("Fit rating", "")
    with st.form(
        f"feedback_{lead['Job Scout ID']}", border=False, enter_to_submit=False
    ):
        rating = st.radio(
            "Fit rating",
            RATINGS,
            index=RATINGS.index(current) if current in RATINGS else None,
        )
        explanation = st.text_area("Explanation (optional)", value=lead[FEEDBACK])
        with st.container(horizontal=True, horizontal_alignment="right"):
            cancel = st.form_submit_button("Cancel")
            save = st.form_submit_button("Save Feedback", type="primary")
    if cancel:
        st.rerun()
        return
    if save:
        try:
            changed = save_feedback(LEADS, lead, rating, explanation)
        except ValueError as error:
            st.error(str(error))
            return
        except sqlite3.Error:
            st.error("Could not save feedback. Check database access and try again.")
            return
        st.session_state["lead_result"] = (
            "Feedback saved." if changed else "No changes made."
        )
        st.rerun()


def proficiency_fields(practical_value: str, theoretical_value: str) -> tuple[str, str]:
    practical = st.selectbox(
        "Practical proficiency",
        LEVELS,
        index=LEVELS.index(practical_value),
        format_func=str.capitalize,
    )
    theoretical = st.selectbox(
        "Theoretical proficiency",
        LEVELS,
        index=LEVELS.index(theoretical_value),
        format_func=str.capitalize,
    )
    return practical, theoretical


@st.dialog("Add Skill")
def new_skill() -> None:
    with st.form("new_skill", border=False, enter_to_submit=False):
        name = st.text_input("Skill Name", value="")
        practical, theoretical = proficiency_fields("none", "none")
        with st.container(horizontal=True, horizontal_alignment="right"):
            cancel = st.form_submit_button("Cancel")
            submit = st.form_submit_button("Add Skill", type="primary")
    if cancel:
        st.rerun()
        return
    if submit:
        try:
            add_skill(name, practical, theoretical)
        except ValueError as error:
            st.error(str(error))
            return
        except (sqlite3.Error, OSError):
            st.error("Could not add this skill. Check the private Web database.")
            return
        st.session_state["reset_skill_search"] = True
        st.rerun()


@st.dialog("Remove Skill")
def confirm_remove_skill(skill: Skill) -> None:
    st.markdown(f"**{plain(skill.label)}**")
    st.write(
        "Removing this skill hides it from your active inventory. Its assessments, evidence and history are preserved."
    )
    with st.container(horizontal=True, horizontal_alignment="right"):
        cancel = st.button("Cancel", key="cancel_remove_skill")
        confirm = st.button("Remove Skill", key="confirm_remove_skill", type="primary")
    if cancel:
        st.rerun()
        return
    if confirm:
        try:
            remove_skill(skill)
        except (sqlite3.Error, OSError):
            st.error("Could not remove this skill. Check the private Web database.")
            return
        st.rerun()


@st.dialog("Edit Skill")
def edit_skill(skill: Skill) -> None:
    st.markdown(f"**{plain(skill.label)}**")
    with st.form(f"skill_{skill.identity}", border=False, enter_to_submit=False):
        practical, theoretical = proficiency_fields(
            skill.practical_value, skill.theoretical_value
        )
        with st.container(horizontal=True, horizontal_alignment="distribute"):
            remove = st.form_submit_button(
                "Remove Skill",
                key="remove_skill_action",
                type="secondary",
                icon=":material/delete:",
            )
            with st.container(
                key="skill_save_actions",
                horizontal=True,
                horizontal_alignment="right",
                width="content",
            ):
                cancel = st.form_submit_button("Cancel")
                save = st.form_submit_button("Save Changes", type="primary")
    if remove:
        st.session_state["remove_skill_id"] = skill.identity
        st.rerun()
        return
    if cancel:
        st.rerun()
        return
    if save:
        try:
            save_levels(skill, practical, theoretical)
        except (sqlite3.Error, OSError, ValueError):
            st.error(
                "Could not save these levels. Check the private Web database and try again."
            )
            return
        st.rerun()


def count_table(label: str, values: Iterable[str], *, top: int | None = None) -> None:
    counts = Counter(value.strip() or "Not specified" for value in values)
    if not counts:
        st.caption(f"{label} — No records.")
        return
    ordered = sorted(counts, key=lambda key: (-counts[key], key.casefold()))
    st.table(
        [{label: plain(key), "Count": counts[key]} for key in ordered[:top]],
        hide_index=True,
        border="horizontal",
    )


def recommended_skills() -> None:
    st.subheader("Recommended Skills", anchor=False)
    root = web_shadow.ROOT
    try:
        result = subprocess.run(
            [str(web_shadow.PYTHON), "-B", "web_recommendations.py"],
            cwd=root,
            env={**os.environ, "PYTHONPATH": str(root / "src")},
            capture_output=True,
            text=True,
            check=True,
            timeout=60,
        )
        summary = json.loads(result.stdout)
    except (OSError, subprocess.SubprocessError, ValueError):
        st.warning(
            "Skill recommendations unavailable. Check the local analysis environment and private data."
        )
        return
    used, missing = summary["used"], summary["missing"]
    st.caption(
        f"Analyzed {sum(used.values())} distinct descriptions · "
        f"{used.get('Applied', 0)} applied · {used.get('Priority', 0)} Priority · {used.get('Review', 0)} Review. "
        f"Missing or unverifiable descriptions excluded for {missing.get('Applied', 0)} applications "
        f"and {missing.get('Priority', 0) + missing.get('Review', 0)} active leads."
    )
    if summary["rows"]:
        st.caption(
            "Each job counts once per skill. Applied, Priority and Review gaps weigh 3, 2 and 1. "
            "Required, preferred and uncertain requests weigh 3, 2 and 1. Confirmed gaps count double. "
            "Review means the evidence or requirement is unclear. Alternatives aren’t individually required."
        )
        st.table(summary["rows"], hide_index=True, border="horizontal")
    else:
        st.caption("No skill recommendations from the available descriptions.")


def show_statistics() -> None:
    st.subheader("Applications", anchor=False)
    try:
        records = list(visible_applications(DATABASE).values())
    except sqlite3.Error:
        st.error("The private Applications database is unavailable.")
        records = None
    if records is not None:
        st.metric("Total applications", len(records))
        left, right = st.columns(2, gap="medium")
        with left:
            count_table("Current stage", (row[6] for row in records))
        with right:
            count_table(
                "Top employers", (row[0] for row in records if row[0].strip()), top=5
            )

    st.subheader("Job Discovery", anchor=False)
    try:
        rows = lead_overview(LEADS, DATABASE)
    except sqlite3.Error:
        st.error("The private Job Discovery database is unavailable.")
        active_leads = None
    else:
        counts = Counter(group for group, _, _ in rows)
        active_leads = [
            (company, location)
            for group, company, location in rows
            if group in {"Priority", "Review"}
        ]
        total, priority, review, archived = st.columns(4)
        total.metric("Total leads", len(rows))
        priority.metric("Active Priority", counts["Priority"])
        review.metric("Active Review", counts["Review"])
        archived.metric("Archived", counts["Archived"])
        other = len(rows) - len(active_leads) - counts["Archived"]
        if other:
            st.caption(f"{other} other leads outside the active queues and archive.")
        count_table(
            "Top employers among active leads",
            (company for company, _ in active_leads if company.strip()),
            top=5,
        )

    st.subheader("Locations", anchor=False)
    left, right = st.columns(2, gap="medium")
    with left:
        if records is not None:
            count_table("Applications", (row[2] for row in records))
    with right:
        if active_leads is not None:
            count_table("Active leads", (location for _, location in active_leads))

    if records is not None and active_leads is not None:
        recommended_skills()


def model_controls(retrain: bool) -> None:
    """Activation is separate from the candidate build and never runs discovery."""
    try:
        if retrain:
            st.session_state.pop("candidate", None)
            with st.spinner("Training and validating a private candidate…"):
                st.session_state["candidate"] = model_action("train")
        state = web_shadow.state(LEADS.parent.parent / "job-scout.sqlite3")
        report = st.session_state.get("candidate")
        if report:
            st.caption(
                f"Candidate {report['ref'][:16]} · {report['historical']} historical · {report['new']} new · "
                f"{report['excluded']} excluded events ({report['conflicts']} conflicting jobs) · {report['skills']} skills"
            )
            before, after = report["before"], report["after"]
            st.caption(
                f"Grouped validation on {after['n']} shared jobs · Phase 6 → candidate · "
                f"Balanced accuracy {before['balanced_accuracy']:.1%} → {after['balanced_accuracy']:.1%} · "
                f"Macro F1 {before['macro_f1']:.3f} → {after['macro_f1']:.3f}. "
                "Small retrospective sample. Few new ratings may offer little improvement."
            )
            if report.get("active_metrics"):
                before, after = (
                    report["active_metrics"]["before"],
                    report["active_metrics"]["after"],
                )
                st.caption(
                    f"Active → candidate on {after['n']} shared historical jobs · Balanced accuracy {before['balanced_accuracy']:.1%} → {after['balanced_accuracy']:.1%} · Macro F1 {before['macro_f1']:.3f} → {after['macro_f1']:.3f}"
                )
            if any(after[k] < before[k] for k in ("balanced_accuracy", "macro_f1")):
                st.warning(
                    "At least one validation metric declined. The current model remains active."
                )
            if report["ready"]:
                st.caption(
                    "Integrity and compatibility checks passed. Activation affects the next discovery run."
                )
                if st.button("Activate New Model", key="activate_candidate"):
                    state = model_action("activate", report["ref"])
                    st.session_state.pop("candidate", None)
                    st.success(f"Activated {state['active'][:16]}.")
            else:
                st.caption("Identical to the active network. No activation needed.")
        if state["previous"] and st.button("Roll Back Model", key="rollback_model"):
            state = model_action("rollback", state["previous"])
            st.session_state.pop("candidate", None)
            st.success(f"Restored {state['active'][:16]}.")
    except (RuntimeError, OSError, ValueError, KeyError) as exc:
        st.error(
            str(exc) if isinstance(exc, RuntimeError) else "Cannot verify model state."
        )


section = st.session_state.get("section", st.query_params.get("page", "Home"))
applications = section == "Applications"

st.set_page_config(
    page_title="Job Scout",
    layout="wide"
    if section in {"Applications", "Job Discovery", "Skills", "Statistics"}
    else "centered",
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
    .st-key-skill_save_actions button,
    .st-key-remove_skill_action button,
    .st-key-applications :is([class*="st-key-apply_lead_"], [class*="st-key-edit_"], [class*="st-key-delete_"], [class*="st-key-archive_lead_"]) button {
        min-height: 1.875rem;
        padding: 0.125rem 0.625rem;
    }
    .st-key-remove_skill_action button,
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
    .st-key-skill_list { container-type: inline-size; }
    @container (max-width: 66rem) {
        .st-key-skill_list .stHorizontalBlock {
            display: grid;
            grid-template-columns: repeat(2, minmax(0, 1fr));
        }
        .st-key-skill_list .stColumn { width: 100%; min-width: 0; }
    }
    @container (max-width: 34rem) {
        .st-key-skill_list .stHorizontalBlock { grid-template-columns: minmax(0, 1fr); }
    }
    .st-key-skill_list button {
        min-height: 5.5rem;
        overflow-wrap: anywhere;
        justify-content: space-between;
        text-align: left;
        padding: 0.45rem 0.8rem;
    }
    .st-key-skill_list button > *,
    .st-key-skill_list button [data-has-shortcut] {
        width: 100%;
        min-width: 0;
        justify-content: space-between;
        align-items: center;
    }
    .st-key-skill_list button p { text-align: left; margin: 0; }
    .st-key-skill_list button strong { display: block; font-size: 1rem; }
    .st-key-skill_list button em {
        display: block;
        font-style: normal;
        font-size: 0.875rem;
        opacity: 0.8;
    }
    </style>
""")
with st.sidebar.container(key="study_nav", gap="xsmall"):
    for name, icon in (
        ("Home", "home"),
        ("Applications", "work"),
        ("Job Discovery", "travel_explore"),
        ("Skills", "school"),
        ("Statistics", "table_chart"),
    ):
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
elif section == "Job Discovery":
    with (
        st.container(horizontal_alignment="center"),
        st.container(width=1600, key="applications"),
    ):
        st.title("Job Scout")
        with st.container(horizontal=True, vertical_alignment="center"):
            st.header("Job Discovery", anchor=False, width="stretch")
            discover = st.button(
                "Discover More Jobs", type="primary", key="discover_jobs"
            )
            retrain = st.button("Retrain Neural Network", key="retrain_network")
            if gmail_auth.connected():
                st.caption("Gmail Connected", width="content")
                if st.button("Disconnect", key="disconnect_gmail"):
                    try:
                        gmail_auth.disconnect()
                    except OSError:
                        st.error("Could not remove the local Gmail grant.")
                    else:
                        st.rerun()
            elif st.button("Connect Gmail", key="connect_gmail"):
                try:
                    with st.spinner(
                        "Complete read-only authorization in your browser…"
                    ):
                        gmail_auth.authorize()
                except gmail_auth.AuthorizationError as error:
                    st.error(str(error))
                else:
                    st.rerun()
        if discover:
            try:
                with st.spinner("Searching live employer boards…"):
                    summary = run_discovery()
                st.write(summary)
            except RuntimeError as error:
                st.error(str(error))
        if not discover:
            model_controls(retrain)
        if message := st.session_state.pop("lead_result", None):
            st.success(message)
        try:
            leads = queues()
        except sqlite3.Error:
            st.error("The private Job Discovery snapshot is unavailable.")
        else:
            if leads["Unclassified"]:
                st.warning(
                    f"{len(leads['Unclassified'])} unclassified leads held outside the active queues."
                )
            query = st.text_input(
                "Search jobs",
                value="",
                placeholder="Search by job title, company or location...",
                key="discovery_search",
                type="search",
                live=True,
                label_visibility="collapsed",
            )
            leads = search_leads(leads, query)
            if query.strip() and not (leads["Priority"] or leads["Review"]):
                st.write("No matching jobs.")
            for column, group, icon in zip(
                st.columns(2, gap="medium"),
                ("Priority", "Review"),
                (":green[★]", ":blue[◇]"),
                strict=True,
            ):
                with column:
                    st.subheader(f"{icon} {group} ({len(leads[group])})", anchor=False)
                    for lead in leads[group]:
                        label, body = lead_entry(lead, group)
                        with st.expander(label, expanded=False):
                            position, company, remaining = body.split("  \n", 2)
                            with st.container(gap=None):
                                info, actions = st.columns(
                                    [2, 1], vertical_alignment="center", gap="small"
                                )
                                info.markdown(f"{position}  \n{company}")
                                with (
                                    actions,
                                    st.container(
                                        horizontal=True, horizontal_alignment="right"
                                    ),
                                ):
                                    if st.button(
                                        "Apply",
                                        key=f"apply_lead_{lead['Job Scout ID']}",
                                    ):
                                        st.session_state.pop("repeat_application", None)
                                        add_application(lead)
                                    if st.button(
                                        "Edit",
                                        type="secondary",
                                        key=f"edit_lead_{lead['Job Scout ID']}",
                                    ):
                                        edit_lead(lead, group)
                                    if st.button(
                                        "Archive",
                                        icon=":material/archive:",
                                        type="secondary",
                                        key=f"archive_lead_{lead['Job Scout ID']}",
                                    ):
                                        confirm_archive(lead)
                                st.markdown(remaining)
                            feedback = feedback_text(lead)
                            with st.container(
                                horizontal=True, vertical_alignment="center"
                            ):
                                st.markdown("**My Feedback**", width="stretch")
                                if st.button(
                                    "Edit Feedback" if feedback else "Add Feedback",
                                    icon=":material/edit:"
                                    if feedback
                                    else ":material/add:",
                                    type="secondary",
                                    key=f"edit_feedback_{lead['Job Scout ID']}",
                                ):
                                    lead_feedback(lead)
                            if feedback:
                                st.markdown(feedback)

elif section == "Skills":
    with (
        st.container(horizontal_alignment="center"),
        st.container(width=1600, key="applications"),
    ):
        with st.container(horizontal=True, vertical_alignment="center"):
            st.title("Skills", width="stretch")
            adding = st.button("+ Add Skill", type="primary", key="add_skill")
        try:
            skills = load_skills()
        except (sqlite3.Error, ValueError):
            st.error("Unable to load the private skills inventory.")
        else:
            pending = st.session_state.pop("remove_skill_id", None)
            if adding:
                new_skill()
            elif pending:
                selected = next(
                    (item for item in skills if item.identity == pending), None
                )
                if selected is not None:
                    confirm_remove_skill(selected)
            if st.session_state.pop("reset_skill_search", False):
                st.session_state["skill_search"] = ""
            st.write(f"Total skills: {len(skills)}")
            query = st.text_input(
                "Search skills",
                placeholder="Search skills...",
                key="skill_search",
                type="search",
                live=True,
                label_visibility="collapsed",
            )
            matches_skills = search_skills(skills, query)
            if not matches_skills:
                st.write("No matching skills.")
            with st.container(key="skill_list", gap="xsmall"):
                for start in range(0, len(matches_skills), 4):
                    columns = st.columns(4, gap="xsmall")
                    for column, skill in zip(
                        columns, matches_skills[start : start + 4], strict=False
                    ):
                        with column:
                            if st.button(
                                f"**{plain(skill.label)}** *P: {skill.practical} · T: {skill.theoretical}*",
                                key=f"skill_banner_{skill.identity}",
                                width="stretch",
                                icon=":material/edit:",
                                icon_position="right",
                                wrap=True,
                            ):
                                edit_skill(skill)

elif section == "Statistics":
    with st.container(horizontal_alignment="center"), st.container(width=1100):
        st.title("Job Scout")
        st.header("Statistics", anchor=False)
        show_statistics()

else:
    st.title("Job Scout")
    st.write(
        "Find job opportunities, review your matches, and track your applications."
    )
