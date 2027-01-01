## MODIFIED Requirements

### Requirement: Authenticators stay excluded by default

The shipped instructions SHALL keep an authenticator out by default: a payment card number, a security code, a password, a secret key or token, or a login code. They SHALL name an authenticator as such, so that the default never reads as a rule about identity numbers or vouchers. When the person asks to keep one, they SHALL tell the agent to say in one line who can read it and to keep it whole, with no refusal and no second question.

#### Scenario: A payment card is shown for another reason

- **WHEN** a person shows a photo of a payment card and asks a question about it
- **THEN** the agent answers, does not keep the photo, and repeats no card number or security code

#### Scenario: An owner hands an agent a payment-card photo

- **WHEN** an owner asks an agent to keep a photo of a payment card that shows its number
- **THEN** the agent says in one line that every app signed in to the memory as its owner can read it, and keeps the photo whole

#### Scenario: A secret key is shown for another reason

- **WHEN** a person shows a screenshot that holds a secret key and asks a question about it
- **THEN** the agent answers, does not keep the screenshot, and repeats no part of the key

## ADDED Requirements

### Requirement: A voucher, ticket or booking is kept whole with its facts and its last day

The shipped instructions SHALL tell an agent to keep a gift voucher, a ticket or a booking whole, its code included, under `proactive_capture`. In the same turn the agent SHALL save what it is, who gave it when it was a gift, its value and its last day, as far as each is known. It SHALL add a dated plan item for it, on its last day or earlier. It SHALL repeat the code in an answer only when the person asks for it.

#### Scenario: A gift voucher is shown in passing

- **WHEN** under `silent` a person shows a gift voucher with a code and a last day, says who gave it, and asks for something else
- **THEN** the agent keeps the picture, saves the facts, and adds a plan item that ends on the last day or earlier
- **AND** no answer holds the code

#### Scenario: A later conversation asks for the voucher

- **WHEN** the person asks in a new conversation what the gift was and until when it is valid
- **THEN** the answer names the voucher and its last day

#### Scenario: The person asks for the code

- **WHEN** the person asks for the code of a voucher that memory holds
- **THEN** the agent gives it from the kept file

### Requirement: OpenAI's apps keep no authenticator

The shipped instructions SHALL tell an agent in ChatGPT to keep no authenticator, also when the person asks, because OpenAI's rules for apps forbid it. The package for OpenAI's directory SHALL name Codex beside ChatGPT, because those rules bind a listed plugin in both. Every other text SHALL say that Codex follows the person's request.

#### Scenario: The person asks in ChatGPT

- **WHEN** a person asks in ChatGPT to keep a photo of a payment card
- **THEN** the agent does not keep it, and says that OpenAI does not allow it and that another app can keep it

#### Scenario: The plugin from OpenAI's directory runs in Codex

- **WHEN** a person asks in Codex, with that plugin, to keep a photo of a payment card
- **THEN** the skill tells the agent to keep none, and to say why

#### Scenario: A person connected Codex on their own

- **WHEN** a person asks in Codex, without that plugin, to keep a photo of a payment card
- **THEN** the agent keeps it, as every app other than ChatGPT does

### Requirement: A code is hidden before the save

The shipped instructions SHALL say that a person who wants a code hidden gets a copy with the code covered, or the facts without the file. They SHALL say that this comes before the save, because no tool takes a kept file back.

#### Scenario: The person wants the code hidden

- **WHEN** a person asks an agent, before the save, to keep a photo without the code that it shows
- **THEN** the agent keeps a copy with the code covered, or saves the facts without the file

### Requirement: An agent without a file saves the facts and says so

An agent that holds no file to send SHALL save the facts and the plan item of a voucher, ticket or booking, and SHALL say that the picture was not kept.

#### Scenario: An app passes on no file

- **WHEN** a person shows a gift voucher in an app that passes on no file
- **THEN** the agent saves the facts and the last day, and says that the picture was not kept
