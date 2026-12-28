from __future__ import annotations

from types import SimpleNamespace

import requests

from tests.support import make_app_modules


def _make_app(monkeypatch=None):
    """Build a fresh Flask app for one test via the application factory.

    Returns (app_module, flask_app). Module-level monkeypatches go on
    app_module; HTTP requests go through flask_app.test_client().
    """
    app_module, flask_app = make_app_modules()

    if monkeypatch is not None:
        monkeypatch.setattr(app_module, "verify_meta_signature", lambda: True)
        monkeypatch.setattr(app_module, "allow_phone_message", lambda _phone: True)
        monkeypatch.setattr(app_module, "TEAM_NOTIFY_PHONE", "")

    return app_module, flask_app


def test_root_and_health_routes(content_file):
    _app_module, flask_app = _make_app()
    client = flask_app.test_client()

    assert client.get("/").status_code == 200
    response = client.get("/health")
    assert response.status_code == 200
    assert response.get_json()["components"]["anthropic"] == "ok"


def test_privacy_notice_page_contains_lfpdppp_operational_sections(content_file):
    _app_module, flask_app = _make_app()

    response = flask_app.test_client().get("/privacy")
    body = response.data.decode("utf-8")

    assert response.status_code == 200
    assert "Privacy Notice" in body
    assert "Aviso de Privacidad" in body
    assert "ARCO" in body
    assert "Meta Platforms" in body
    assert "Railway Corporation" in body
    assert "Anthropic PBC" in body
    assert "Subprocessors" in body
    assert "local FAQ does not" in body
    assert "text of your WhatsApp message" in body
    assert "Sensitive personal data" in body
    assert "aesthetic procedures" in body
    assert "Ally@TulumBotox.com" in body


def test_health_reports_postgres_degraded(content_file, monkeypatch):
    import core.routes as health_routes

    _app_module, flask_app = _make_app()

    monkeypatch.setattr(health_routes, "INBOX_ENABLED", True)
    monkeypatch.setattr(health_routes, "INBOX_DATABASE_URL", "postgresql://x")
    monkeypatch.setattr(health_routes, "REDIS_URL", "")
    monkeypatch.setattr(
        health_routes,
        "get_db_pool",
        lambda _url: (_ for _ in ()).throw(RuntimeError("down")),
    )

    response = flask_app.test_client().get("/health")
    body = response.get_json()

    assert response.status_code == 503
    assert body["status"] == "degraded"
    assert body["components"]["postgres"] == "degraded"


def test_webhook_verify_success(content_file, monkeypatch):
    app_module, flask_app = _make_app()
    monkeypatch.setattr(app_module, "VERIFY_TOKEN", "test-token")
    client = flask_app.test_client()

    response = client.get(
        "/webhook?hub.mode=subscribe&hub.verify_token=test-token&hub.challenge=12345"
    )

    assert response.status_code == 200
    assert response.data.decode() == "12345"


def test_webhook_verify_forbidden(content_file, monkeypatch):
    app_module, flask_app = _make_app()
    monkeypatch.setattr(app_module, "VERIFY_TOKEN", "test-token")
    client = flask_app.test_client()

    assert client.get("/webhook").status_code == 403
    assert (
        client.get(
            "/webhook?hub.mode=subscribe&hub.verify_token=wrong&hub.challenge=12345"
        ).status_code
        == 403
    )


def test_post_non_json_returns_415(content_file, monkeypatch):
    app_module, flask_app = _make_app(monkeypatch)
    client = flask_app.test_client()

    response = client.post("/webhook", data="not json", content_type="text/plain")

    assert response.status_code == 415
    assert response.get_json()["status"] == "unsupported content type"


def test_post_empty_json_returns_400(content_file, monkeypatch):
    app_module, flask_app = _make_app(monkeypatch)
    client = flask_app.test_client()

    response = client.post("/webhook", json={})

    assert response.status_code == 400
    assert response.get_json()["status"] == "no data"


