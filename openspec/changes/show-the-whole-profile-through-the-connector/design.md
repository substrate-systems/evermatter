## Context

A connector recall has three steps. The engine compiles a packet. The release rules filter it. `fitted_recall` then cuts the reply to the caller's `max_chars`, 6,000 characters when the caller names no size.

- The engine serves up to `domain_profile_max_chars` (1,200) of one profile and `profiles_max_chars` (2,400) of all profiles. Python sends both numbers with each request.
- The packet already holds the profiles beside `max_chars`. The fit then counts them again, and takes the block away early.
- The continuity token holds the generation of each profile that the reply served. A generation is a digest of the served lines, the counts of the missing and expired ones, and the meanings of their categories. A profile that the token holds comes back as `unchanged`, without lines.

## Goals / Non-Goals

**Goals:** every goal of the product that a message is about reaches an assistant that has only the connector, at its first default recall about that product. The assistant knows the names of the person's skills.

**Non-goals:** the profile before the first recall. A client without hooks reads only the server's opening text then, which has a fixed length and comes before any product is known. Which products a message is about, and how many: `profile_domains_max` keeps the two that fit the message best, whatever room is left. A bound project's own products have a cap of their own.

## Decisions

### 1. The engine serves the whole profile, with a budget of the request

A connector recall of at least the default size sends a larger number for both budgets: the new vault setting `connector_profiles_max_chars`, 12,000 by default and at most 16,000. It is higher than the 8,000 of a session start because the engine counts the reference of each line too. For each of the two budgets the larger value holds, so the setting never lowers what an owner set. A vault that switched its profiles off with a budget of 0 stays without them.

So one place decides which lines are served, released, counted and recorded:

- A second product that no longer fits is named within the bound of decision 3, not recorded, and comes whole when a later message is about it.
- An edit of any line within the budget changes the generation, so the profile is sent again. So does a line that is added or removed past the budget, because the count of missing lines changes. An edit of a line past the budget does not. The count tells the assistant to read the page.
- The release rules judge the goal with its authored qualifiers. Restricted profile selection reads only admitted titles, topics and lines. The terminal check decides the admitted units that supply the profile and skill counts, including those left out of the reply.

Python uses the same numbers when it answers a recall itself, so both engines give one reply. The numbers depend on the request, so they go into the part of the settings that is made for each request, not into the part that is kept for the vault. The total also bounds the definitions of the categories that the served lines use; more lines may bring more of them.

**Alternative:** complete the profile after the engine. It was designed first and rejected. The token would call the short form delivered, so a second product and an edit past the cut would never arrive. The added lines would also need a second release and a second read.

**Alternative:** raise the two ordinary budgets. Every client would get longer packets, also the ones whose session start already showed the profile.

### 2. Only recalls of the default size or more

Full detail, the CLI, REST and the hooks keep the ordinary budgets. So does a caller that asks for less than the default size: it gets the shorter profile, and the fit may cut it. The generation of a shorter form differs from that of the whole one, so a later recall of the default size sends the whole profile. A small recall in between makes the whole profile come once more. So a reply that holds the profiles whole does not send the assistant to full detail for more skills; it names the search instead.

### 3. Profiles stand beside the size

The fit no longer counts or cuts the profiles of such a recall. Their own budget bounds them. The packet already works this way, and now the reply does too. The text of `max_chars` in the tool says it in a few words. The whole reply can then be as long as `max_chars`, the profiles and what decision 5 puts beside the size together. In JSON the profiles take more characters than the budget counts, up to about one and a half times.

The key `domain_profiles` stands last in the text that the server sends, after every other key. The transport adds the save notice, the unsettled saves and the reporting detail after the tool has returned. For such a recall it puts them before the profiles, because nothing else tells the person that a save failed.

Inside the block, `profiles` stands after the definitions and `about`. A profile with lines states how many lines it shows before them. Only the names of the profiles that are left out follow. A client that cuts a long reply then loses those names first, then the end of the profiles and nothing else, and the assistant can see that lines are missing and read the page.

A compact connector recall of any size names at most 3 of the profiles that it leaves out, and `omitted_more` counts the others. The order is that of the packet's list: first the profiles that had no room, each selected product before the wider ones above it, and then those past a cap: the selected products past `profile_domains_max` and a bound project's own past `profile_subject_domains_max`. Without that bound the list holds one name for each product that matched. It then grows with the memory: at the default size nothing counts it, and below that size it takes the room of the goals. The engine gets the bound with each request, as it gets the two budgets, and cuts the list itself, so both engines give one reply. The bound is a constant and not a vault setting, because a name past the third helps no answer and a search finds the page. Full detail, REST, the CLI and the hooks name every such profile, as before. Every other reply changes its order only as decision 7 says.

### 4. The missing count travels

The connector's short form drops the count of lines that a profile left out. It keeps that count when it is not 0 and the profile is shown, so the assistant can say that goals are missing and read the page. A smaller recall can still omit the profile block when the reply is fitted, and the reply says which block it cut.

### 5. Skills by name

