"""Page 2 - Dataset Explorer."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import json

import pandas as pd
import streamlit as st

from frontend.components.api import ApiError, post, safe
from frontend.components.ui import badge, download_df, footer, mode_banner, page, show_error, table

page("Dataset Explorer", "Content-based discovery of everything under DATA_ROOT: format, schema, CRS, coverage, readiness")
mode_banner()
if st.button("Re-run dataset discovery"):
    try:
        st.success(f"Discovery job submitted: {post('/datasets/discover', background=True)['job_id']}")
    except ApiError as e:
        show_error(e)
inv, err = safe("/datasets")
if err:
    show_error(err)
    st.stop()
st.caption(f"Data root: `{inv['data_root']}` · generated {inv.get('generated_at')} · "
           f"{inv.get('file_count', 0)} files · {inv.get('total_bytes', 0) / 1e6:,.1f} MB")
st.markdown("### Source readiness")
for src, v in inv["sources"].items():
    with st.expander(f"{src} — {v['status']} ({v['file_count']} files → {v.get('target_database')})"):
        st.markdown(badge(v["status"]), unsafe_allow_html=True)
        for n in v["notes"]:
            st.markdown(f"- {n}")
        if v["issues"]:
            st.warning("Issues: " + "; ".join(map(str, v["issues"][:10])))
files = inv["files"]
st.markdown("### File inventory")
c = st.columns(3)
q = c[0].text_input("Search path")
srcs = sorted({f["source"] for f in files})
sel = c[1].multiselect("Source", srcs)
exts = sorted({f["extension"] for f in files})
ext = c[2].multiselect("Extension", exts)
rows = [f for f in files if (not q or q.lower() in f["path"].lower()) and (not sel or f["source"] in sel)
        and (not ext or f["extension"] in ext)]
df = pd.DataFrame([{"path": f["path"], "source": f["source"], "ext": f["extension"],
                    "size_MB": round(f["size_bytes"] / 1e6, 3), "modified": f["modified_utc"],
                    "in_study_area": (f.get("coverage") or {}).get("in_study_area"),
                    "duplicate_of": f.get("duplicate_of"), "issues": "; ".join(f["info"].get("issues", []))}
                   for f in rows])
table(df.to_dict("records"), height=320)
download_df(df, "inventory.csv", "Download inventory CSV")
st.download_button("Download full inventory JSON", json.dumps(inv, indent=2, default=str).encode(), "inventory.json")
if inv.get("duplicates"):
    st.warning(f"Duplicate file groups (identical SHA-256): {inv['duplicates']}")
st.markdown("### Schema preview")
pick = st.selectbox("File", [f["path"] for f in rows] or ["—"])
f = next((x for x in rows if x["path"] == pick), None)
if f:
    info = f["info"]
    meta = {k: v for k, v in info.items() if k not in ("preview", "head", "sheets", "missing_fraction", "column_labels")}
    st.json(meta, expanded=False)
    if info.get("preview"):
        table(info["preview"])
    if info.get("missing_fraction"):
        mf = pd.DataFrame([{"column": k, "missing_fraction": v} for k, v in info["missing_fraction"].items()])
        st.markdown("**Missing-value fraction (sampled rows)**")
        table(mf.sort_values("missing_fraction", ascending=False).to_dict("records"), height=250)
    if info.get("head"):
        st.code(info["head"][:2000])
    if f.get("coverage"):
        st.markdown("**Geographic coverage check**")
        st.json(f["coverage"])
st.markdown("### Data-quality reports (latest per stage)")
dq, err = safe("/data-quality")
if dq:
    table([{"stage": r["stage"], "source": r["source"], "status": r["status"], "run_mode": r.get("run_mode"),
            **{k: v for k, v in r["counts"].items() if not k.startswith("latency")},
            "issues": "; ".join(f"{i['message']} (x{i['count']})" for i in r["issues"][:5])} for r in dq["stage_reports"]])
footer()
