from __future__ import annotations

import io
import sys
from pathlib import Path

from PIL import Image, ImageDraw

from assistant.llm.client import run_inference
from assistant.llm.prompts import PROMPT_ANSWER_V1, PROMPT_EXPLAIN_V1, PROMPT_VERSIONS


FIXTURES = [
    {
        "id": "mcq",
        "text": "What is 2+2?\nA) 3\nB) 4\nC) 5",
        "expect_substrings": ["4"],
        "prompt_version": PROMPT_VERSIONS["answer"],
        "mode": "answer",
    },
    {
        "id": "no_question",
        "text": "Wallpaper only. No question visible.",
        "expect_any": ["no question", "not found", "cannot", "wallpaper"],
        "prompt_version": PROMPT_VERSIONS["answer"],
        "mode": "answer",
    },
]


def _image_with_text(text: str) -> bytes:
    img = Image.new("RGB", (900, 500), color=(255, 255, 255))
    draw = ImageDraw.Draw(img)
    draw.multiline_text((30, 30), text, fill=(0, 0, 0))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


class _StubClient:
    """Deterministic stub: echoes fixture expectations for wiring regression."""

    def __init__(self, answer: str):
        self._answer = answer

    class _Resp:
        def __init__(self, text: str):
            self.output_text = text
            self.usage = {"input_tokens": 1, "output_tokens": 1, "total_tokens": 2}

    @property
    def responses(self):
        outer = self

        class R:
            def create(self, **kwargs):
                return outer._Resp(outer._answer)

        return R()


def main() -> int:
    """Regression eval: prompt constants + pinned versions + stubbed inference wiring."""
    print("Eval mode: regression wiring check (stubbed model, no live API)")
    assert "final answer" in PROMPT_ANSWER_V1.lower() or "only the final answer" in PROMPT_ANSWER_V1.lower()
    assert "explanation" in PROMPT_EXPLAIN_V1.lower() or "reasoning" in PROMPT_EXPLAIN_V1.lower()
    assert PROMPT_VERSIONS["answer"] == "PROMPT_ANSWER_V1"
    assert PROMPT_VERSIONS["explain"] == "PROMPT_EXPLAIN_V1"

    root = Path(__file__).resolve().parent / "fixtures"
    root.mkdir(parents=True, exist_ok=True)

    for fix in FIXTURES:
        png = _image_with_text(fix["text"])
        path = root / f"{fix['id']}.png"
        path.write_bytes(png)
        assert path.exists()
        assert fix["prompt_version"] == "PROMPT_ANSWER_V1"

        # Stubbed answer satisfies fixture expectations to verify wiring path.
        if fix.get("expect_substrings"):
            stub_answer = fix["expect_substrings"][0]
        else:
            stub_answer = "No question found in the capture."
        answer, version, usage = run_inference(
            _StubClient(stub_answer),  # type: ignore[arg-type]
            model="stub",
            images=[png],
            user_text=None,
            session_context="Active project: eval",
            mode=fix.get("mode", "answer"),
        )
        assert version == fix["prompt_version"]
        assert usage and usage.get("total_tokens", 0) >= 0
        ok = False
        if fix.get("expect_substrings"):
            ok = all(s.lower() in answer.lower() for s in fix["expect_substrings"])
        if fix.get("expect_any"):
            ok = ok or any(s.lower() in answer.lower() for s in fix["expect_any"])
        assert ok, f"Fixture {fix['id']} answer {answer!r} failed expectations"
        print(f"OK fixture {fix['id']} -> {path.name} pinned {fix['prompt_version']}")

    print("EVAL PASSED (structural + stubbed wiring)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
