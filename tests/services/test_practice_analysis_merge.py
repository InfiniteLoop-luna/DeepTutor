"""Background AI analysis fills a published draft without overwriting edits."""

from deeptutor.services.practice.pdf_import import _merge_analysis_question


def test_analysis_fills_only_empty_fields():
    current = {
        "correct_answer": "",
        "answer_source": "",
        "explanation": "",
        "explanation_source": "",
        "ai_judgment": "",
        "difficulty": "",
        "textbook_section_id": "",
        "error_causes": [],
    }
    fresh = {
        "correct_answer": "D",
        "answer_source": "ai",
        "explanation": "解析",
        "explanation_source": "ai",
        "ai_judgment": "漏算空集",
        "difficulty": "medium",
        "textbook_section_id": "b1-1.2",
        "error_causes": ["incomplete_cases"],
    }

    _merge_analysis_question(current, fresh)

    assert current == {
        "correct_answer": "D",
        "answer_source": "ai",
        "explanation": "解析",
        "explanation_source": "ai",
        "ai_judgment": "漏算空集",
        "difficulty": "medium",
        "textbook_section_id": "b1-1.2",
        "error_causes": ["incomplete_cases"],
    }


def test_analysis_never_overwrites_the_learners_edit():
    current = {
        "correct_answer": "我自己的答案",
        "answer_source": "",
        "explanation": "我写的解析",
        "explanation_source": "",
        "ai_judgment": "",
        "difficulty": "hard",
        "textbook_section_id": "",
        "error_causes": [],
    }
    fresh = {
        "correct_answer": "D",
        "answer_source": "ai",
        "explanation": "模型解析",
        "explanation_source": "ai",
        "ai_judgment": "漏算空集",
        "difficulty": "easy",
        "textbook_section_id": "b1-1.2",
        "error_causes": ["careless_reading"],
    }

    _merge_analysis_question(current, fresh)

    assert current["correct_answer"] == "我自己的答案"
    assert current["answer_source"] == ""
    assert current["explanation"] == "我写的解析"
    assert current["difficulty"] == "hard"
    # Fields the learner left blank still get the analysis result.
    assert current["ai_judgment"] == "漏算空集"
    assert current["textbook_section_id"] == "b1-1.2"
    assert current["error_causes"] == ["careless_reading"]
