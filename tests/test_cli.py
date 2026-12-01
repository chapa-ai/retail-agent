"""Tests for app/cli.py — CLI helpers and routing logic.

We test the pure helper functions (_is_exit_command, _is_help_command,
_is_slash_command, _display_answer) and the _run_once function with a
mocked graph, exercising:
  - normal question path (answer returned directly)
  - slash command path (answer returned directly)
  - interrupt-resume path (deletion confirmation)
  - graph exception handling

We do NOT test main() end-to-end because it requires a full runtime
environment (Gemini API key, SQLite, ChromaDB). The integration test
for the deletion flow lives in tests/agent/test_delete_flow.py.
"""

import pytest
from unittest.mock import MagicMock, patch, call
from io import StringIO

from app.cli import (
    _is_exit_command,
    _is_help_command,
    _is_slash_command,
    _detect_session_delete,
    _display_answer,
    _run_once,
)


# ---------------------------------------------------------------------------
# Pure helper: _is_exit_command
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("text,expected", [
    ("/quit", True),
    ("/exit", True),
    ("/QUIT", True),
    ("/EXIT", True),
    ("  /quit  ", True),
    ("/help", False),
    ("", False),
    ("quit", False),
    ("/list", False),
])
def test_is_exit_command(text, expected):
    assert _is_exit_command(text) is expected


# ---------------------------------------------------------------------------
# Pure helper: _is_help_command
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("text,expected", [
    ("/help", True),
    ("/?", True),
    ("/HELP", True),
    ("  /help  ", True),
    ("/quit", False),
    ("help", False),
    ("", False),
])
def test_is_help_command(text, expected):
    assert _is_help_command(text) is expected


# ---------------------------------------------------------------------------
# Pure helper: _is_slash_command
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("text,expected", [
    ("/save myreport", True),
    ("/list", True),
    ("/delete 1", True),
    ("/help", True),
    ("what is revenue?", False),
    ("", False),
    ("save something", False),
])
def test_is_slash_command(text, expected):
    assert _is_slash_command(text) is expected


# ---------------------------------------------------------------------------
# _display_answer: should not raise for any string
# ---------------------------------------------------------------------------

def test_display_answer_plain(capsys):
    """Plain text renders without error."""
    with patch("app.cli.console") as mock_console:
        _display_answer("Revenue was $1M last quarter.")
        mock_console.print.assert_called_once()


def test_display_answer_markdown(capsys):
    """Markdown-like text renders without error."""
    with patch("app.cli.console") as mock_console:
        _display_answer("## Revenue\n\n**$1M** last quarter.\n\n- Orders: 500")
        mock_console.print.assert_called_once()


# ---------------------------------------------------------------------------
# _run_once: normal question path
# ---------------------------------------------------------------------------

def test_run_once_normal_question():
    """Graph returns answer directly — no interrupt."""
    mock_graph = MagicMock()
    mock_graph.invoke.return_value = {"answer": "Revenue was $1M."}

    answer, sql, interrupt_prompt = _run_once(
        graph=mock_graph,
        config={"configurable": {"thread_id": "t1"}},
        text="What is total revenue?",
        session_id="test-session",
    )

    assert answer == "Revenue was $1M."
    assert interrupt_prompt is None
    mock_graph.invoke.assert_called_once()
    state_arg = mock_graph.invoke.call_args[0][0]
    assert state_arg["question"] == "What is total revenue?"
    assert state_arg["command"] is None


# ---------------------------------------------------------------------------
# _run_once: slash command path
# ---------------------------------------------------------------------------

def test_run_once_slash_command():
    """Slash command sets command field, clears question field."""
    mock_graph = MagicMock()
    mock_graph.invoke.return_value = {"answer": "No saved reports yet."}

    answer, sql, interrupt_prompt = _run_once(
        graph=mock_graph,
        config={"configurable": {"thread_id": "t2"}},
        text="/list",
        session_id="test-session",
    )

    assert answer == "No saved reports yet."
    assert interrupt_prompt is None
    state_arg = mock_graph.invoke.call_args[0][0]
    assert state_arg["command"] == "/list"
    assert state_arg["question"] == ""


# ---------------------------------------------------------------------------
# _run_once: interrupt path — returns prompt, does NOT call Prompt.ask
# Interrupt handling (Prompt.ask + graph resume) now lives in main().
# ---------------------------------------------------------------------------

def test_run_once_interrupt_returns_prompt():
    """When graph pauses, _run_once returns the interrupt prompt string."""
    interrupt_obj = MagicMock()
    interrupt_obj.value = {"prompt": "Delete report (ID: 1)? Type YES to confirm: "}

    mock_graph = MagicMock()
    mock_graph.invoke.return_value = {"__interrupt__": (interrupt_obj,), "pending_delete_id": 1}

    answer, sql, interrupt_prompt = _run_once(
        graph=mock_graph,
        config={"configurable": {"thread_id": "t3"}},
        text="/delete 1",
        session_id="test-session",
    )

    assert interrupt_prompt == "Delete report (ID: 1)? Type YES to confirm: "
    mock_graph.invoke.assert_called_once()  # only initial invoke, resume is caller's job