When the reply describes only some skills, it names the others, up to 600 characters, beside the size as well, and counts what is left. A vault that sets `skills_names_max_chars` lower keeps its own bound, and 0 turns the names off here too. A skill, a list or a profile in an `excluded` folder is neither named nor counted, for the owner too. All that the names add stands beside the size: the sentence that opens a skill by its name, and the whole block where it holds nothing else. Otherwise a tight reply gives up a page that it found, or the reason of a failed save, for names that nobody asked for. Below the default size it keeps the count alone, as today. The names come from the packet. A name works in place of a ref in `read_page`. Collections stay a count.

The note that the list may be behind counts only skill pages that the caller may see. It counted every waiting page before, so a restricted caller learned that a hidden skill was just written. A page that the release rules cannot decide, such as a deleted one, does not count for that caller. The note is then absent although a skill that the caller could see may have been deleted: a missing note costs one failed read, and a false one tells of a hidden page.

### 6. A client that does not send the token back

The server knows what a conversation holds only from the token. Some clients do not return it. They then get the whole profile with each recall about the product, as they get the shorter one today. That costs tokens. When messages keep naming two products, the first can fill the budget each time, and the second is then only named, where today it gets a short form. The register of a product that is only named is missing from that reply too. The assistant can read its page. The tool's description already asks for the token.

A client with hooks has the profile from its session start and gets it once more from its first own recall. The request carries nothing that tells the two apart.

### 7. A connector reply begins with its outcome

`user_summary`, `limits` and `next_action` stood late in the reply, in the order in which the packet is built. A client that cuts a long reply then loses them. They now stand first in every connector reply, in that order, in full detail too. Only the order changes. The packets of REST, the CLI and the hooks keep theirs, because a program reads them by key.

The text of the reply is also written in lines: every part of more than 200 characters gets a line end after each of its entries, at each depth. So each goal of a profile stands in a line of its own, and the count of the lines stands before them. A chat app may cut a long reply at a line end. Nobody measured it, and the app may read the structured form instead, where this changes nothing. If it cuts so, it loses the goals after the cut and no more. The values stay the same, and the line ends count against `max_chars`.

### 8. Proof

Free tests, on both engines where recall has two:

- A profile longer than the ordinary budget arrives whole at the default size, also when save notices fill much of the reply.
- Two products in one message, then a message about the second alone: its whole profile arrives.
- An edited last line within the budget arrives with the next recall. Past the budget, the count of missing lines stays.
- A small recall first, then a default one: the whole profile arrives.
- No token: each recall holds the profile.
- A restricted caller sees no trace of a withheld line, also when its page holds one of the lines past the ordinary budget.
- The other parts of the packet are equal with the larger and the ordinary budgets, with three exceptions: the registers follow the profiles that are served, `continuity` holds their generations, and `budget.serialized_chars` counts their text.
- 20 and 80 matching products, at the default size and one character below: three names and a count, after the goals, within the size and, from the default size up, the profiles' budget.
- In the text that the server sends, the profiles stand last, also beside a save notice, unsettled saves and the reporting detail.
- A line whose category sends the recall back to Python gives the same reply.
- REST and hook packets are unchanged, byte for byte, with one exception: decision 5 applies there too. A skill, a list or a profile in an `excluded` folder is left out, and only a waiting page that the caller may see gives the note. A reply in full detail holds the same fields and values.
- A short reply, a default one and one in full detail begin with the summary, the limits and the next step.
- A reply that drops the names of lists for room keeps its profiles whole.
- More skills than fit: every name up to the bound, and a count. A lower bound of the vault holds, and 0 names none.
- A waiting page of a withheld skill, written or deleted, leaves a restricted caller's reply unchanged, and the owner gets the note. One in a closed folder gives nobody the note.
- A cut at a line end before the last goal keeps every goal before it and the count.
- Over a range of sizes, the text with its line ends stays within `max_chars`.

A real assistant with the connector alone, on a made-up product whose deciding goal stands last. The answer had to weigh that goal, and did. No run without the change is needed: the old reply cannot hold the line, which a free test shows.

No run in a chat app is part of the proof: its own memory and its changing limits would decide the result. The order of decision 7 and its line ends decide what a cut would lose there. The whole reply is `max_chars`, the profiles in JSON and what decision 5 puts beside the size together: the names, the sentence that opens a skill by its name, and the block around them.

The length of the block is measured on real profiles before the merge. The time of a recall with a whole profile is compared with the shorter one on a large store. It must stay within the noise of repeated runs, because no read is added. The exception is a recall that the read engine hands back to Python for the meaning of a category.

## Risks / Trade-offs

- **Longer replies.** With the shipped numbers a default reply can grow from 6,000 characters to about 25,000: the profiles have 12,000, JSON writes them up to one and a half times as long, and the names of skills add 600. That is the length for a memory with long profiles, and the assistant's context and the person's usage pay for it. Within one conversation, a client that returns the token pays once for each product, and again after an edit or a smaller recall. A client that drops the token pays on every recall about the product. An owner can lower the setting.
- **A chat app may cut a long reply on its side.** This is not measured. The outcome stands first, the profiles stand last, each goal stands in a line of its own, and an owner can lower the setting. After the release, one recall is read back whole in a client without hooks, which shows what the server sends and not what a chat app keeps.
- **A weakly related product may also arrive whole.** The strongest comes first. `profile_domains_max` ends the list of selected products, and the budget ends what is served of them.
- **A third product of one message is only named.** Raising `connector_profiles_max_chars` does not change that; `profile_domains_max` does.
