"""
The trip agent's loop: the model asks for tools, the tools run, until it gives its structured final answer.
Agent is built from what it needs (model clients, a tool registry, the prompt and model settings), so a
fake client or a different set of tools needs no change here. get_agent wires the app's defaults.
"""

from __future__ import annotations

import copy
import json
import logging
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any, NamedTuple, Protocol

import anthropic

from app.agent.answer import FINAL_ANSWER_SCHEMA, parse_final_answer, refusal_answer, render_reply
from app.agent.answer_ids import correct_ids
from app.agent.call_args import without_defaults
from app.agent.departure import MIN_START_DAYS, asks_when_to_leave, compare_note, start_days
from app.agent.grounding import ungrounded_places, ungrounded_times, wrong_weekdays
from app.agent.history import APP_CHECK
from app.agent.model_view import model_view, truncate
from app.agent.nearest import place_groups, wrong_nearest
from app.agent.prompt import SYSTEM_PROMPT
from app.agent.endpoints import refuse_unknown_endpoints
from app.agent.forecasts import refuse_weather_before_plan
from app.agent.selection import refuse_unasked_selection
from app.core.config import settings
from app.services import deadline

log = logging.getLogger(__name__)

MAX_TOKENS = 16000
# A runaway loop is a bug; stop instead of spending. The last call has no tools, so the turn still ends in an answer.
MAX_MODEL_CALLS_PER_TURN = 20
# Model calls in a row that ask only for calls already made or refused; then the next call has no tools. Live,
# 2026-12-04, nyc-dc-compare used all 20 calls without another call reaching the server, after the Boston case
# had repeated one forecast three times past the repeat note.
MAX_IDLE_CALLS = 2
# Server-side refusal fallback: a declined request is re-run on Anthropic's
# recommended fallback model inside the same call.
FALLBACK_BETA = "server-side-fallback-2026-07-01"


@dataclass
class Step:
    """One tool call made during an agent turn."""

    tool: str
    args: dict
    ms: int
    result: str | None = None  # JSON, truncated to model_view.TRACE_RESULT_LIMIT characters
    error: str | None = None
    cached: bool = False  # served from this turn's cache; the tool did not run again
    # Tokens of the model call that requested this tool. Tool calls made in the
    # same model response share that call (same model_call index).
    tokens: dict | None = None
    model_call: int = 0
    full_result: Any = field(default=None, repr=False)

    def to_dict(self) -> dict:
        return {"tool": self.tool, "args": self.args, "result": self.result, "ms": self.ms, "error": self.error,
                "cached": self.cached, "tokens": self.tokens, "model_call": self.model_call}


@dataclass
class Usage:
    """Token counts summed over every model call in a turn."""

    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    cache_creation_input_tokens: int = 0
    cache_read_input_tokens: int = 0
    requests: int = 0

    def add(self, usage) -> None:
        self.input_tokens += usage.input_tokens or 0
        self.output_tokens += usage.output_tokens or 0
        self.cache_creation_input_tokens += getattr(usage, "cache_creation_input_tokens", 0) or 0
        self.cache_read_input_tokens += getattr(usage, "cache_read_input_tokens", 0) or 0
        self.requests += 1

    def to_dict(self) -> dict:
        return dict(self.__dict__)


@dataclass
class AgentTurn:
    reply: str  # what a user sees: rendered from final_answer
    messages: list  # full history; pass back in on the next turn
    steps: list[Step]
    usage: Usage
    final_answer: dict | None = None
    # each answer sent back before the user saw one: why, after how many tool calls, and the draft
    sent_back: list[dict] = field(default_factory=list)
    # ids in the answer put right before the user saw it: {"from": ..., "to": ...} (answer_ids.py)
    id_fixes: list[dict] = field(default_factory=list)
    # each model call made without tools to end a loop: "idle" (MAX_IDLE_CALLS) or "limit" (the last call)
    tools_withheld: list[str] = field(default_factory=list)