def test_post_status_update_returns_no_messages(content_file, monkeypatch):
    app_module, flask_app = _make_app(monkeypatch)
    client = flask_app.test_client()

    response = client.post(
        "/webhook", json={"entry": [{"changes": [{"value": {"statuses": [{"id": "1"}]}}]}]}
    )

    assert response.status_code == 200
    assert response.get_json()["status"] == "no messages"


def test_post_invalid_webhook_schema_returns_400(content_file, monkeypatch):
    app_module, flask_app = _make_app(monkeypatch)
    client = flask_app.test_client()

    response = client.post(
        "/webhook", json={"entry": [{"changes": [{"value": {"messages": "bad"}}]}]}
    )

    assert response.status_code == 400
    assert response.get_json()["status"] == "invalid payload"


def test_text_message_uses_faq_and_sends_response(content_file, monkeypatch):
    app_module, flask_app = _make_app(monkeypatch)
    sent = []

    def fake_send(to_phone, text):
        sent.append((to_phone, text))
        return SimpleNamespace(status_code=200)

    monkeypatch.setattr(app_module, "send_whatsapp_message", fake_send)

    client = flask_app.test_client()
    response = client.post(
        "/webhook",
        json={
            "entry": [
                {
                    "changes": [
                        {
                            "value": {
                                "contacts": [{"profile": {"name": "Test User"}}],
                                "messages": [
                                    {"from": "37368826828", "type": "text", "text": {"body": "hi"}}
                                ],
                            }
                        }
                    ]
                }
            ]
        },
    )

    assert response.status_code == 200
    assert sent == [("37368826828", "Hey there! Welcome to Tulum Botox.")]


def test_first_contact_adds_privacy_notice_to_faq_response(content_file, monkeypatch):
    app_module, flask_app = _make_app(monkeypatch)
    sent = []

    monkeypatch.setattr(app_module, "is_first_contact", lambda _sender: True)
    monkeypatch.setattr(
        app_module,
        "send_whatsapp_message",
        lambda to_phone, text: sent.append((to_phone, text)),
    )

    response = flask_app.test_client().post(
        "/webhook",
        json={
            "entry": [
                {
                    "changes": [
                        {
                            "value": {
                                "contacts": [{"profile": {"name": "Test User"}}],
                                "messages": [
                                    {"from": "37368826828", "type": "text", "text": {"body": "hi"}}
                                ],
                            }
                        }
                    ]
                }
            ]
        },
    )

    assert response.status_code == 200
    assert sent == [
        (
            "37368826828",
            "Hey there! Welcome to Tulum Botox.\n\n"
            "By chatting with us, you agree to our Privacy Notice: "
            "https://www.tulumbotox.com/privacy",
        )
    ]


def test_returning_contact_does_not_add_privacy_notice(content_file, monkeypatch):
    app_module, flask_app = _make_app(monkeypatch)
    sent = []

    monkeypatch.setattr(app_module, "is_first_contact", lambda _sender: False)
    monkeypatch.setattr(
        app_module,
        "send_whatsapp_message",
        lambda to_phone, text: sent.append((to_phone, text)),
    )

    response = flask_app.test_client().post(
        "/webhook",
        json={
            "entry": [
                {
                    "changes": [
                        {
                            "value": {
                                "contacts": [{"profile": {"name": "Test User"}}],
                                "messages": [
                                    {"from": "37368826828", "type": "text", "text": {"body": "hi"}}
                                ],
                            }
                        }
                    ]
                }
            ]
        },
    )

    assert response.status_code == 200
    assert sent == [("37368826828", "Hey there! Welcome to Tulum Botox.")]


