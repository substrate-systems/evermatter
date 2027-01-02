"""The forms in which people paste a key, and the text that looks like one and stays."""

from __future__ import annotations

import pytest

from evermatter import commands
from evermatter.governance import capture_redaction, scrubber
from evermatter.governance.principal import owner_principal, request_scope

# Built here, so that no text of a real key's form stands in the repository.
VALUE = "Ab3" * 7
CARD = "4111 1111 1111 1111"


@pytest.mark.parametrize("label", [
    "Access key: ", "API key: ", "API key = ", "Secret key: ", "Secret access key: ", "Private key: ", "access_token=",
    "client_secret=", "refresh_token: ", "STRIPE_SECRET_KEY=", "accessToken: ", '"apiKey": "', "**API key:** ", "| Secret key | ",
    "my API key is ", "the token is: ", '"SecretAccessKey": "', "SharedAccessKey=", "Consumer key: ",
])
def test_a_key_after_its_label_is_removed(label):
    """Catches a label with a blank, with a word before it, or in a table or JSON, whose key stayed in the saved text."""
    kept = capture_redaction.redact(f"For the pier.\n{label}{VALUE}\nIt opens at nine.")
    assert VALUE not in kept.text and kept.removed == ("credential",)
    assert kept.text.startswith("For the pier.\n") and kept.text.endswith("\nIt opens at nine.")


@pytest.mark.parametrize("before", [
    "API key: vault/kv2/harbour/api_key=", "Secret key: harbour-2031-office/token=", "| Token | harbour-2031-api-token: ",
    "client_secret: prod-stripe-v2.api_key = ", "Access key: gate7-office-north/access_token=", "API key is vault/kv2/harbour/secret: ",
    "sk-estonia_2031-gate-password=", "glpat-harbour-north-office-2031-token: ", "dckr_pat_harbour-north-office-2031-token=",
])
def test_a_label_inside_the_value_of_another_label_hides_no_key(before):
    """Catches a first label that takes the second one for its value and leaves the key behind it in the text."""
    kept = capture_redaction.redact(f"{before}{VALUE} |\nNext line.")
    assert VALUE not in kept.text and kept.text.endswith("Next line.")


@pytest.mark.parametrize("sample", [
    "sk-ant-api03-" + "Ab3_" * 3 + "x-" * 30 + "9AA", "whsec_" + "Ab3/" * 7, "/bot123456789:AA" + "b1C" * 11 + "/getMe",
])
def test_a_key_with_signs_inside_it_is_removed_whole(sample):
    kept = capture_redaction.redact(f"See {sample} there")
    assert kept.removed == ("credential",) and "Ab3" not in kept.text and "b1C" not in kept.text and "9AA" not in kept.text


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
    "Access key: harbour-2031-berth-north-17",
    "Master key: cabinet-3-second-drawer",
    "API key: see-ticket-HRB-2031-0042",
    "| Token | tests/test_harbour_2031.py |",
    "| Token | infra/harbour/2031/tokens.md |",
    "The secret is harbour-2031-berth-north",
    "sk-learn_model_selection_cross_val",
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


def test_the_notice_about_a_context_names_the_context_in_both_sentences():
    _content, _context, warnings = commands._kept_observation_text("Plain.", f"Access key: {VALUE}")
    assert warnings == ["Removed a password or key from the context before saving. The saved context shows where it was."]