class ModelClients(Protocol):
    """Model clients for a turn: the server's, or one on a user's own key that lives only for that turn."""

    def open(self, api_key: str | None) -> Any:
        """A context manager giving a client with .beta.messages.create(...)."""
        ...


class AnthropicClients:
    """
    The server's Anthropic client (made once, on first use) and, for bring your own key, a new client per turn
    that is closed, and dropped with the key, when the turn ends.
    """

    def __init__(self, server_api_key: str | None, make_client: Callable[[str], Any] = anthropic.Anthropic):
        self._server_api_key = server_api_key
        self._make_client = make_client
        self._server = None

    @property
    def server(self):
        if self._server is None:
            self._server = self._make_client(api_key=self._server_api_key)
        return self._server

    @contextmanager
    def open(self, api_key: str | None) -> Iterator[Any]:
        if api_key is None:
            yield self.server
            return
        with self._make_client(api_key=api_key) as own:
            yield own


def _given(messages: list) -> list[str]:
    """Everything the model was given to go on: what users wrote and what tools answered, not its own words."""
    out: list[str] = []
    for message in messages:
        if message["role"] != "user":
            continue
        content = message["content"]
        if isinstance(content, str):
            if not content.startswith(APP_CHECK):
                out.append(content)
            continue
        for block in content:
            if isinstance(block, dict) and not block.get("is_error"):
                text = block.get("content") if block.get("type") == "tool_result" else block.get("text")
                if isinstance(text, str) and text.startswith(APP_CHECK):
                    continue  # the app's own notes (a repeat, no tools) back nothing
                out.append(text if isinstance(text, str) else json.dumps(text, default=str))
    return out


class Unbacked(NamedTuple):
    """What in an answer nothing in the conversation backs (grounding.py)."""

    places: list[str]
    times: list[str]
    weekdays: list[str]  # "Thursday, December 4 is a Friday"
    ids: list[str]  # stop and place ids no tool result gives (answer_ids.py)
    # "X called nearest, but Y is 3.4 mi away" (nearest.py)
    nearest: list[str]


def unbacked(answer: dict, messages: list, unknown_ids: list[str] | None = None) -> Unbacked:
    places = [p for p in answer.get("places") or [] if isinstance(p, dict)]
    reply = render_reply(answer)
    text, given = "\n".join([reply, *(str(p.get("reason") or "") for p in places)]), _given(messages)
    wrong, _ = wrong_nearest(reply, places, place_groups(messages))
    return Unbacked(ungrounded_places(text, given), ungrounded_times(text, given), wrong_weekdays(text, given),
                    list(unknown_ids or []), list(dict.fromkeys(w.describe() for w in wrong)))


def rewrite_note(found: Unbacked) -> str:
    """What the model is told about an answer the user hasn't seen, to give it again without what nothing backs."""
    note = [APP_CHECK]
    if found.places or found.times:
        note.append(f"no tool result or user message mentions {', '.join(found.places + found.times)}.")
    if found.weekdays:
        note.append(f"Wrong weekday: {'; '.join(found.weekdays)}.")
    if found.ids:
        note.append(f"No plan_stops or find_places result has the id {', '.join(found.ids)}.")
    if found.nearest:
        note.append(f"Not the nearest: {'; '.join(found.nearest)}.")
    note.append("The user has not seen your answer. Give it again in full, with this put right.")
    if found.places:
        note.append("Leave those names out: use the place names the tools returned, even where that is only a county.")
    if found.times:
        note.append("A time you write must be one a tool returned or the user gave, copied exactly; leave out any claim "
                    "that rested on the others.")
    if found.weekdays:
        note.append("The date is what the tools gave: correct its weekday, and check that no other claim rested on it.")
    if found.ids:
        note.append("Copy each stop and place id exactly as the tool gave it, or leave that stop or place out.")
    if found.nearest:
        note.append("Call a place the nearest or closest only if no place of that kind in its search is closer: "
                    "name the closer one as the nearest, or drop the word.")
    return " ".join(note) + " Change nothing else.]"