def test_text_message_falls_back_to_ai(content_file, monkeypatch):
    app_module, flask_app = _make_app(monkeypatch)
    sent = []

    monkeypatch.setattr(app_module, "find_best_faq_match", lambda text: None)
    monkeypatch.setattr(
        app_module, "get_ai_response", lambda text, sender_name="", history=None: "AI answer"
    )
    monkeypatch.setattr(
        app_module, "send_whatsapp_message", lambda to_phone, text: sent.append((to_phone, text))
    )

    client = flask_app.test_client()
    response = client.post(
        "/webhook",
        json={
            "entry": [
                {
                    "changes": [
                        {
                            "value": {
                                "contacts": [{"profile": {"name": "Test User"}}],
                                "messages": [
                                    {
                                        "from": "37368826828",
                                        "type": "text",
                                        "text": {"body": "unknown question"},
                                    }
                                ],
                            }
                        }
                    ]
                }
            ]
        },
    )

    assert response.status_code == 200
    assert sent == [
        (
            "37368826828",
            "AI answer\n\n_This is an automated assistant. Reply HUMAN to speak with our team._",
        )
    ]


def test_sensitive_faq_miss_routes_to_human_without_ai_and_redacts_storage(
    content_file,
    monkeypatch,
):
    from inbox import service as inbox_service

    app_module, flask_app = _make_app(monkeypatch)
    sent = []
    stored = []

    monkeypatch.setattr(app_module, "find_best_faq_match", lambda text: None)
    monkeypatch.setattr(
        app_module,
        "get_ai_response",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("AI called")),
    )
    monkeypatch.setattr(
        app_module,
        "send_whatsapp_message",
        lambda to_phone, text: sent.append((to_phone, text)),
    )
    monkeypatch.setattr(
        inbox_service,
        "store_incoming_message",
        lambda *args: stored.append(args),
    )

    response = flask_app.test_client().post(
        "/webhook",
        json={
            "entry": [
                {
                    "changes": [
                        {
                            "value": {
                                "contacts": [{"profile": {"name": "Test User"}}],
                                "messages": [
                                    {
                                        "from": "37368826828",
                                        "type": "text",
                                        "text": {
                                            "body": "I am pregnant and want Botox",
                                        },
                                    }
                                ],
                            }
                        }
                    ]
                }
            ]
        },
    )

    assert response.status_code == 200
    assert sent == [("37368826828", "Human EN: A team member will get back to you.")]
    assert stored
    assert stored[0][3] == "text_sensitive_redacted"
    assert stored[0][4] == "[sensitive message redacted: category=medical_safety]"
    assert "pregnant" not in stored[0][4]
    assert "Botox" not in stored[0][4]


def test_aesthetic_faq_miss_routes_to_human_without_ai(content_file, monkeypatch):
    from inbox import service as inbox_service

    app_module, flask_app = _make_app(monkeypatch)
    sent = []
    stored = []

    monkeypatch.setattr(app_module, "find_best_faq_match", lambda text: None)
    monkeypatch.setattr(
        app_module,
        "get_ai_response",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("AI called")),
    )
    monkeypatch.setattr(
        app_module,
        "send_whatsapp_message",
        lambda to_phone, text: sent.append((to_phone, text)),
    )
    monkeypatch.setattr(
        inbox_service,
        "store_incoming_message",
        lambda *args: stored.append(args),
    )

    response = flask_app.test_client().post(
        "/webhook",
        json={
            "entry": [
                {
                    "changes": [
                        {
                            "value": {
                                "contacts": [{"profile": {"name": "Test User"}}],
                                "messages": [
                                    {
                                        "from": "37368826828",
                                        "type": "text",
                                        "text": {"body": "I want HarmonyCa for my face"},
                                    }
                                ],
                            }
                        }
                    ]
                }
            ]
        },
    )

    assert response.status_code == 200
    assert sent == [("37368826828", "Human EN: A team member will get back to you.")]
    assert stored[0][3] == "text_sensitive_redacted"
    assert stored[0][4] == ("[sensitive message redacted: category=aesthetic_consultation]")
    assert "HarmonyCa" not in stored[0][4]


