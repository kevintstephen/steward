"""Default ReAct prompt includes the CommerceBench protocol fixes from the eval-loop variants."""

from steward.agent.react import SYSTEM_PROMPT


def test_system_prompt_covers_the_three_shop_v1_protocol_fixes():
    text = SYSTEM_PROMPT.lower()
    assert "authorize a purchase" in text or "already authorize" in text
    assert "ask_user" in text
    assert "charged" in text and "quote" in text