def failure_reason(result: Any) -> str | None:
    """
    Why a tool's answer is a failure, or None. Tools report a failure they handled (the route service timed
    out, no place matched, every place search failed) as {"error": reason}; that call failed, and the chat
    checklist and the trace show it as failed, with the reason.
    """
    if isinstance(result, dict) and result.get("error"):
        reason = result["error"]
        return reason if isinstance(reason, str) else json.dumps(reason, default=str)
    return None


def _cache_key(name: str, args: dict) -> str:
    return name + ":" + json.dumps(args, sort_keys=True, default=str)


def repeat_note(name: str) -> str:
    """
    What the model gets for a call it already made this turn, in place of the same result again. Live, on
    2026-12-03, the Boston case asked for one forecast seven more times with its answer ready, each served the
    same result from the cache; the result is already above, so the model is told that instead.
    """
    return (f"{APP_CHECK} you already made this exact {name} call in this turn. Its result is above, unchanged, "
            "and calling again returns the same. If you have what you need, give your answer.]")


def answer_now_note(reason: str) -> str:
    """Told to the model with the results before a call that has no tools (reason: "idle" or "limit")."""
    why = ("your last calls asked only for results you already have or for calls that were refused" if reason == "idle"
           else "this turn has reached its limit of model calls")
    return (f"{APP_CHECK} {why}, so no tools are available for this reply. Give your answer now from the results "
            "above, and say in a warning if something you needed is missing.]")


def _call_tokens(usage) -> dict:
    return {
        "input": usage.input_tokens or 0,
        "output": usage.output_tokens or 0,
        "cache_read": getattr(usage, "cache_read_input_tokens", 0) or 0,
        "cache_write": getattr(usage, "cache_creation_input_tokens", 0) or 0,
    }


