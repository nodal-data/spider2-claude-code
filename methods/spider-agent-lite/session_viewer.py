"""Streamlit viewer for Claude Code session transcripts captured by run_claude_code_lite.py.

Run:
    streamlit run methods/spider-agent-lite/session_viewer.py

Pick a probeX/ folder (under methods/spider-agent-lite/runs/) and an instance
inside it. Renders the conversation from session.jsonl with proper styling for
text, extended thinking, tool calls, and tool results.
"""

from __future__ import annotations

import json
from pathlib import Path

import streamlit as st

BASELINE_DIR = Path(__file__).resolve().parent
RUNS_ROOT = BASELINE_DIR / "runs"

st.set_page_config(page_title="Spider2 Claude Session Viewer", layout="wide")


def list_runs() -> list[Path]:
    if not RUNS_ROOT.exists():
        return []
    return sorted(
        [p for p in RUNS_ROOT.iterdir() if p.is_dir()],
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )


def list_instances(run_dir: Path) -> list[Path]:
    return sorted(p for p in run_dir.iterdir() if p.is_dir())


@st.cache_data(show_spinner=False)
def load_session(jsonl_path: str) -> list[dict]:
    out = []
    with open(jsonl_path) as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return out


@st.cache_data(show_spinner=False)
def load_text(path: str) -> str | None:
    p = Path(path)
    if not p.exists():
        return None
    try:
        return p.read_text()
    except Exception:
        return None


def render_tool_call(name: str, tool_input: dict) -> None:
    """Render a tool_use block. Special-case Bash so commands are readable."""
    label = f"🔧 {name}"
    cmd = tool_input.get("command")
    if name == "Bash" and isinstance(cmd, str):
        first_line = cmd.splitlines()[0] if cmd else ""
        label = f"🔧 Bash · `{first_line[:80]}`"

    with st.expander(label, expanded=False):
        if name == "Bash" and isinstance(cmd, str):
            desc = tool_input.get("description")
            if desc:
                st.caption(desc)
            st.code(cmd, language="bash")
            extras = {k: v for k, v in tool_input.items() if k not in ("command", "description")}
            if extras:
                st.json(extras, expanded=False)
        elif name in ("Read", "Write", "Edit"):
            fp = tool_input.get("file_path")
            if fp:
                st.caption(f"`{fp}`")
            content = tool_input.get("content") or tool_input.get("new_string")
            if content:
                st.code(content)
            extras = {k: v for k, v in tool_input.items() if k not in ("file_path", "content", "new_string")}
            if extras:
                st.json(extras, expanded=False)
        else:
            st.json(tool_input, expanded=False)


