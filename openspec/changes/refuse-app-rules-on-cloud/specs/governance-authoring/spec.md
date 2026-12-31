## ADDED Requirements

### Requirement: A Cloud cell refuses policy that no caller can meet

In Cloud mode, `propose`, `commit`, `resume` and a standing grant SHALL refuse a change that adds or alters a rule or a grant for an audience other than `owner`, or that newly sets `default_deny`. The refusal SHALL come before any policy file, proposal or receipt is written. It SHALL say what works instead of a rule, and that a grant for another audience opens nothing. An entry that is already stored SHALL NOT block another change. Outside Cloud mode, this SHALL NOT apply.

#### Scenario: A rule for one app is refused

- **WHEN** the owner of a Cloud cell proposes a rule, a standing grant or `default_deny` for an audience other than `owner`
- **THEN** the operation refuses with `RULE_WITHOUT_EFFECT_ON_CLOUD`, and the policy files, the proposals and the receipts are unchanged
- **AND** the refusal names no id that the server made and the owner never sent

#### Scenario: A proposal from an earlier release is checked again

- **WHEN** a proposal that adds a rule for one app was stored before the cell refused such rules
- **THEN** its commit refuses, and the active policy is unchanged

#### Scenario: A rule for the owner is accepted beside an old rule

- **WHEN** a Cloud cell holds a rule for one app, and the owner proposes a rule for `owner`
- **THEN** the proposal and its commit succeed

#### Scenario: Another server keeps its rules for other people

- **WHEN** the owner of a server outside Cloud mode proposes a rule for an audience other than `owner`
- **THEN** the server accepts, lists and explains it as before

### Requirement: Policy without effect can always be withdrawn

A Cloud cell SHALL NOT refuse suspend, undo, revocation or an offline restore because of an entry without effect. A publication that has already begun SHALL finish. The cell SHALL keep stored entries as they are and SHALL NOT give them another meaning.

#### Scenario: An owner withdraws an old rule

- **WHEN** a Cloud cell holds a rule for one app
- **THEN** the owner can suspend it, change its audience to `owner`, or undo the change that added it
- **AND** no public operation removes a stored rule

### Requirement: A leftover that cannot run does not block the owner

A suspend, resume or undo can stop after it stored its proposal and before its publication began. When that proposal has run out, or a Cloud cell refuses its policy, the next suspend, resume or undo SHALL expire the leftover and run. A leftover that may still run SHALL finish first, as before. A publication that has begun SHALL NOT expire.

#### Scenario: A leftover ran out

- **WHEN** a resume stopped before its publication began, its proposal ran out, and the owner asks for an undo
- **THEN** the leftover expires and the undo runs, on every server

#### Scenario: A Cloud cell refuses a leftover

- **WHEN** a leftover would resume a rule for one app on a Cloud cell, and the owner asks for an undo
- **THEN** the leftover expires without resuming the rule, and the undo runs

### Requirement: A Cloud cell names policy without effect

On a Cloud cell, `list` SHALL name to the owner the stored entries without effect, by kind. `explain` and `simulate` SHALL refuse an owner's question about an audience other than `owner`. Doctor SHALL report the number of such entries by kind, without an id, an audience or a scope. A suspended rule SHALL NOT be named or counted.

#### Scenario: The owner asks what one app reads

- **WHEN** the owner of a Cloud cell calls `explain` or `simulate` for an audience other than `owner`
- **THEN** the operation refuses and names `owner` as the audience to ask about

#### Scenario: The owner lists the policy

- **WHEN** a Cloud cell holds a rule for one app, and the owner calls `list`
- **THEN** the reply names the rule as an entry without effect and says how to withdraw it
- **AND** the same `list` outside Cloud mode carries no such mark

### Requirement: A standing grant is reviewed before it opens access

Where policy is not published as one generation, a standing grant that is requested without a grant id SHALL return a proposal under an id that the server makes. It SHALL open no access until the owner commits that proposal. The result SHALL say that nothing is granted yet, and what the level opens in plain words. When an identical grant is active, the operation SHALL return its id and write nothing.

#### Scenario: A person grants standing access through an app

- **WHEN** the owner calls `governance.grant_standing` with a scope, an audience and a level, and without an id
- **THEN** the result carries a proposal and the new grant id, and the active policy is unchanged
- **AND** `governance.commit` of that proposal activates the grant, and `governance.revoke_standing` with that id withdraws it

#### Scenario: The same access is asked for twice

- **WHEN** an active grant already has the requested scopes, audience, level and terms
- **THEN** the result names that grant, and no proposal and no policy file is written

### Requirement: A standing grant with a chosen id activates at once

Where policy is not published as one generation, a standing grant that carries a grant id SHALL be active when the call returns, with no proposal. Only the command line and the REST interface SHALL take that id. The public tool SHALL NOT accept it, so a grant through an app is always proposed first.

#### Scenario: An operator grants under a chosen id

- **WHEN** the owner sends a standing grant with an id on the command line or over REST
- **THEN** the grant is active under that id, and the result carries no proposal

#### Scenario: An app sends an id

- **WHEN** an app calls `governance.grant_standing` with a grant id
- **THEN** the call is refused, and the active policy is unchanged

### Requirement: A proposal is not reported as saved

An operation that only proposes SHALL say that nothing is in force or written yet, and SHALL name the operation that commits it. This SHALL cover a proposed policy change, a standing grant without an id, and the preview of a companion update. The result SHALL NOT say that the change is saved.

#### Scenario: A person proposes a rule through an app

- **WHEN** the owner calls `governance.propose` with a changed rule
- **THEN** the first sentence says that the rules are not in force yet, and whether they may open more than now on the pages that exist
- **AND** it says that pages added later follow the rules too
- **AND** only the result of `governance.commit` says that the change is saved

### Requirement: Published policy names the way to change a grant

Where policy is published as one generation, a grant is one file among the rules. A standing grant and its revocation SHALL refuse there before any write, in words that name the operations that work. The refusal of a revocation SHALL give the document that withdraws the grant. On a Cloud cell, `list` SHALL name only ways that the store takes.

#### Scenario: An owner withdraws a grant from published policy

- **WHEN** the owner calls `governance.revoke_standing` for an active grant on such a store
- **THEN** the refusal gives a document for `governance.propose`, and its commit leaves the grant for `owner` alone