class Agent:
    def __init__(self, clients: ModelClients, tools: Mapping[str, Callable[..., Any]], tool_schemas: list[dict], *,
                 system_prompt: str = SYSTEM_PROMPT, model: str | None = None, effort: str | None = None,
                 guards: Mapping[str, Callable[[list, dict], str | None]] | None = None):
        """
        guards: for a tool that mustn't always run, why it can't now, given the conversation and the call's
        arguments, or None if it can.
        """
        self.clients = clients
        self.tools = tools
        self.tool_schemas = tool_schemas
        self.system_prompt = system_prompt
        self.model = model or settings.agent_model
        self.effort = effort or settings.agent_effort
        self.guards = dict(guards or {})

    def run(self, conversation_history: list, user_message: str,
            on_event: Callable[[dict], None] | None = None, api_key: str | None = None) -> AgentTurn:
        """
        conversation_history: list of prior {"role": ..., "content": ...} messages
        user_message: the new user message (string)
        on_event: optional callback for live progress, called from this thread with
            {"type": "tool_start", "tool", "args"} before each tool call and
            {"type": "tool_end", "tool", "ms", "error", "cached", "tokens"} after it.
        api_key: a user's own Anthropic key for this turn only; None uses the server's key.

        Returns an AgentTurn. Pass turn.messages back in as conversation_history on
        the next call so the agent keeps context across turns.

        The turn's deadline (AGENT_TIMEOUT_S from now) goes with every tool call, so a slow service and its
        retries stop before the turn does.

        If the turn fails, the exception carries the turn so far as .partial_turn (messages, steps, usage), so a
        trace of what failed is kept (evals/run.py saves it).
        """
        partial: dict = {}
        try:
            with deadline.until(time.time() + settings.agent_timeout_s), self.clients.open(api_key) as client:
                return self._run_turn(client, conversation_history, user_message, on_event or (lambda event: None),
                                      partial)
        except Exception as e:
            if partial:
                e.partial_turn = AgentTurn(reply="", **partial)
            raise

    def _run_tool(self, name: str, args: dict) -> tuple[Any, str | None]:
        """(result, error). A tool that answers {"error": reason} failed too, as much as one that raised."""
        func = self.tools.get(name)
        if func is None:
            return None, f"Unknown tool {name!r}; available: {', '.join(sorted(self.tools))}"
        try:
            result = func(**args)
        except Exception as e:  # noqa: BLE001 - reported to the model as a tool error
            return None, f"{type(e).__name__}: {e}"
        return result, failure_reason(result)

    def _run_turn(self, client, conversation_history: list, user_message: str, emit: Callable[[dict], None],
                  partial: dict | None = None) -> AgentTurn:
        """partial: filled with the turn's state as it grows, for run() to attach to an exception."""
        messages = conversation_history + [{"role": "user", "content": user_message}]
        steps: list[Step] = []
        usage = Usage(model=self.model)
        # (tool, args) -> (full result, error): identical calls in a turn run once, and a repeat gets
        # repeat_note, not the result again
        cache: dict[str, tuple[Any, str | None]] = {}
        rewritten = False
        # a question about when to leave, answered on fewer than MIN_START_DAYS start days: sent back once
        compared = not asks_when_to_leave(user_message)
        sent_back: list[dict] = []
        id_fixes: list[dict] = []
        withheld: list[str] = []
        idle = 0  # model calls in a row whose every tool call was a repeat or refused
        answer_now = False  # the next call has no tools
        if partial is not None:
            partial.update(messages=messages, steps=steps, usage=usage, sent_back=sent_back, id_fixes=id_fixes,
                           tools_withheld=withheld)

        for model_call in range(MAX_MODEL_CALLS_PER_TURN):
            # the last call has no tools either, so the turn ends in an answer, not an error
            no_tools = answer_now or model_call + 1 == MAX_MODEL_CALLS_PER_TURN
            answer_now = False
            response = client.beta.messages.create(
                model=self.model,
                max_tokens=MAX_TOKENS,
                system=self.system_prompt,
                tools=self.tool_schemas,
                messages=messages,
                # adaptive is the model's default; "summarized" returns what it reasoned (the default leaves the
                # thinking text empty), so a saved conversation shows why it made each call. Billed the same.
                thinking={"type": "adaptive", "display": "summarized"},
                output_config={
                    "effort": self.effort,
                    "format": {"type": "json_schema", "schema": FINAL_ANSWER_SCHEMA},
                },
                cache_control={"type": "ephemeral"},
                betas=[FALLBACK_BETA],
                fallbacks="default",
                # only when needed: a different tool_choice starts the message cache again
                **({"tool_choice": {"type": "none"}} if no_tools else {}),
            )
            usage.add(response.usage)
            call_tokens = _call_tokens(response.usage)
            messages.append({"role": "assistant", "content": response.content})

            if response.stop_reason == "refusal":
                category = getattr(response.stop_details, "category", None) if response.stop_details else None
                answer = refusal_answer(category)
                return AgentTurn(render_reply(answer), messages, steps, usage, answer, sent_back,
                                 tools_withheld=withheld)

            if response.stop_reason != "tool_use":
                idle = 0  # an answer, even one sent back, ends a run of idle calls
                text = "".join(block.text for block in response.content if block.type == "text")
                answer = parse_final_answer(text, response.stop_reason)
                days = start_days(steps)
                if not compared and len(days) < MIN_START_DAYS and model_call + 1 < MAX_MODEL_CALLS_PER_TURN:
                    compared = True
                    log.info("Asked when to leave, answered on %d start day(s): asking for more", len(days))
                    sent_back.append({"reason": "compare_days", "after_steps": len(steps), "start_days": days,
                                      "draft": answer})
                    messages.append({"role": "user", "content": compare_note(days)})
                    continue
                # an id with the right number but the wrong type ("node" for "way") is put right silently
                answer, fixed, unknown_ids = correct_ids(answer, messages)
                if fixed:
                    log.info("Corrected ids in the answer: %s", fixed)
                    id_fixes += fixed
                found = unbacked(answer, messages, unknown_ids)
                if any(found) and not rewritten and model_call + 1 < MAX_MODEL_CALLS_PER_TURN:
                    # once: a second answer is shown as it is
                    rewritten = True
                    log.info("Answer has something no tool backs, asking for a rewrite: %s", found)
                    sent_back.append({"reason": "unbacked", "after_steps": len(steps), "found": found._asdict(),
                                      "draft": answer})
                    messages.append({"role": "user", "content": rewrite_note(found)})
                    continue
                if any(found):
                    log.warning("Answer still has something no tool backs: %s", found)
                return AgentTurn(render_reply(answer), messages, steps, usage, answer, sent_back, id_fixes, withheld)

            tool_results = []
            did_work = False  # a call that ran (or failed) for real, not a repeat or a refusal
            for block in response.content:
                if block.type != "tool_use":
                    continue
                args = dict(block.input)
                # force=False is generate_routes' default: the same call as leaving it out
                key = _cache_key(block.name, without_defaults(self.tools.get(block.name), args))
                emit({"type": "tool_start", "tool": block.name, "args": args})
                started = time.perf_counter()
                hit = key in cache
                if not hit:
                    refused = self.guards[block.name](messages, args) if block.name in self.guards else None
                    result, error = (None, refused) if refused else self._run_tool(block.name, args)
                    did_work = did_work or not refused
                    content = (json.dumps(model_view(result), default=str) if error is None
                               else f"Error calling {block.name}: {error}")
                    if error is None:
                        # a failed call isn't kept: asked again, it runs again (a timeout can pass)
                        cache[key] = (result, error)
                else:
                    # the step keeps the result; the model is told it already has it
                    result, error = cache[key]
                    content = repeat_note(block.name)
                step = Step(
                    tool=block.name, args=args, ms=round((time.perf_counter() - started) * 1000),
                    result=None if error else truncate(json.dumps(result, default=str)),
                    error=error, cached=hit, tokens=call_tokens, model_call=model_call,
                    full_result=copy.deepcopy(result),
                )
                steps.append(step)
                emit({"type": "tool_end", "tool": step.tool, "ms": step.ms, "error": step.error,
                      "cached": step.cached, "tokens": step.tokens, "model_call": model_call})
                entry = {"type": "tool_result", "tool_use_id": block.id, "content": content}
                if error:
                    entry["is_error"] = True
                tool_results.append(entry)

            idle = 0 if did_work else idle + 1
            reason = ("idle" if idle >= MAX_IDLE_CALLS
                      else "limit" if model_call + 2 == MAX_MODEL_CALLS_PER_TURN else None)
            if reason:
                log.info("Next model call has no tools (%s)", reason)
                answer_now, idle = True, 0
                withheld.append(reason)
                tool_results.append({"type": "text", "text": answer_now_note(reason)})
            messages.append({"role": "user", "content": tool_results})

        raise RuntimeError(f"Agent made {MAX_MODEL_CALLS_PER_TURN} model calls without finishing the turn")


@lru_cache(maxsize=1)
def get_agent() -> Agent:
    """The app's agent: Anthropic, on the server's key, with every tool in app/agent/tools. The FastAPI dependency."""
    from app.agent.tools import TOOL_FUNCTIONS, TOOL_SCHEMAS

    return Agent(AnthropicClients(settings.anthropic_api_key), TOOL_FUNCTIONS, TOOL_SCHEMAS,
                 guards={"select_route": refuse_unasked_selection, "get_weather_forecast": refuse_weather_before_plan,
                         "create_trip": refuse_unknown_endpoints})


def run_agent_turn(conversation_history: list, user_message: str,
                   on_event: Callable[[dict], None] | None = None, api_key: str | None = None) -> AgentTurn:
    """Agent.run with the app's agent (for scripts and the evals)."""
    return get_agent().run(conversation_history, user_message, on_event, api_key)
