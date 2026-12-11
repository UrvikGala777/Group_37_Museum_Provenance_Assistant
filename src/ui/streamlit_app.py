import uuid
import httpx
import streamlit as st

API_BASE_URL = "http://127.0.0.1:8000"

st.set_page_config(page_title="Museum Provenance Assistant", page_icon="🏛️", layout="centered")
st.title("🏛️ Museum Provenance & Conservation Assistant")
st.caption("BITS Pilani WILP | AIMLCZG521 | Group 37 — Phase I")

if "session_id" not in st.session_state:
    st.session_state.session_id = f"sess-{uuid.uuid4().hex[:8]}"
if "messages" not in st.session_state:
    st.session_state.messages = []
if "active_artifact" not in st.session_state:
    st.session_state.active_artifact = None

with st.sidebar:
    st.subheader("Session Context")
    st.text(f"Session ID: {st.session_state.session_id}")
    st.text(f"Active Artifact: {st.session_state.active_artifact or 'None'}")
    if st.button("Reset Session"):
        try:
            httpx.delete(f"{API_BASE_URL}/session/{st.session_state.session_id}", timeout=5.0)
        except Exception:
            pass
        st.session_state.messages = []
        st.session_state.active_artifact = None
        st.rerun()

STATUS_BADGES = {
    "SUCCESS": "🟢 SUCCESS",
    "PENDING_APPROVAL": "🟡 PENDING_APPROVAL",
    "SIMULATED": "🔵 SIMULATED",
    "FAILED": "🔴 FAILED",
}

for msg in st.session_state.messages:
    with st.chat_message(msg["role"]):
        if msg.get("action_status"):
            st.markdown(f"**Status:** {STATUS_BADGES.get(msg['action_status'], msg['action_status'])}")
        st.markdown(msg["content"])

if prompt := st.chat_input("Ask about ART-1042, ART-2085, or ART-3110..."):
    st.session_state.messages.append({"role": "user", "content": prompt})
    with st.chat_message("user"):
        st.markdown(prompt)

    with st.chat_message("assistant"):
        with st.spinner("Consulting catalogue & Gemini..."):
            try:
                resp = httpx.post(
                    f"{API_BASE_URL}/chat",
                    json={"session_id": st.session_state.session_id, "message": prompt},
                    timeout=90.0,
                )
                resp.raise_for_status()
                data = resp.json()
                st.session_state.active_artifact = data.get("active_artifact_id")
                status = data.get("action_status")
                reply = data.get("reply", "")

                if status:
                    st.markdown(f"**Status:** {STATUS_BADGES.get(status, status)}")
                st.markdown(reply)

                st.session_state.messages.append(
                    {"role": "assistant", "content": reply, "action_status": status}
                )
            except Exception as exc:
                err = f"Could not reach FastAPI backend at {API_BASE_URL}: {exc}"
                st.error(err)
                st.session_state.messages.append(
                    {"role": "assistant", "content": err, "action_status": "FAILED"}
                )