def test_ai_human_handoff_fallback_does_not_add_disclosure(content_file, monkeypatch):
    app_module, flask_app = _make_app(monkeypatch)
    sent = []

    monkeypatch.setattr(app_module, "find_best_faq_match", lambda text: None)
    monkeypatch.setattr(
        app_module,
        "get_ai_response",
        lambda text, sender_name="", history=None: "Human EN: A team member will get back to you.",
    )
    monkeypatch.setattr(
        app_module, "send_whatsapp_message", lambda to_phone, text: sent.append((to_phone, text))
    )

    client = flask_app.test_client()
    response = client.post(
        "/webhook",
        json={
            "entry": [
                {
                    "changes": [
                        {
                            "value": {
                                "contacts": [{"profile": {"name": "Test User"}}],
                                "messages": [
                                    {
                                        "from": "37368826828",
                                        "type": "text",
                                        "text": {"body": "unknown question"},
                                    }
                                ],
                            }
                        }
                    ]
                }
            ]
        },
    )

    assert response.status_code == 200
    assert sent == [("37368826828", "Human EN: A team member will get back to you.")]


def test_human_handoff_does_not_double_reply(content_file, monkeypatch):
    app_module, flask_app = _make_app(monkeypatch)
    sent = []

    monkeypatch.setattr(
        app_module, "send_whatsapp_message", lambda to_phone, text: sent.append((to_phone, text))
    )

    client = flask_app.test_client()
    response = client.post(
        "/webhook",
        json={
            "entry": [
                {
                    "changes": [
                        {
                            "value": {
                                "contacts": [{"profile": {"name": "Test User"}}],
                                "messages": [
                                    {
                                        "from": "37368826828",
                                        "type": "text",
                                        "text": {"body": "HUMAN"},
                                    }
                                ],
                            }
                        }
                    ]
                }
            ]
        },
    )

    assert response.status_code == 200
    assert sent == [("37368826828", "Human EN: A team member will get back to you.")]


def test_media_message_uses_media_response(content_file, monkeypatch):
    app_module, flask_app = _make_app(monkeypatch)
    sent = []

    monkeypatch.setattr(
        app_module, "send_whatsapp_message", lambda to_phone, text: sent.append((to_phone, text))
    )

    client = flask_app.test_client()
    response = client.post(
        "/webhook",
        json={
            "entry": [
                {"changes": [{"value": {"messages": [{"from": "37368826828", "type": "image"}]}}]}
            ]
        },
    )

    assert response.status_code == 200
    assert sent == [
        (
            "37368826828",
            "Media EN: A team member will review it shortly.\n\n"
            "Media ES: Un miembro del equipo lo revisará pronto.",
        )
    ]


def test_unknown_message_type_uses_unknown_response(content_file, monkeypatch):
    app_module, flask_app = _make_app(monkeypatch)
    sent = []

    monkeypatch.setattr(
        app_module, "send_whatsapp_message", lambda to_phone, text: sent.append((to_phone, text))
    )

    client = flask_app.test_client()
    response = client.post(
        "/webhook",
        json={
            "entry": [
                {"changes": [{"value": {"messages": [{"from": "37368826828", "type": "sticker"}]}}]}
            ]
        },
    )

    assert response.status_code == 200
    assert sent == [("37368826828", "Unknown EN: Please send us a text message.")]


def test_processing_exception_returns_200(content_file, monkeypatch):
    app_module, flask_app = _make_app(monkeypatch)

    def fail(_text):
        raise RuntimeError("boom")

    monkeypatch.setattr(app_module, "find_best_faq_match", fail)

    client = flask_app.test_client()
    response = client.post(
        "/webhook",
        json={
            "entry": [
                {
                    "changes": [
                        {
                            "value": {
                                "messages": [
                                    {"from": "37368826828", "type": "text", "text": {"body": "hi"}}
                                ]
                            }
                        }
                    ]
                }
            ]
        },
    )

    assert response.status_code == 200
    assert response.get_json()["status"] == "ok"


