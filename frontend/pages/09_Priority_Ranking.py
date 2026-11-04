"""Page 9 - Priority ranking with explanation, re-weighting, sensitivity and audit trail."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import pandas as pd
import plotly.express as px
import streamlit as st

from frontend.components.api import ApiError, get, post, safe
from frontend.components.ui import download_df, footer, mode_banner, page, show_error, table

page("Critical-Infrastructure Priority Ranking", "Explainable baseline weighted score · missing factors excluded "
     "and reported, never imputed · research indicator, not an emergency instruction")
mode_banner()
cfg, err = safe("/priority-ranking/config")
if err:
    show_error(err); st.stop()
with st.expander("Scoring weights (recalculate)", expanded=False):
    cols = st.columns(3)
    weights = {k: cols[i % 3].slider(k, 0.0, 1.0, float(v), 0.05) for i, (k, v) in enumerate(cfg["weights"].items())}
    c = st.columns(2)
    persist = c[0].checkbox("Persist as new ranking run (audit trail)", value=True)
    if c[1].button("Recalculate ranking"):
        try:
            with st.spinner("Scoring + sensitivity analysis..."):
                st.session_state["rk"] = post("/priority-ranking/run", json={"weights": weights, "persist": persist,
                                                                              "with_sensitivity": True})
        except ApiError as e:
            show_error(e)
rk = st.session_state.get("rk")
if rk is None:
    latest, e = safe("/priority-ranking/latest")
    if e:
        st.info(e.payload.get("message")); st.stop()
    rk = {"ranking_run_id": latest["ranking_run_id"], "weights": latest["weights"], "warnings": latest["warnings"],
          "n_ranked": latest["n_ranked"], "n_withheld": latest["n_withheld"], "run_mode": latest["run_mode"],
          "results": [{"rank": r["rank"], "facility_id": r["facility_canonical_id"], "name": r["name"],
                       "facility_type": r["facility_type"], "score": r["score"], "status": r["status"],
                       "evidence_completeness": r["evidence_completeness"], "factors": r["factors"]["factors"],
                       "evidence": r["factors"]["evidence"], "explanation": r["explanation"]} for r in latest["results"]],
          "sensitivity": None}
st.caption(f"Run {rk['ranking_run_id']} · mode {rk['run_mode']} · {rk['n_ranked']} ranked, {rk['n_withheld']} withheld · "
           f"weights {rk['weights']}")
for w in rk.get("warnings", []):
    st.warning(w)
res = rk["results"]
c = st.columns(3)
types = sorted({r["facility_type"] for r in res})
tsel = c[0].multiselect("Facility type", types, default=types)
min_s = c[1].slider("Min score", 0.0, 1.0, 0.0, 0.05)
incl_w = c[2].checkbox("Show withheld", value=False)
rows = [r for r in res if r["facility_type"] in tsel and (r["status"] == "ranked" and (r["score"] or 0) >= min_s
                                                           or incl_w and r["status"] == "withheld")]
flat = pd.DataFrame([{"rank": r["rank"], "facility": r["name"], "type": r["facility_type"], "status": r["status"],
                      "score": r["score"], "completeness": r["evidence_completeness"],
                      **{f: (v.get("value") if isinstance(v, dict) else None) for f, v in r["factors"].items()},
                      "id": r["facility_id"]} for r in rows])
table(flat.to_dict("records"), height=320)
download_df(flat, f"ranking_{rk['ranking_run_id']}.csv", "Download ranked CSV")
ranked = [r for r in rows if r["status"] == "ranked"][:25]
if ranked:
    contrib = pd.DataFrame([{"facility": f"#{r['rank']} {r['name']}", "factor": f, "contribution": v.get("contribution") or 0}
                            for r in ranked for f, v in r["factors"].items()])
    st.plotly_chart(px.bar(contrib, x="contribution", y="facility", color="factor", orientation="h",
                           title="Factor contributions (top 25)").update_layout(yaxis={"categoryorder": "total ascending"},
                                                                               height=600), use_container_width=True)
st.markdown("### Explanation & comparison")
names = {r["facility_id"]: f"#{r['rank']} {r['name']}" if r["rank"] else f"(withheld) {r['name']}" for r in res}
sel = st.multiselect("Select facilities", list(names), format_func=names.get, max_selections=4)
cols = st.columns(max(1, len(sel)))
for col, fid in zip(cols, sel):
    r = next(x for x in res if x["facility_id"] == fid)
    col.markdown(f"**{names[fid]}** ({r['facility_type']})")
    col.write(r["explanation"])
    col.json(r["evidence"], expanded=False)
sens = rk.get("sensitivity")
if sens and "one_at_a_time" in sens:
    st.markdown("### Sensitivity & stability")
    a, b = st.columns(2)
    a.markdown("**One-at-a-time weight perturbation**"); a.dataframe(pd.DataFrame(sens["one_at_a_time"]), use_container_width=True)
    b.markdown("**Monte-Carlo weights (Dirichlet)**"); b.json(sens["monte_carlo"])
    stab = pd.DataFrame(sens["rank_stability"])
    if not stab.empty:
        st.plotly_chart(px.scatter(stab, x="baseline_rank", y="mean_rank", error_y=stab["max_rank"] - stab["mean_rank"],
                                   error_y_minus=stab["mean_rank"] - stab["min_rank"], title="Rank range under weight uncertainty"),
                        use_container_width=True)
elif sens:
    st.info(sens.get("note"))
else:
    st.caption("Sensitivity is computed on recalculation (press 'Recalculate ranking').")
st.markdown("### Audit trail")
hist, _ = safe("/priority-ranking/history")
table(hist or [])
footer()
