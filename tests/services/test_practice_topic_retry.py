"""Chapter suggestions must survive a reasoning model's empty first answer."""

import asyncio
from types import SimpleNamespace

from deeptutor.services.llm import config as llm_config
from deeptutor.services.llm import factory
from deeptutor.services.practice import pdf_topics


def _question() -> dict:
    return {
        "textbook_section_id": "",
        "question": "已知集合 $M$，求 $M$ 中元素的个数",
        "options": {"A": "1", "B": "2"},
        "explanation": "",
    }


def _install(monkeypatch, replies):
    monkeypatch.setattr(
        llm_config,
        "get_llm_config",
        lambda: SimpleNamespace(binding="deepseek", model="deepseek-flash"),
    )
    calls: list[int] = []
    pending = iter(replies)

    async def complete(config, prompt, **kwargs):
        calls.append(kwargs.get("max_tokens"))
        return next(pending)

    monkeypatch.setattr(factory, "complete_with_config", complete)
    return calls


def test_an_empty_first_answer_is_retried_with_room(monkeypatch):
    calls = _install(monkeypatch, ["", '{"1": "x2-4.2"}'])
    question = _question()

    asyncio.run(pdf_topics._classify_unassigned([question], {"x2-4.2": "x2-4.2 集合与常用逻辑用语"}))

    assert calls == [pdf_topics._TOPIC_MAX_TOKENS, pdf_topics._TOPIC_RETRY_MAX_TOKENS]
    assert question["textbook_section_id"] == "x2-4.2"


def test_a_parsed_first_answer_does_not_retry(monkeypatch):
    calls = _install(monkeypatch, ['{"1": "x2-4.2"}'])
    question = _question()

    asyncio.run(pdf_topics._classify_unassigned([question], {"x2-4.2": "x2-4.2 集合与常用逻辑用语"}))

    assert calls == [pdf_topics._TOPIC_MAX_TOKENS]
    assert question["textbook_section_id"] == "x2-4.2"
