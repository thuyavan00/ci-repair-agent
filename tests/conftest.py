import shutil
import subprocess
from types import SimpleNamespace

import pytest
from anthropic.types.beta import BetaMessage, BetaTextBlock, BetaToolUseBlock, BetaUsage
from google.genai import types as gt

from sandbox.docker_sandbox import DEFAULT_IMAGE, DockerSandbox, SandboxLimits, image_exists


def _docker_ready() -> bool:
    if shutil.which("docker") is None:
        return False
    if subprocess.run(["docker", "info"], capture_output=True).returncode != 0:
        return False
    return image_exists(DEFAULT_IMAGE)


DOCKER_READY = _docker_ready()


def pytest_collection_modifyitems(config, items):
    if DOCKER_READY:
        return
    skip = pytest.mark.skip(reason="docker or the ci-medic sandbox image is not available (ci-medic build-image)")
    for item in items:
        if "docker" in item.keywords:
            item.add_marker(skip)


@pytest.fixture
def sandbox():
    with DockerSandbox(limits=SandboxLimits(default_timeout_s=10)) as sb:
        yield sb


# ---- scripted fake models ---------------------------------------------------
#
# A script is a list of steps, written once and run on either provider:
#   ("tools", [(name, args), ...])   the model calls these tools
#   ("text", "...")                  the model ends its turn with text
#   ("stop", "max_tokens" | "refusal" | "malformed")   an abnormal stop, no tool calls


class FakeAnthropic:
    """Stands in for anthropic.Anthropic: scripted responses, records requests."""

    def __init__(self, script):
        self.responses = [self._render(step) for step in script]
        self.requests: list[dict] = []
        self.messages = SimpleNamespace(create=self._create)
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    @staticmethod
    def _render(step) -> BetaMessage:
        kind, value = step
        if kind == "tools":
            blocks = [BetaToolUseBlock(type="tool_use", id=f"toolu_{i}_{n}", name=n, input=a) for i, (n, a) in enumerate(value)]
            return _anthropic_msg(blocks, "tool_use")
        if kind == "text":
            return _anthropic_msg([BetaTextBlock(type="text", text=value)], "end_turn")
        stop = {"max_tokens": "max_tokens", "refusal": "refusal", "malformed": "end_turn"}[value]
        return _anthropic_msg([BetaTextBlock(type="text", text="...")], stop)

    def _create(self, **kwargs):
        self.requests.append({**kwargs, "messages": list(kwargs["messages"])})
        if not self.responses:
            return self._render(("text", "out of script"))
        return self.responses.pop(0)


def _anthropic_msg(content, stop_reason) -> BetaMessage:
    return BetaMessage(
        id="msg_fake", type="message", role="assistant", model="claude-opus-5-5", content=content,
        stop_reason=stop_reason, stop_sequence=None,
        usage=BetaUsage(input_tokens=1000, output_tokens=100, cache_creation_input_tokens=0, cache_read_input_tokens=0),
    )


class FakeGemini:
    """Stands in for google.genai.Client: scripted responses, records requests."""

    def __init__(self, script, model_version: str = "gemini-3.8-flash-001"):
        self.model_version = model_version
        self.responses = [self._render(step) for step in script]
        self.requests: list[dict] = []
        self.models = SimpleNamespace(generate_content=self._generate)

    def _render(self, step) -> gt.GenerateContentResponse:
        kind, value = step
        if kind == "tools":
            parts = [
                gt.Part(function_call=gt.FunctionCall(id=f"call_{i}_{n}", name=n, args=a),
                        thought_signature=f"sig-{i}-{n}".encode() if i == 0 else None)
                for i, (n, a) in enumerate(value)
            ]
            return self._response(parts, "STOP")
        if kind == "text":
            return self._response([gt.Part(text=value)], "STOP")
        reason = {"max_tokens": "MAX_TOKENS", "refusal": "SAFETY", "malformed": "MALFORMED_FUNCTION_CALL"}[value]
        return self._response([gt.Part(text="...")] if value == "max_tokens" else [], reason)

    def _response(self, parts, finish_reason) -> gt.GenerateContentResponse:
        return gt.GenerateContentResponse(
            response_id="resp_fake",
            model_version=self.model_version,
            candidates=[gt.Candidate(content=gt.Content(role="model", parts=parts) if parts else None,
                                     finish_reason=gt.FinishReason(finish_reason))],
            usage_metadata=gt.GenerateContentResponseUsageMetadata(
                prompt_token_count=1000, cached_content_token_count=0, candidates_token_count=60, thoughts_token_count=40,
            ),
        )

    def _generate(self, *, model, contents, config):
        self.requests.append({"model": model, "contents": list(contents), "config": config})
        if not self.responses:
            return self._render(("text", "out of script"))
        return self.responses.pop(0)


PROVIDER_NAMES = ["anthropic", "gemini"]


def scripted_provider(name: str, script, **kwargs):
    """A real provider (built like the CLI builds it) wired to a fake client; returns (provider, fake)."""
    from harness.providers import make_provider
    fake = FakeAnthropic(script) if name == "anthropic" else FakeGemini(script)
    return make_provider(name, client=fake, **kwargs), fake
