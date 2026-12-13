"""crosswitness: use the creator's burned-in subtitles as ground truth.

The public surface is intentionally tiny - one function.

    from crosswitness.correct import correct_transcript
    res = correct_transcript("transcript.txt", "subtitle_ocr.txt")

See ``docs/method.md`` for why subtitles beat ASR, and why neither is
authoritative.
"""

from .correct import correct_transcript

__version__ = "0.1.0"
__all__ = ["correct_transcript", "__version__"]
