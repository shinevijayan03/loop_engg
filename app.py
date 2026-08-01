"""Streamlit observability dashboard for the Loop Engineering harness."""

from __future__ import annotations

from pathlib import Path

import streamlit as st
from dotenv import load_dotenv

from src.agent_loop import AgentLoop, build_adapter
from src.parser import ConfigError, LoopConfig, load_config, parse_markdown_config
from src.runtime import RunController
from src.state_manager import StateManager

load_dotenv()

ROOT = Path(__file__).resolve().parent
DEFAULT_CONFIG_PATH = ROOT / "config" / "loop_harness_config.md"
ENGINE_LABELS = {
    "Mock Agent": "mock",
    "Claude Code CLI": "claude_code",
    "Custom API": "custom_api",
}

st.set_page_config(
    page_title="Loop Engineering Control Room",
    page_icon="↻",
    layout="wide",
    initial_sidebar_state="expanded",
)

st.markdown(
    """
    <style>
    :root { --loop-lime: #c9ff53; --loop-ink: #11150f; --loop-muted: #778071; }
    .stApp { background: linear-gradient(135deg, #f7f8f3 0%, #eef2e7 100%); }
    [data-testid="stSidebar"] { background: #11150f; color: #f4f7ef; }
    [data-testid="stSidebar"] h1, [data-testid="stSidebar"] h2,
    [data-testid="stSidebar"] h3, [data-testid="stSidebar"] h4,
    [data-testid="stSidebar"] label p, [data-testid="stSidebar"] [data-testid="stCaptionContainer"]
      { color: #f4f7ef; }
    [data-testid="stSidebar"] textarea, [data-testid="stSidebar"] input,
    [data-testid="stSidebar"] [data-baseweb="select"] * { color: #11150f !important; }
    [data-testid="stSidebar"] [data-testid="stFileUploaderDropzone"] * { color: #3e473a !important; }
    .loop-kicker { color: #5d6857; font-size: .78rem; letter-spacing: .16em; font-weight: 800; }
    .loop-title { font-size: clamp(2.3rem, 6vw, 5.4rem); line-height: .93; letter-spacing: -.065em;
      color: var(--loop-ink); font-weight: 820; margin: .15rem 0 1rem; max-width: 900px; }
    .loop-title em { color: #668a1e; font-style: normal; }
    .loop-subtitle { color: #50594c; max-width: 760px; font-size: 1.05rem; margin-bottom: 2rem; }
    .phase-strip { display: grid; grid-template-columns: repeat(4, 1fr); gap: .55rem; margin: 1rem 0 1.7rem; }
    .phase { border: 1px solid #ccd3c5; background: rgba(255,255,255,.72); padding: .7rem .8rem;
      border-radius: .55rem; font-size: .76rem; letter-spacing: .08em; font-weight: 750; color: #323b2e; }
    .phase span { color: #7ca526; margin-right: .4rem; }
    [data-testid="stMetric"] { background: rgba(255,255,255,.82); border: 1px solid #d7ddcf;
      padding: 1rem 1.1rem; border-radius: .75rem; box-shadow: 0 10px 35px rgba(45,55,38,.06); }
    [data-testid="stStatusWidget"] { border-color: #b5c09f; }
    .status-line { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; background: #11150f;
      color: var(--loop-lime); padding: .85rem 1rem; border-radius: .5rem; }
    @media (max-width: 760px) { .phase-strip { grid-template-columns: 1fr 1fr; } }
    </style>
    """,
    unsafe_allow_html=True,
)


def config_from_sidebar() -> LoopConfig:
    st.sidebar.markdown("## Harness contract")
    uploaded = st.sidebar.file_uploader("Markdown configuration", type=["md"])
    try:
        if uploaded is not None:
            return parse_markdown_config(uploaded.getvalue().decode("utf-8"), source=uploaded.name)
        return load_config(DEFAULT_CONFIG_PATH)
    except (ConfigError, UnicodeDecodeError) as exc:
        st.sidebar.error(str(exc))
        st.stop()


def result_metrics(result: dict | None, events: list[dict]) -> tuple[int, float, int]:
    if result:
        return (
            int(result.get("iterations", 0)),
            float(result.get("cumulative_cost_usd", 0.0)),
            int(result.get("active_context_tokens", 0)),
        )
    iterations = max((int(event.get("iteration", 0)) for event in events), default=0)
    active = 0
    for event in events:
        active = int(event.get("details", {}).get("active_tokens", active))
    return iterations, 0.0, active


if "controller" not in st.session_state:
    st.session_state.controller = RunController()
if "review_handled" not in st.session_state:
    st.session_state.review_handled = False

controller: RunController = st.session_state.controller
config = config_from_sidebar()

default_engine = next(
    (label for label, value in ENGINE_LABELS.items() if value == config.agent.provider), "Mock Agent"
)
engine_label = st.sidebar.selectbox(
    "Agent engine", list(ENGINE_LABELS), index=list(ENGINE_LABELS).index(default_engine)
)
task = st.sidebar.text_area(
    "Task for the agent",
    value="Complete a deterministic mock orchestration run.",
    height=110,
)