def stringify_tool_result(content) -> str:
    """tool_result.content can be a string or a list of {type:text, text:...} blocks."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, dict):
                if item.get("type") == "text":
                    parts.append(item.get("text", ""))
                else:
                    parts.append(json.dumps(item))
            else:
                parts.append(str(item))
        return "\n".join(parts)
    return str(content)


def render_tool_result(content) -> None:
    text = stringify_tool_result(content)
    preview = text.strip().splitlines()
    summary = preview[0][:80] if preview else "(empty)"
    line_count = len(preview)
    label = f"📤 tool result · {line_count} line{'s' if line_count != 1 else ''} · `{summary}`"
    with st.expander(label, expanded=False):
        st.code(text or "(empty)")


def render_message(entry: dict) -> None:
    role = entry.get("type")  # 'user' | 'assistant'
    if role not in ("user", "assistant"):
        return
    msg = entry.get("message", {})
    content = msg.get("content")

    # Plain string content (typical for the very first user prompt)
    if isinstance(content, str):
        with st.chat_message(role):
            st.markdown(content)
        return

    if not isinstance(content, list):
        return

    with st.chat_message(role):
        for block in content:
            if not isinstance(block, dict):
                continue
            btype = block.get("type")
            if btype == "text":
                st.markdown(block.get("text", ""))
            elif btype == "thinking":
                with st.expander("💭 thinking", expanded=False):
                    st.markdown(block.get("thinking", ""))
            elif btype == "tool_use":
                render_tool_call(block.get("name", "?"), block.get("input", {}) or {})
            elif btype == "tool_result":
                render_tool_result(block.get("content"))
            else:
                st.caption(f"_(unhandled block type: {btype})_")
                st.json(block, expanded=False)


# ─── Sidebar: pick run + instance ────────────────────────────────────────
st.sidebar.title("Spider2 sessions")

runs = list_runs()
if not runs:
    st.sidebar.warning(f"No runs found under {RUNS_ROOT}")
    st.stop()

run_labels = [r.name for r in runs]
selected_run_name = st.sidebar.selectbox("Run", run_labels, index=0)
run_dir = RUNS_ROOT / selected_run_name

instances = list_instances(run_dir)
instance_labels = [p.name for p in instances]
if not instance_labels:
    st.sidebar.warning("No instance subdirectories in this run.")
    st.stop()

selected_instance = st.sidebar.selectbox("Instance", instance_labels, index=0)
instance_dir = run_dir / selected_instance

session_path = instance_dir / "session.jsonl"
trajectory_path = instance_dir / "trajectory.json"
question_path = instance_dir / "question.md"
csv_path = instance_dir / f"{selected_instance}.csv"
sql_path = instance_dir / f"{selected_instance}.sql"

st.sidebar.markdown("---")
st.sidebar.caption(f"`{instance_dir}`")
if not session_path.exists():
    st.sidebar.error("session.jsonl missing — re-run with `--debug`.")

# ─── Main area ────────────────────────────────────────────────────────────
st.title(f"{selected_instance} · {selected_run_name}")

# Top metadata bar from trajectory.json
traj_text = load_text(str(trajectory_path))
if traj_text:
    try:
        traj = json.loads(traj_text)
        cols = st.columns(4)
        cols[0].metric("Duration", f"{traj.get('duration_ms', 0)/1000:.1f}s")
        cols[1].metric("Turns", traj.get("num_turns", "—"))
        cost = traj.get("total_cost_usd")
        cols[2].metric("Cost", f"${cost:.4f}" if isinstance(cost, (int, float)) else "—")
        cols[3].metric("Stop reason", traj.get("stop_reason", "—"))
    except json.JSONDecodeError:
        pass

# Tabs: Chat / Question / Outputs / Raw JSON
tab_chat, tab_question, tab_outputs, tab_raw = st.tabs(
    ["💬 Chat", "❓ Question", "📊 Outputs", "🗂 Raw"]
)

with tab_chat:
    if not session_path.exists():
        st.warning("No `session.jsonl` in this instance folder. Re-run with `--debug`.")
    else:
        entries = load_session(str(session_path))
        chat_entries = [e for e in entries if e.get("type") in ("user", "assistant")]
        st.caption(f"{len(chat_entries)} chat turn(s) · {len(entries)} total events")
        for entry in chat_entries:
            render_message(entry)

with tab_question:
    qtext = load_text(str(question_path))
    if qtext:
        st.markdown(qtext)
    else:
        st.info("No question.md in this folder.")

with tab_outputs:
    col_csv, col_sql = st.columns(2)
    with col_csv:
        st.subheader(f"{selected_instance}.csv")
        ctext = load_text(str(csv_path))
        if ctext:
            try:
                import pandas as pd  # already a project dep
                from io import StringIO
                df = pd.read_csv(StringIO(ctext))
                st.dataframe(df, use_container_width=True)
            except Exception:
                st.code(ctext, language="csv")
        else:
            st.warning("No CSV output produced.")
    with col_sql:
        st.subheader(f"{selected_instance}.sql")
        stext = load_text(str(sql_path))
        if stext:
            st.code(stext, language="sql")
        else:
            st.warning("No SQL output produced.")

with tab_raw:
    if traj_text:
        st.subheader("trajectory.json")
        try:
            st.json(json.loads(traj_text), expanded=False)
        except json.JSONDecodeError:
            st.code(traj_text)
    if session_path.exists():
        st.subheader("session.jsonl (first 5 entries)")
        entries = load_session(str(session_path))
        st.json(entries[:5], expanded=False)
