#!/usr/bin/env python3
"""Create or update Amdari's Retell AI LLMs and agents safely (idempotent).

Reads:
  - api/agents/admissions.md  (Tobi, begin_message: "Hi, is that {{first_name}}?")
  - api/agents/onboarding.md
  - api/agents/inbound.md
  - api/agents/analysis.json
  - api/knowledge/*.md        (refuses to run with --mode live while any TODO remains)

Prints agent IDs for .env without printing any API keys.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from retell import Retell

API_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = API_DIR.parent
AGENTS_DIR = API_DIR / "agents"
KNOWLEDGE_DIR = API_DIR / "knowledge"

ADMISSIONS_BEGIN_MESSAGE = "Hi, is that {{first_name}}?"
ADMISSIONS_CALL_SCREENING: dict[str, str] = {
    "agent_identity": "Tobi, Amdari's AI assistant",
    "call_purpose": "calling for {{first_name}} about the form they just filled in",
}
ONBOARDING_BEGIN_MESSAGE = (
    "Hi, this is Amdari's AI assistant and this call is recorded. "
    "Am I speaking with {{first_name}}?"
)
ONBOARDING_CALL_SCREENING: dict[str, str] = {
    "agent_identity": "Amdari's AI assistant",
    "call_purpose": "calling for {{first_name}} about their programme",
}
INBOUND_BEGIN_MESSAGE = "Hello, this is Amdari's AI assistant. I'll put you through to the team."
ADMISSIONS_KB_NAME = "Amdari Programmes KB"

DEFAULT_VOICE_ID = "11labs-Amy"
DEFAULT_LLM_MODEL = "gpt-4.1-mini"
MAX_CALL_DURATION_MS = 6 * 60 * 1000
END_CALL_AFTER_SILENCE_MS = 20 * 1000


def _check_knowledge_todos(mode: str) -> None:
    files_with_todo: list[str] = []
    for md in sorted(KNOWLEDGE_DIR.glob("*.md")):
        content = md.read_text(encoding="utf-8")
        if "TODO:" in content:
            files_with_todo.append(md.name)
    if files_with_todo and mode == "live":
        joined = ", ".join(files_with_todo)
        raise SystemExit(
            f"Refusing to run setup_retell.py for live mode while TODO remains in: {joined}"
        )
    if files_with_todo:
        print(
            f"Note: knowledge files still have TODO markers ({', '.join(files_with_todo)}). "
            "Allowed for simulate/test; blocked for live."
        )


def _to_post_call_analysis(fields: list[dict[str, Any]]) -> list[dict[str, Any]]:
    converted: list[dict[str, Any]] = []
    for f in fields:
        item: dict[str, Any] = {
            "name": f["name"],
            "description": f["description"],
            "type": f["type"],
        }
        if f["type"] == "enum":
            item["choices"] = list(f["choices"])
        converted.append(item)
    return converted


def _default_tools(forward_number: str | None = None) -> list[dict[str, Any]]:
    tools: list[dict[str, Any]] = [
        {
            "type": "end_call",
            "name": "end_call",
            "description": "End the call politely once the conversation is finished.",
        }
    ]
    if forward_number:
        tools.append(
            {
                "type": "transfer_call",
                "name": "transfer_to_cloudtalk",
                "description": "Transfer the caller directly to Amdari's team on CloudTalk.",
                "number": forward_number,
            }
        )
    return tools


def _find_agent_by_name(client: Retell, name: str) -> Any | None:
    for agent in client.agent.list():
        if getattr(agent, "agent_name", None) == name:
            return agent
    return None


def _strip_empty_todo_sections(markdown_text: str) -> str:
    sections: list[str] = []
    current_heading: str | None = None
    current_body: list[str] = []

    def _flush() -> None:
        body = "\n".join(current_body).strip()
        if current_heading is None:
            if body:
                sections.append(body)
        elif body:
            sections.append(f"{current_heading}\n\n{body}")

    for line in markdown_text.splitlines():
        if line.startswith("## "):
            _flush()
            current_heading = line
            current_body = []
            continue
        if "todo:" in line.lower():
            continue
        current_body.append(line)
    _flush()
    return "\n\n".join(sections).strip()


def _build_admissions_kb_text() -> str:
    parts: list[str] = []
    for name in ("programmes.md", "clarity.md"):
        path = KNOWLEDGE_DIR / name
        if not path.exists():
            continue
        cleaned = _strip_empty_todo_sections(path.read_text(encoding="utf-8"))
        if cleaned:
            parts.append(cleaned)
    return "\n\n---\n\n".join(parts)


def _upsert_admissions_knowledge_base(client: Retell) -> str | None:
    kb_text = _build_admissions_kb_text()
    if not kb_text:
        return None
    digest = hashlib.sha256(kb_text.encode("utf-8")).hexdigest()[:8]
    source_title = f"{ADMISSIONS_KB_NAME} ({digest})"

    existing_kb = None
    for kb in client.knowledge_base.list():
        if getattr(kb, "knowledge_base_name", None) == ADMISSIONS_KB_NAME:
            existing_kb = kb
            break

    if existing_kb is None:
        created = client.knowledge_base.create(
            knowledge_base_name=ADMISSIONS_KB_NAME,
            knowledge_base_texts=[{"title": source_title, "text": kb_text}],
        )
        return str(created.knowledge_base_id)

    kb_id = str(existing_kb.knowledge_base_id)
    sources = list(getattr(existing_kb, "knowledge_base_sources", None) or [])
    if any(getattr(s, "title", None) == source_title for s in sources):
        return kb_id

    old_source_ids = [
        getattr(src, "source_id", None)
        for src in sources
        if getattr(src, "source_id", None)
    ]
    # Add the new source BEFORE deleting old ones (Retell forbids deleting the last source).
    client.knowledge_base.add_sources(
        kb_id,
        knowledge_base_texts=[{"title": source_title, "text": kb_text}],
    )
    for src_id in old_source_ids:
        client.knowledge_base.delete_source(src_id, knowledge_base_id=kb_id)
    return kb_id


def _upsert_llm(
    client: Retell,
    existing_llm_id: str | None,
    *,
    general_prompt: str,
    begin_message: str,
    general_tools: list[dict[str, Any]],
    knowledge_base_ids: list[str] | None = None,
) -> str:
    payload: dict[str, Any] = {
        "model_config": {
            "type": "cascading",
            "primary": {"model": DEFAULT_LLM_MODEL, "tier": "fast"},
        },
        "general_prompt": general_prompt,
        "begin_message": begin_message,
        "general_tools": general_tools,
    }
    if knowledge_base_ids is not None:
        payload["knowledge_base_ids"] = knowledge_base_ids
    if existing_llm_id:
        client.llm.update(existing_llm_id, **payload)
        return existing_llm_id
    created = client.llm.create(**payload)
    return str(created.llm_id)


def _upsert_agent(
    client: Retell,
    *,
    env_agent_id: str | None,
    agent_name: str,
    prompt_path: Path,
    begin_message: str,
    webhook_url: str,
    voice_id: str,
    analysis_fields: list[dict[str, Any]],
    general_tools: list[dict[str, Any]],
    call_screening_option: dict[str, str] | None = None,
    knowledge_base_ids: list[str] | None = None,
) -> str:
    prompt_text = prompt_path.read_text(encoding="utf-8")
    existing_agent = None
    if env_agent_id:
        try:
            existing_agent = client.agent.retrieve(env_agent_id)
        except Exception:
            existing_agent = None
    if existing_agent is None:
        existing_agent = _find_agent_by_name(client, agent_name)

    existing_llm_id: str | None = None
    if existing_agent is not None:
        engine = getattr(existing_agent, "response_engine", None)
        if engine is not None:
            existing_llm_id = getattr(engine, "llm_id", None)

    llm_id = _upsert_llm(
        client,
        existing_llm_id,
        general_prompt=prompt_text,
        begin_message=begin_message,
        general_tools=general_tools,
        knowledge_base_ids=knowledge_base_ids,
    )

    agent_kwargs: dict[str, Any] = {
        "agent_name": agent_name,
        "voice_id": voice_id,
        "response_engine": {"type": "retell-llm", "llm_id": llm_id},
        "language": "en-GB",
        "webhook_url": webhook_url,
        "max_call_duration_ms": MAX_CALL_DURATION_MS,
        "end_call_after_silence_ms": END_CALL_AFTER_SILENCE_MS,
        "voicemail_option": {"action": {"type": "hangup"}},
    }
    if call_screening_option is not None:
        agent_kwargs["call_screening_option"] = call_screening_option
    if analysis_fields:
        agent_kwargs["post_call_analysis_data"] = _to_post_call_analysis(analysis_fields)

    if existing_agent is not None:
        agent_id = str(existing_agent.agent_id)
        client.agent.update(agent_id, **agent_kwargs)
        return agent_id

    created = client.agent.create(**agent_kwargs)
    return str(created.agent_id)


def main() -> int:
    load_dotenv(REPO_ROOT / ".env")
    parser = argparse.ArgumentParser(description="Create or update Amdari agents in Retell AI")
    parser.add_argument(
        "--mode",
        choices=["simulate", "test", "live"],
        default=os.environ.get("CALL_MODE", "simulate"),
    )
    parser.add_argument("--voice-id", default=os.environ.get("RETELL_VOICE_ID", DEFAULT_VOICE_ID))
    args = parser.parse_args()

    api_key = os.environ.get("RETELL_API_KEY", "").strip()
    if not api_key:
        raise SystemExit("RETELL_API_KEY is missing in .env")

    public_api_url = os.environ.get("PUBLIC_API_URL", "").strip().rstrip("/")
    if not public_api_url:
        raise SystemExit("PUBLIC_API_URL is missing in .env")
    webhook_url = f"{public_api_url}/v1/webhooks/retell"

    _check_knowledge_todos(args.mode)

    analysis = json.loads((AGENTS_DIR / "analysis.json").read_text(encoding="utf-8"))
    forward_number = os.environ.get("CLOUDTALK_FORWARD_NUMBER", "").strip() or None

    client = Retell(api_key=api_key)
    admissions_kb_id = _upsert_admissions_knowledge_base(client)

    admissions_id = _upsert_agent(
        client,
        env_agent_id=os.environ.get("RETELL_ADMISSIONS_AGENT_ID", "").strip() or None,
        agent_name="Amdari Admissions (Tobi)",
        prompt_path=AGENTS_DIR / "admissions.md",
        begin_message=ADMISSIONS_BEGIN_MESSAGE,
        webhook_url=webhook_url,
        voice_id=args.voice_id,
        analysis_fields=analysis.get("admissions", []),
        general_tools=_default_tools(),
        call_screening_option=ADMISSIONS_CALL_SCREENING,
        knowledge_base_ids=[admissions_kb_id] if admissions_kb_id else None,
    )

    onboarding_id = _upsert_agent(
        client,
        env_agent_id=os.environ.get("RETELL_ONBOARDING_AGENT_ID", "").strip() or None,
        agent_name="Amdari Onboarding",
        prompt_path=AGENTS_DIR / "onboarding.md",
        begin_message=ONBOARDING_BEGIN_MESSAGE,
        webhook_url=webhook_url,
        voice_id=args.voice_id,
        analysis_fields=analysis.get("onboarding", []),
        general_tools=_default_tools(),
        call_screening_option=ONBOARDING_CALL_SCREENING,
    )

    inbound_id = _upsert_agent(
        client,
        env_agent_id=os.environ.get("RETELL_INBOUND_AGENT_ID", "").strip() or None,
        agent_name="Amdari Inbound Forwarder",
        prompt_path=AGENTS_DIR / "inbound.md",
        begin_message=INBOUND_BEGIN_MESSAGE,
        webhook_url=webhook_url,
        voice_id=args.voice_id,
        analysis_fields=[],
        general_tools=_default_tools(forward_number=forward_number),
    )

    print("Retell agents synced successfully.")
    print(f"Webhook URL: {webhook_url}")
    if admissions_kb_id:
        print(f"Admissions KB ID: {admissions_kb_id}")
    print(f"RETELL_ADMISSIONS_AGENT_ID={admissions_id}")
    print(f"RETELL_ONBOARDING_AGENT_ID={onboarding_id}")
    print(f"RETELL_INBOUND_AGENT_ID={inbound_id}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
