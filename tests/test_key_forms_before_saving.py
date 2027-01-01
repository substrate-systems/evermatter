"""The forms in which people paste a key, and the text that looks like one and stays."""

from __future__ import annotations

import pytest

from evermatter.governance import capture_redaction, scrubber
from evermatter.governance.principal import owner_principal, request_scope

# Built here, so that no text of a real key's form stands in the repository.
VALUE = "Ab3" * 7
CARD = "4111 1111 1111 1111"


@pytest.mark.parametrize("label", [
    "Access key: ", "API key: ", "API key = ", "Secret key: ", "Secret access key: ", "Private key: ", "access_token=",
    "client_secret=", "refresh_token: ", "STRIPE_SECRET_KEY=", "accessToken: ", '"apiKey": "', "**API key:** ", "| Secret key | ",
    "my API key is ", "the token is: ",
])
def test_a_key_after_its_label_is_removed(label):
    """Catches a label with a blank, with a word before it, or in a table or JSON, whose key stayed in the saved text."""
    kept = capture_redaction.redact(f"For the pier.\n{label}{VALUE}\nIt opens at nine.")
    assert VALUE not in kept.text and kept.removed == ("credential",)
    assert kept.text.startswith("For the pier.\n") and kept.text.endswith("\nIt opens at nine.")


@pytest.mark.parametrize("sample", [
    sample for form in scrubber.CREDENTIAL_PATTERNS for sample in form.samples if form.name != "authorization_bearer"
])
def test_a_key_of_a_known_form_is_removed_whole(sample):
    """Catches a form that leaves the end of a key in the text, such as what follows an underscore."""
    kept = capture_redaction.redact(f"Kept at the pier: {sample}\nNext line.")
    assert kept.removed == ("credential",)
    assert not any(part in kept.text for part in (sample[-12:], sample[len(sample) // 2:]))


@pytest.mark.parametrize("sign", [" ", "-", ".", "\u00a0", "\u202f"])
def test_a_card_number_is_removed_in_each_grouping(sign):
    kept = capture_redaction.redact(f"Paid with {CARD.replace(' ', sign)}. Thanks.")
    assert kept.text == "Paid with [card number removed, ends 1111]. Thanks."


@pytest.mark.parametrize("text", [
    "Access key: the one under the flower pot by the door",
    "API key: ask-the-harbour-office-for-it",
    "Private key: ~/.ssh/id_harbour_2031",
    "Private key: /etc/harbour/keys/gate-2031.key",
    "Sort key: harbour-2031-berth-north-17",
    "Licence key: HRBR-2031-BRTH-0017-NRTH",
    "The key is harbour-2031-berth-north-17",
    "pypi-packages-for-the-harbour-gate-2031-with-a-very-long-name-in-it",
    "The lot 2031.0412.1730.0017 arrived.",
])
def test_text_that_only_looks_like_a_key_stays(text):
    """Catches a wider form that takes a sentence, a path, a slug or a number of another kind out of a saved text."""
    assert capture_redaction.redact(text).text == text


@pytest.mark.parametrize("surface", ["rest", "transfer", "mcp"])
def test_the_notice_speaks_to_the_person_and_asks_only_an_agent_to_tell(surface):
    """Catches words for an agent on a page that shows the sentence to the person."""
    with request_scope(owner_principal(surface=surface)):
        said = capture_redaction.warning("text", ("credential",))
    assert said.startswith("Removed a password or key from the text before saving. The saved text shows where it was.")
    assert ("Tell the person" in said) is (surface == "mcp")
