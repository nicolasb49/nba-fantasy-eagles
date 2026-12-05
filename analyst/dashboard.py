"""Streamlit chat for the read-only fantasy analyst."""
from hashlib import sha256
import re
from urllib.parse import urlsplit

import streamlit as st

from .chat import MAX_QUESTION, answer
from .provider import ProviderError, configuration
from .tools import Evidence, local_time, registry


def plain_markdown(text):
    # Evidence may include ESPN display names. Render them as text, including markup characters.
    return re.sub(r"([\\`*_{}\[\]<>#+.!|~-])", r"\\\1", str(text)).replace("\n", " ")


def show_turn(turn):
    if turn.notice:
        st.markdown(plain_markdown(turn.notice))
    for fact in turn.findings:
        st.markdown(f"**{plain_markdown(fact.title)}**")
        st.markdown("\n".join(f"- {plain_markdown(line)}" for line in fact.lines))
        source = f"{fact.source} · {local_time(fact.observed_at)}" if fact.observed_at else fact.source
        st.caption(plain_markdown(source))
        if fact.caveat:
            st.caption(plain_markdown(fact.caveat))
    if turn.tools:
        tools = " · ".join(name.replace("_", " ") for name in dict.fromkeys(turn.tools))
        st.caption(plain_markdown(f"Tools used · {tools}"))


def show_analyst(data, db_path, forecast_dir):
    st.subheader("Fantasy Analyst")
    try:
        provider = configuration()
    except ProviderError as exc:
        st.info(str(exc))
        return
    endpoint = urlsplit(provider.base_url).hostname
    mode = f"External provider · {endpoint}" if provider.external else "Local Ollama"
    st.caption(plain_markdown(f"{mode} · {provider.model}"))
    identity = sha256(f"{provider.kind}|{provider.base_url}|{provider.model}".encode()).hexdigest()[:16]
    if provider.external:
        consent = st.checkbox(
            f"Send this chat and the selected league evidence to {endpoint}",
            key=f"analyst_external_{identity}",
        )
        if not consent:
            return

    if st.session_state.get("analyst_identity") != identity:
        st.session_state["analyst_identity"] = identity
        st.session_state["analyst_turns"] = []
    turns = st.session_state["analyst_turns"]
    if turns and st.button("Clear conversation", key="clear_analyst"):
        turns.clear()
    if not turns:
        st.write("Ask about your lineup, a player’s injury, a streaming plan, a trade or the playoffs.")
        st.caption("Try “What if I wait until tomorrow to stream?” or “Which players are worth holding for the playoffs?”")
    for turn in turns:
        with st.chat_message("user"):
            st.text(turn.question)
        with st.chat_message("assistant"):
            show_turn(turn)
    question = st.chat_input("Ask the Fantasy Analyst", max_chars=MAX_QUESTION, key="analyst_question")
    if question:
        with st.chat_message("user"):
            st.text(question)
        with st.chat_message("assistant"):
            with st.spinner("Checking the fantasy evidence…"):
                evidence = Evidence(data, db_path, forecast_dir)
                turn = answer(question, turns, provider, registry(evidence))
            show_turn(turn)
        turns.append(turn)
        del turns[:-12]