st.sidebar.markdown("#### Loaded limits")
st.sidebar.caption(
    f"{config.limits.max_loops} loops · ${config.limits.max_cost_usd:.2f} · "
    f"{config.limits.max_tokens:,} tokens · compact every {config.context.compaction_every}"
)

events, result, error, running = controller.snapshot()
start_col, stop_col = st.sidebar.columns(2)
if start_col.button("Start loop", type="primary", use_container_width=True, disabled=running):
    selected = ENGINE_LABELS[engine_label]
    config = config.model_copy(update={"agent": config.agent.model_copy(update={"provider": selected})})
    loop = AgentLoop(
        config,
        adapter=build_adapter(config),
        cwd=ROOT,
        state_manager=StateManager(ROOT / ".orchestrator" / "state.json"),
        event_callback=controller.add_event,
    )
    st.session_state.review_handled = False
    controller.start(loop, task)
    st.rerun()
if stop_col.button("Emergency stop", use_container_width=True, disabled=not running):
    controller.stop_event.set()
    st.sidebar.warning("Stop requested. The current bounded operation will finish before exit.")

st.markdown('<div class="loop-kicker">DETERMINISTIC AGENT OPERATIONS</div>', unsafe_allow_html=True)
st.markdown('<div class="loop-title">Build the loop.<br><em>Bound the agent.</em></div>', unsafe_allow_html=True)
st.markdown(
    '<div class="loop-subtitle">A Markdown-owned control plane for Act → Observe → Verify → Retry cycles, '
    'with hard limits, payload boundaries, and review gates you can see.</div>',
    unsafe_allow_html=True,
)
st.markdown(
    '<div class="phase-strip"><div class="phase"><span>01</span> ACT</div>'
    '<div class="phase"><span>02</span> OBSERVE</div><div class="phase"><span>03</span> VERIFY</div>'
    '<div class="phase"><span>04</span> RETRY / EXIT</div></div>',
    unsafe_allow_html=True,
)


@st.fragment(run_every=0.5 if running else None)
def live_panel() -> None:
    live_events, live_result, live_error, live_running = controller.snapshot()
    # The fragment can observe worker completion before the rest of the app is
    # rerun. Refresh the full app once so sidebar controls leave their running
    # state and the finished result is rendered from a stable snapshot.
    if running and not live_running:
        st.rerun(scope="app")
    iteration, cost, active_tokens = result_metrics(live_result, live_events)
    metric_a, metric_b, metric_c, metric_d = st.columns(4)
    metric_a.metric("Iteration", f"{iteration} / {config.limits.max_loops}")
    metric_b.metric("Token spending", f"${cost:.4f}")
    metric_c.metric("Active context", f"{active_tokens:,} tok")
    metric_d.metric("Run state", "RUNNING" if live_running else (live_result or {}).get("status", "IDLE"))

    left, right = st.columns([1.45, 1], gap="large")
    with left:
        st.markdown("### Live execution trace")
        if not live_events:
            st.info("Ready. Start the loop to stream deterministic phase events.")
        for event in reversed(live_events[-20:]):
            label = f"{event['phase']} · {event['status']} · iteration {event['iteration']}"
            with st.expander(label, expanded=event is live_events[-1]):
                st.write(event["message"])
                if event.get("details"):
                    st.json(event["details"])
    with right:
        st.markdown("### Context rot visualizer")
        history = (live_result or {}).get("token_history", [])
        if history:
            st.line_chart({"Active context tokens": history}, height=250)
        else:
            st.caption("Token accumulation and compaction will appear here.")
        st.markdown("### Verifier evidence")
        verifier_results = (live_result or {}).get("verifier_results", [])
        if verifier_results:
            for verification in verifier_results:
                icon = "✓" if verification["passed"] else "×"
                st.write(f"{icon} **{verification['name']}** · {verification['duration_seconds']:.2f}s")
        else:
            st.caption("No verifier result yet.")

    if live_error:
        st.error(live_error)
    if live_result:
        st.markdown(f'<div class="status-line">{live_result["status_line"]}</div>', unsafe_allow_html=True)


live_panel()


@st.dialog("Developer review required", width="large")
def review_dialog(pending: dict) -> None:
    st.warning(pending.get("message", "A human escalation policy fired."))
    st.json({key: value for key, value in pending.items() if key != "message"})
    guidance = st.text_area("Guidance for the next run", placeholder="State the safe boundary or revised instruction…")
    approve, reject, guide = st.columns(3)
    manager = StateManager(ROOT / ".orchestrator" / "state.json")
    if approve.button("Approve", type="primary", use_container_width=True):
        manager.record_review("approved")
        st.session_state.review_handled = True
        st.rerun()
    if reject.button("Reject", use_container_width=True):
        manager.record_review("rejected")
        st.session_state.review_handled = True
        st.rerun()
    if guide.button("Provide guidance", use_container_width=True, disabled=not guidance.strip()):
        manager.record_review("guidance", guidance.strip())
        st.session_state.review_handled = True
        st.rerun()


events, result, error, running = controller.snapshot()
if result and result.get("pending_escalation") and not st.session_state.review_handled:
    review_dialog(result["pending_escalation"])
