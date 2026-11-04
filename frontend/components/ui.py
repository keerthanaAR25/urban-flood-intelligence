"""Shared look-and-feel, status badges and error presentation."""
from __future__ import annotations

from typing import Any

import pandas as pd
import streamlit as st

from frontend.components.api import ApiError

PALETTE = {"primary": "#5B2A3C", "accent": "#C0532E", "ok": "#2E7D4F", "warn": "#B7791F", "bad": "#B42318",
           "muted": "#6B625C", "water": "#2B6CB0"}
DISCLAIMER = ("Research prototype — evidence-based decision-support indicators. Not official emergency instructions; "
              "no autonomous dispatch or control.")


def page(title: str, subtitle: str = "") -> None:
    st.set_page_config(page_title=f"UFI · {title}", page_icon="🌊", layout="wide")
    st.markdown(f"""<style>
      .block-container {{padding-top: 1.6rem;}}
      .ufi-badge {{display:inline-block;padding:2px 10px;border-radius:12px;font-size:0.8rem;font-weight:600;color:white;}}
      .ufi-card {{background:#fff;border:1px solid #E6DED3;border-radius:10px;padding:14px 16px;}}
      .ufi-muted {{color:{PALETTE['muted']};font-size:0.85rem;}}
      div[data-testid="stMetricValue"] {{color:{PALETTE['primary']};}}
    </style>""", unsafe_allow_html=True)
    st.markdown(f"## {title}")
    if subtitle:
        st.markdown(f"<span class='ufi-muted'>{subtitle}</span>", unsafe_allow_html=True)


def badge(status: str | None) -> str:
    s = (status or "unknown").lower()
    color = {"up": PALETTE["ok"], "healthy": PALETTE["ok"], "succeeded": PALETTE["ok"], "ready": PALETTE["ok"],
             "degraded": PALETTE["warn"], "partial": PALETTE["warn"], "running": PALETTE["warn"],
             "ready_with_warnings": PALETTE["warn"], "queued": PALETTE["muted"],
             "down": PALETTE["bad"], "failed": PALETTE["bad"], "error": PALETTE["bad"], "missing": PALETTE["bad"],
             "missing_dependency": PALETTE["bad"], "outside_study_area": PALETTE["warn"],
             "unrecognized": PALETTE["muted"]}.get(s, PALETTE["muted"])
    return f"<span class='ufi-badge' style='background:{color}'>{status}</span>"


def show_error(err: ApiError, context: str = "") -> None:
    p = err.payload
    msg = p.get("message") or str(err)
    rem = p.get("remediation")
    st.error(f"{context + ': ' if context else ''}{msg}" + (f"\n\n**Remediation:** {rem}" if rem else ""))


def table(rows: Any, height: int | None = None, key: str | None = None) -> pd.DataFrame:
    df = pd.DataFrame(rows or [])
    if df.empty:
        st.info("No records.")
        return df
    for c in df.columns:
        if df[c].map(lambda v: isinstance(v, (dict, list))).any():
            df[c] = df[c].map(lambda v: str(v)[:300] if isinstance(v, (dict, list)) else v)
    kwargs = {"key": key}
    if height:
        kwargs["height"] = height
    st.dataframe(df, use_container_width=True, **kwargs)
    return df


def download_df(df: pd.DataFrame, name: str, label: str = "Download CSV") -> None:
    if not df.empty:
        st.download_button(label, df.to_csv(index=False).encode("utf-8"), file_name=name, mime="text/csv")


def footer() -> None:
    st.divider()
    st.caption(DISCLAIMER)


def mode_banner() -> None:
    from frontend.components.api import safe
    cfg, _ = safe("/system/config")
    if cfg:
        if cfg["run_mode"] == "sample":
            st.warning("Displayed results were produced in **SAMPLE mode** (bounded subsets). "
                       "Use RUN_MODE=full for final evaluation.")
        else:
            st.caption(f"Run mode: **{cfg['run_mode']}** · data root: `{cfg['data_root']}`")