def test_send_whatsapp_message_missing_config(content_file, monkeypatch):
    app_module, flask_app = _make_app()

    monkeypatch.setattr(app_module, "WHATSAPP_TOKEN", "")
    monkeypatch.setattr(app_module, "WHATSAPP_PHONE_NUMBER_ID", "123")

    assert app_module.send_whatsapp_message("37368826828", "hello") is None

    monkeypatch.setattr(app_module, "WHATSAPP_TOKEN", "token")
    monkeypatch.setattr(app_module, "WHATSAPP_PHONE_NUMBER_ID", "")

    assert app_module.send_whatsapp_message("37368826828", "hello") is None


def test_send_whatsapp_message_success(content_file, monkeypatch):
    app_module, flask_app = _make_app()

    def fake_post(url, headers, json, timeout):
        assert "v23.0" in url
        assert headers["Authorization"] == "Bearer token"
        assert json["to"] == "37368826828"
        return SimpleNamespace(status_code=200, text="ok")

    monkeypatch.setattr(app_module, "WHATSAPP_TOKEN", "token")
    monkeypatch.setattr(app_module, "WHATSAPP_PHONE_NUMBER_ID", "111")
    monkeypatch.setattr(app_module, "GRAPH_API_VERSION", "v23.0")
    monkeypatch.setattr(app_module.requests, "post", fake_post)

    response = app_module.send_whatsapp_message("37368826828", "hello")

    assert response.status_code == 200


def test_send_whatsapp_message_failure_status(content_file, monkeypatch):
    app_module, flask_app = _make_app()

    def fake_post(url, headers, json, timeout):
        assert "111/messages" in url
        assert headers["Authorization"] == "Bearer token"
        assert json["to"] == "37368826828"
        assert timeout == 10.0
        return SimpleNamespace(status_code=401, text="bad token")

    monkeypatch.setattr(app_module, "WHATSAPP_TOKEN", "token")
    monkeypatch.setattr(app_module, "WHATSAPP_PHONE_NUMBER_ID", "111")
    monkeypatch.setattr(app_module.requests, "post", fake_post)

    response = app_module.send_whatsapp_message("37368826828", "hello")

    assert response.status_code == 401


def test_send_whatsapp_message_request_exception(content_file, monkeypatch):
    app_module, flask_app = _make_app()

    def fake_post(*args, **kwargs):
        raise requests.Timeout("timeout")

    monkeypatch.setattr(app_module, "WHATSAPP_TOKEN", "token")
    monkeypatch.setattr(app_module, "WHATSAPP_PHONE_NUMBER_ID", "111")
    monkeypatch.setattr(app_module.requests, "post", fake_post)
    monkeypatch.setattr("bot.whatsapp_client.time.sleep", lambda _seconds: None)

    assert app_module.send_whatsapp_message("37368826828", "hello") is None


def test_send_whatsapp_message_retries_transient_status(content_file, monkeypatch):
    app_module, flask_app = _make_app()
    statuses = [503, 502, 200]
    sleeps = []

    def fake_post(*_args, **_kwargs):
        return SimpleNamespace(status_code=statuses.pop(0), text="status")

    monkeypatch.setattr(app_module, "WHATSAPP_TOKEN", "token")
    monkeypatch.setattr(app_module, "WHATSAPP_PHONE_NUMBER_ID", "111")
    monkeypatch.setattr(app_module.requests, "post", fake_post)
    monkeypatch.setattr("bot.whatsapp_client.time.sleep", lambda seconds: sleeps.append(seconds))

    response = app_module.send_whatsapp_message("37368826828", "hello")

    assert response.status_code == 200
    assert sleeps == [1.0, 2.0]


def test_send_whatsapp_message_retries_timeout_then_succeeds(content_file, monkeypatch):
    app_module, flask_app = _make_app()
    attempts = {"count": 0}

    def fake_post(*_args, **_kwargs):
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise requests.Timeout("timeout")
        return SimpleNamespace(status_code=200, text="ok")

    monkeypatch.setattr(app_module, "WHATSAPP_TOKEN", "token")
    monkeypatch.setattr(app_module, "WHATSAPP_PHONE_NUMBER_ID", "111")
    monkeypatch.setattr(app_module.requests, "post", fake_post)
    monkeypatch.setattr("bot.whatsapp_client.time.sleep", lambda _seconds: None)

    response = app_module.send_whatsapp_message("37368826828", "hello")

    assert response.status_code == 200
    assert attempts["count"] == 2


