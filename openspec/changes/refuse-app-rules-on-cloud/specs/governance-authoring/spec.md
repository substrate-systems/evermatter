## ADDED Requirements

### Requirement: A Cloud cell refuses policy that no caller can meet

In Cloud mode, `propose`, `commit`, `resume` and a standing grant SHALL refuse a change that adds or alters a rule or a grant for an audience other than `owner`, or that newly sets `default_deny`. The refusal SHALL come before any policy file, proposal or receipt is written, and SHALL say what works instead. An entry that is already stored SHALL NOT block another change. Outside Cloud mode, this SHALL NOT apply.

#### Scenario: A rule for one app is refused

- **WHEN** the owner of a Cloud cell proposes a rule, a standing grant or `default_deny` for an audience other than `owner`
- **THEN** the operation refuses with `RULE_WITHOUT_EFFECT_ON_CLOUD`, and the policy files, the proposals and the receipts are unchanged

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

A Cloud cell SHALL NOT refuse suspend, undo, revocation, removal or an offline restore because of an entry without effect. A publication that has already begun SHALL finish. The cell SHALL keep stored entries as they are and SHALL NOT give them another meaning.

#### Scenario: An owner withdraws an old rule

- **WHEN** a Cloud cell holds a rule for one app
- **THEN** the owner can suspend it, remove it, change its audience to `owner`, or undo the change that added it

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

A standing grant that is requested without a grant id SHALL return a proposal under an id that the server makes, and SHALL open no access until the owner commits that proposal. The result SHALL say that nothing is granted yet. When an identical grant is active, the operation SHALL return its id and write nothing. A request that carries an id SHALL work as before.

#### Scenario: A person grants standing access through an app

- **WHEN** the owner calls `governance.grant_standing` with a scope, an audience and a level, and without an id
- **THEN** the result carries a proposal and the new grant id, and the active policy is unchanged
- **AND** `governance.commit` of that proposal activates the grant, and `governance.revoke_standing` with that id withdraws it

#### Scenario: The same access is asked for twice

- **WHEN** an active grant already has the requested scopes, audience, level and terms
- **THEN** the result names that grant, and no proposal and no policy file is written
