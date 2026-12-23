from app.api.chatbot import ChatMessage, _is_vkt_related


def test_vkt_product_and_shopping_questions_are_allowed():
    assert _is_vkt_related("Show me silk sarees for a wedding under 10000", [])
    assert _is_vkt_related("Do you have wholesale pricing for cotton sarees?", [])
    assert _is_vkt_related("Can I track my VKT order?", [])


def test_unrelated_conversations_are_rejected():
    assert not _is_vkt_related("Explain quantum computing", [])
    assert not _is_vkt_related("Write a Python program to sort a list", [])
    assert not _is_vkt_related("Who won the cricket match yesterday?", [])


def test_short_followup_is_allowed_after_a_vkt_question():
    history = [ChatMessage(role="user", content="I am looking for a blue silk saree for a wedding.")]
    assert _is_vkt_related("Show me cheaper ones", history)


def test_greetings_are_allowed():
    assert _is_vkt_related("Vanakkam", [])
    assert _is_vkt_related("Thank you", [])