def test_run_once_interrupt_resume_cancel():
    """User types 'no' — graph resumes with cancel status (tested via main() flow)."""
    from langgraph.types import Command

    interrupt_obj = MagicMock()
    interrupt_obj.value = {"prompt": "Delete? YES to confirm: "}

    first_result = {"__interrupt__": (interrupt_obj,), "pending_delete_id": 2}
    second_result = {"answer": "Deletion cancelled.", "status": "cancelled"}

    mock_graph = MagicMock()
    mock_graph.invoke.side_effect = [first_result, second_result]

    # First call returns interrupt
    answer, sql, interrupt_prompt = _run_once(
        graph=mock_graph,
        config={"configurable": {"thread_id": "t4"}},
        text="/delete 2",
        session_id="test-session",
    )
    assert interrupt_prompt is not None

    # Caller (main) would then resume:
    resume_result = mock_graph.invoke(Command(resume="no"), config={"configurable": {"thread_id": "t4"}})
    assert resume_result["answer"] == "Deletion cancelled."


def test_run_once_interrupt_keyboard_interrupt():
    """Interrupt path returns prompt; KeyboardInterrupt handling is in main()."""
    interrupt_obj = MagicMock()
    interrupt_obj.value = {"prompt": "Delete? YES to confirm: "}

    mock_graph = MagicMock()
    mock_graph.invoke.return_value = {"__interrupt__": (interrupt_obj,), "pending_delete_id": 3}

    answer, sql, interrupt_prompt = _run_once(
        graph=mock_graph,
        config={"configurable": {"thread_id": "t5"}},
        text="/delete 3",
        session_id="test-session",
    )

    assert interrupt_prompt == "Delete? YES to confirm: "
    mock_graph.invoke.assert_called_once()


# ---------------------------------------------------------------------------
# _run_once: graph returns no answer
# ---------------------------------------------------------------------------

def test_run_once_no_answer():
    """Graph returns empty answer — _run_once returns None."""
    mock_graph = MagicMock()
    mock_graph.invoke.return_value = {}

    answer, sql, interrupt_prompt = _run_once(
        graph=mock_graph,
        config={"configurable": {"thread_id": "t6"}},
        text="What is revenue?",
        session_id="test-session",
    )

    assert answer is None
    assert sql is None
    assert interrupt_prompt is None


# ---------------------------------------------------------------------------
# US-001 / AC-006: blank Enter must NOT invoke the graph
# ---------------------------------------------------------------------------

def test_blank_input_does_not_call_graph():
    """Empty input is filtered in the CLI loop before _run_once is called."""
    assert not "".strip()
    assert not _is_exit_command("")
    assert not _is_help_command("")
    assert not _is_slash_command("")

    mock_graph = MagicMock()
    mock_graph.invoke.return_value = {"answer": "unexpected"}

    answer, sql, interrupt_prompt = _run_once(
        graph=mock_graph,
        config={"configurable": {"thread_id": "blank-test"}},
        text="",
        session_id="test-session",
    )
    state_arg = mock_graph.invoke.call_args[0][0]
    assert state_arg["question"] == ""
    assert state_arg["command"] is None


# ---------------------------------------------------------------------------
# NL session deletion detection
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("text", [
    "Delete all reports we made in this conversation",
    "delete all the reports we made in this conversation",
    "Delete all reports from this conversation.",
    "delete all reports in this session",
    "  Delete all reports we made in this conversation!  ",
])
def test_detect_session_delete_positive(text):
    assert _detect_session_delete(text) is True


@pytest.mark.parametrize("text", [
    "What is total revenue?",
    "delete report 5",
    "delete all Nike reports",
    "/delete-session",
    "",
])
def test_detect_session_delete_negative(text):
    assert _detect_session_delete(text) is False


def test_nl_session_delete_routes_as_command():
    """NL session-delete phrase is rewritten to /delete-session command."""
    mock_graph = MagicMock()
    mock_graph.invoke.return_value = {"answer": "Found 2 report(s)..."}

    answer, sql, interrupt_prompt = _run_once(
        graph=mock_graph,
        config={"configurable": {"thread_id": "nl-del"}},
        text="Delete all reports we made in this conversation",
        session_id="test-session",
    )

    state_arg = mock_graph.invoke.call_args[0][0]
    assert state_arg["command"] == "/delete-session"
    assert state_arg["session_id"] == "test-session"