def test_whatsapp_messages_url_uses_current_graph_version(monkeypatch):
    """URL is built lazily so monkeypatching the version takes effect on next call."""
    from bot import whatsapp_client

    monkeypatch.setattr(whatsapp_client, "GRAPH_API_VERSION", "v25.0")
    monkeypatch.setattr(whatsapp_client, "WHATSAPP_PHONE_NUMBER_ID", "111")

    url = whatsapp_client.whatsapp_messages_url()

    assert url == "https://graph.facebook.com/v25.0/111/messages"


def test_warn_if_graph_api_version_deprecated_logs_for_known_dead_version(
    monkeypatch,
    caplog,
):
    """Startup warning fires when GRAPH_API_VERSION matches a deprecated entry."""
    import logging as stdlib_logging

    from bot import whatsapp_client

    monkeypatch.setattr(whatsapp_client, "GRAPH_API_VERSION", "v21.0")

    with caplog.at_level(stdlib_logging.WARNING, logger="bot.whatsapp_client"):
        whatsapp_client.warn_if_graph_api_version_deprecated()

    assert any("deprecated" in record.message.lower() for record in caplog.records)


def test_warn_if_graph_api_version_deprecated_silent_on_supported(monkeypatch, caplog):
    """No warning when the version isn't in the deprecation list."""
    import logging as stdlib_logging

    from bot import whatsapp_client

    monkeypatch.setattr(whatsapp_client, "GRAPH_API_VERSION", "v23.0")

    with caplog.at_level(stdlib_logging.WARNING, logger="bot.whatsapp_client"):
        whatsapp_client.warn_if_graph_api_version_deprecated()

    assert not any("deprecated" in record.message.lower() for record in caplog.records)


def test_general_service_question_is_answered_by_ai_with_history(content_file, monkeypatch):
    """A non-personal product question reaches the AI, with prior turns as context."""
    from core import conversation
    from inbox import service as inbox_service

    conversation.reset_local_store()
    app_module, flask_app = _make_app(monkeypatch)
    sent = []
    stored = []
    ai_calls = []

    def fake_ai(text, sender_name="", history=None):
        ai_calls.append((text, list(history or [])))
        return f"AI answer {len(ai_calls)}"

    monkeypatch.setattr(app_module, "find_best_faq_match", lambda text: None)
    monkeypatch.setattr(app_module, "get_ai_response", fake_ai)
    monkeypatch.setattr(
        app_module,
        "send_whatsapp_message",
        lambda to_phone, text: sent.append((to_phone, text)),
    )
    monkeypatch.setattr(inbox_service, "store_incoming_message", lambda *args: stored.append(args))

    def post(body):
        return flask_app.test_client().post(
            "/webhook",
            json={
                "entry": [
                    {
                        "changes": [
                            {
                                "value": {
                                    "contacts": [{"profile": {"name": "Test User"}}],
                                    "messages": [
                                        {
                                            "from": "37368826829",
                                            "type": "text",
                                            "text": {"body": body},
                                        }
                                    ],
                                }
                            }
                        ]
                    }
                ]
            },
        )

    assert post("How long does HarmonyCa last?").status_code == 200
    assert post("and the price?").status_code == 200

    assert [call[0] for call in ai_calls] == ["How long does HarmonyCa last?", "and the price?"]
    assert ai_calls[0][1] == []
    assert ai_calls[1][1] == [
        {"role": "user", "content": "How long does HarmonyCa last?"},
        {"role": "assistant", "content": "AI answer 1"},
    ]
    assert sent[0][1].startswith("AI answer 1")
    # Inbox storage of treatment-related text stays redacted.
    assert stored[0][3] == "text_sensitive_redacted"
    conversation.reset_local_store()
