## Context

A connector recall has three steps. The engine compiles a packet. The release rules filter it. `fitted_recall` then turns it into the reply and cuts it to the caller's `max_chars`, 6,000 characters when the caller names no size.

- The engine reads up to 2,400 characters of profiles, 1,200 for one domain.
- The fit takes the whole block away when the reply is still too long. The notices, the agenda and the saving policy fill much of the same room.
- The engine leaves a profile out when the conversation's token says that it was delivered.
- `compile_session_profile` already reads the whole profile of a product, applies the release rules and counts what it could not show. It starts from a folder or a repository. A chat app has neither.

## Goals / Non-Goals

**Goals:** every goal of the product reaches an assistant that has only the connector, in the first reply that is about this product. The skills are known by name.

**Non-goals:** the profile before the first recall (no client without hooks offers a moment for it). A larger profile than the ceiling of the session start. A change of the engine.

## Decisions

### 1. The connector's last step adds it

`fitted_recall` completes the block after the engine and after the release, in the same read snapshot. The engine keeps deciding which products a message is about, in which order, and whether the conversation holds them already. So the packet and its token stay byte for byte, whichever engine compiled them.

**Alternative:** larger budgets in the engine. They would grow every reply for every client, the fit would still cut the block, and an engine that is being ported would change under the port.

### 2. Every line of the first product, the others as before

The step takes the first product of the released block and reads its whole profile with the function of the session start, given the domain instead of a folder. The ceiling is the same, `SESSION_PROFILE_MAX_CHARS`, and so is the sentence that counts what does not fit. Other products and parent domains stay as the engine served them.

### 3. It stands beside the caller's size

The whole profile does not take room from what the message reached, and it is not cut by the fit. The reply can therefore be longer than `max_chars`, at most by the ceiling, once for each product in a conversation. The description of `max_chars` says so in a few words. A caller that asks for less than the default gets no completion, because it asked for a small reply on purpose. Its block says how many lines are missing.

### 4. A failure leaves the shorter profile

When the whole profile cannot be read, or time runs out, the reply keeps what the engine served, with its count of missing lines. A recall never fails for this and waits no longer than its own deadline.

### 5. The release rules decide on every added line

The added lines pass the same guard as at a session start, for the same caller, before the reply leaves. A line that the caller may not see is neither shown nor counted.

### 6. Delivered means shown

The delivery record is written from the reply after the fit. When the fit takes the block away or the completion fails, the record says so, and the next recall brings it again.

### 7. Skills by name

When the fit has to cut the skills, it keeps their names, up to 600 characters, and counts the names that it leaves out. A name works in place of a ref in `read_page`. Collections are only counted.

### 8. A client with hooks

Its session already holds the profile from the start. An assistant there that also calls `recall_context` gets it a second time, once for each product. The request carries nothing that tells the two apart. The cost is accepted: a goal shown twice costs room once, and a goal never shown costs the answer.

### 9. A read door in front of the service

A recall can be answered by a separate read process with an engine in another language. That process releases a reply only after it compared the access rules again for the pages that the engine named. The completion would add pages that the engine did not name. So the read process hands this one recall to the service: the first about a product whose profile is cut, once for each product in a conversation. Every other recall stays there.

**Alternatives:** the same completion inside the read process, with its pages in the second comparison. It is faster, and it can follow without a change of the contract. The whole profile in the engine: the same rules in two languages, for a step that reads what one language already prepared.

### 10. Proof

- Tests: a profile longer than the engine's budget arrives whole; a small `max_chars` keeps the short one; a restricted caller sees no trace of a withheld line; a failed read keeps the short one; a second recall does not repeat it; the engine's packet is the same bytes with and without the step.
- A real assistant with the connector only, on a made-up product whose deciding goal lies past the old cut: three runs with the change and three without. It ships when the answer weighs that goal in three of three with it.
- The time that the step adds to a recall is measured on a large store. It must stay below a tenth of the recall's own deadline.

## Risks / Trade-offs

- **A longer first reply.** At most the ceiling, once for each product.
- **The deciding goal can lie past the ceiling.** The count says so, and names the page.
- **Two readings of one page.** Both run in one snapshot, so they agree.
