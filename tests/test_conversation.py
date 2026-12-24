from __future__ import annotations


def test_history_round_trip_and_truncation(monkeypatch):
    from core import conversation

    conversation.reset_local_store()
    monkeypatch.setattr(conversation, "REDIS_URL", "")
    monkeypatch.setattr(conversation, "CONVERSATION_MAX_TURNS", 2)

    for index in range(3):
        conversation.remember_exchange("521234567890", f"q{index}", f"a{index}")

    assert conversation.get_history("521234567890") == [
        {"role": "user", "content": "q1"},
        {"role": "assistant", "content": "a1"},
        {"role": "user", "content": "q2"},
        {"role": "assistant", "content": "a2"},
    ]
    assert conversation.get_history("other") == []


def test_history_expires_and_can_be_forgotten(monkeypatch):
    from core import conversation

    conversation.reset_local_store()
    monkeypatch.setattr(conversation, "REDIS_URL", "")

    conversation.remember_exchange("521234567890", "hi", "hello")
    conversation.forget("521234567890")
    assert conversation.get_history("521234567890") == []

    monkeypatch.setattr(conversation, "CONVERSATION_TTL_SECONDS", -1)
    conversation.remember_exchange("521234567890", "hi", "hello")
    assert conversation.get_history("521234567890") == []


def test_history_disabled_when_turns_zero(monkeypatch):
    from core import conversation

    conversation.reset_local_store()
    monkeypatch.setattr(conversation, "REDIS_URL", "")
    monkeypatch.setattr(conversation, "CONVERSATION_MAX_TURNS", 0)

    conversation.remember_exchange("521234567890", "hi", "hello")
    assert conversation.get_history("521234567890") == []


def test_ai_messages_include_history_starting_with_user():
    from bot import ai_responder

    messages = ai_responder._build_messages(
        "and lips?",
        [
            {"role": "assistant", "content": "orphan"},
            {"role": "user", "content": "price?"},
            {"role": "assistant", "content": "135 MXN per unit"},
        ],
    )

    assert messages == [
        {"role": "user", "content": "price?"},
        {"role": "assistant", "content": "135 MXN per unit"},
        {"role": "user", "content": "and lips?"},
    ]


def test_knowledge_base_is_in_system_prompt(content_file):
    from bot import ai_responder

    knowledge = ai_responder._build_knowledge_base()

    assert "How much does Botox/Dysport cost?" in knowledge
