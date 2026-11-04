"""Page 10 - Benchmarking laboratory."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import time

import pandas as pd
import plotly.express as px
import streamlit as st

from frontend.components.api import ApiError, get, post, safe
from frontend.components.ui import download_df, footer, mode_banner, page, show_error, table

page("Benchmarking Laboratory", "Repeatable workloads per database + single-database alternatives . "
     "Only logically comparable workloads are compared; unexecuted benchmarks are labelled, never estimated.")
mode_banner()
wl, err = safe("/benchmarks/workloads")
if err:
    show_error(err); st.stop()
wdf = pd.DataFrame(wl)
with st.expander("Workload catalogue", expanded=False):
    table(wdf.to_dict("records"))
c = st.columns(4)
dbs = c[0].multiselect("Database", sorted(wdf.database.unique()), default=["postgres"])
cats = c[1].multiselect("Category", sorted(wdf.category.unique()))
reps = c[2].number_input("Repetitions", 1, 200, 10)
warm = c[3].number_input("Warm-up trials", 0, 20, 2)
cand = wdf[wdf.database.isin(dbs) & (wdf.category.isin(cats) if cats else True)]
sel = st.multiselect("Workloads", list(cand.id), default=list(cand[~cand.mutating].id))
scales = st.multiselect("Workload scale (fraction of loaded data)", [0.1, 0.25, 0.5, 1.0], default=[1.0])
confirm = st.checkbox("I confirm running mutating workloads (ingestion / integration)")     if any(wdf.set_index("id").loc[s, "mutating"] for s in sel) else False
b1, b2 = st.columns(2)
if b1.button("Prepare comparison mirrors (copy MongoDB events → PostgreSQL JSONB)"):
    try:
        st.success(f"job {post('/benchmarks/prepare')['job_id']} submitted")
    except ApiError as e:
        show_error(e)
if b2.button("Run benchmark", type="primary", disabled=not sel):
    try:
        job = post("/benchmarks/run", json={"workloads": sel, "scales": scales, "warmup": warm, "repetitions": reps,
                                            "confirm": confirm})
        st.session_state["bench_job"] = job["job_id"]
    except ApiError as e:
        show_error(e)
jid = st.session_state.get("bench_job")
if jid:
    j = get(f"/pipeline/jobs/{jid}")
    st.markdown(f"Job `{jid}`: **{j['status']}**")
    if j["status"] in ("queued", "running"):
        time.sleep(2); st.rerun()
    if j["status"] == "failed":
        st.error(j["error"][:2000])
exps, _ = safe("/benchmarks/experiments")
if not exps:
    st.info("No experiments yet."); footer(); st.stop()
eid = st.selectbox("Experiment", [e["experiment_id"] for e in exps],
                   format_func=lambda x: next(f"{e['experiment_id']} ({e['executed']}/{e['total']} executed)" for e in exps if e["experiment_id"] == x))
exp = get(f"/benchmarks/experiments/{eid}")
summ = pd.DataFrame(exp["summaries"])
st.markdown("### Summary statistics")
show = ["workload", "database", "category", "scale", "executed", "rows_returned", "trials_attempted", "failure_rate",
        "latency_ms_median", "latency_ms_mean", "latency_ms_std", "latency_ms_min", "latency_ms_max", "latency_ms_p90",
        "latency_ms_p95", "throughput_rows_per_s", "note"]
table(summ[[c for c in show if c in summ.columns]].to_dict("records"))
download_df(summ, f"benchmark_summary_{eid}.csv")
ex = summ[summ.executed]
if not ex.empty:
    st.plotly_chart(px.bar(ex, x="workload", y="latency_ms_median", color="database", error_y="latency_ms_std",
                           facet_col="category", facet_col_wrap=3, title="Median latency (ms) ± std")
                    .update_xaxes(matches=None, tickangle=45).update_yaxes(matches=None), use_container_width=True)
st.markdown("### Head-to-head (logically comparable workloads only)")
for cmp in exp["comparisons"]:
    st.markdown(f"**{cmp['group']}** (scale {cmp['scale']}) — rows match: {cmp['rows_match']}")
    st.dataframe(pd.DataFrame(cmp["ranking"]), use_container_width=True)
    if cmp["semantics_note"]:
        st.caption("Semantics: " + cmp["semantics_note"])
if not exp["comparisons"]:
    st.caption("No comparable pair executed in this experiment.")
st.markdown("### Raw trials")
trials = pd.DataFrame(exp["trials"])
table(trials.to_dict("records"), height=260)
download_df(trials, f"benchmark_trials_{eid}.csv", "Download raw trials")
if not trials.empty and trials.succeeded.any():
    st.plotly_chart(px.box(trials[(~trials.is_warmup) & trials.succeeded], x="workload", y="latency_ms", color="database",
                           points="all", title="Per-trial latency distribution"), use_container_width=True)
with st.expander("Environment & dataset snapshot"):
    st.json(exp["environment"], expanded=False)
footer()
