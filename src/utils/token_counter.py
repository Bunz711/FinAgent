"""
Simple token counter utility — estimates token usage for different models.
"""
from __future__ import annotations


def estimate_tokens(text: str, method: str = "char_ratio") -> int:
    """
    Rough token estimation.

    For Chinese text: ~1.5 chars per token (conservative)
    For English text: ~4 chars per token

    Args:
        text: Input text
        method: Estimation method ("char_ratio" or "tiktoken")

    Returns:
        Estimated token count
    """
    if method == "tiktoken":
        try:
            import tiktoken
            enc = tiktoken.get_encoding("cl100k_base")
            return len(enc.encode(text))
        except ImportError:
            pass

    # Fallback: character ratio method
    chinese_chars = sum(1 for c in text if '\u4e00' <= c <= '\u9fff')
    other_chars = len(text) - chinese_chars

    # Chinese ~1.5 chars/token, English ~4 chars/token
    return int(chinese_chars / 1.5 + other_chars / 4.0)


def estimate_cost(
    prompt_tokens: int,
    completion_tokens: int,
    model: str,
) -> float:
    """
    Estimate API cost based on token usage.

    Pricing (CNY per million tokens):
    - deepseek-chat: ¥1 input, ¥2 output
    - gpt-4o: ¥15 input, ¥60 output
    """
    pricing = {
        "deepseek-chat": (1.0, 2.0),
        "deepseek-chat-128k": (1.0, 2.0),
        "gpt-4o": (15.0, 60.0),
        "gpt-4o-mini": (1.1, 4.4),
        "gpt-4-turbo": (72.0, 216.0),
    }

    input_price, output_price = pricing.get(model, (0, 0))

    cost = (prompt_tokens / 1_000_000) * input_price + (completion_tokens / 1_000_000) * output_price
    return cost
