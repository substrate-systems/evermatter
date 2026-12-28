## Context

A connector recall has three steps. A packet is compiled, by the read engine for a caller with unrestricted access and by Python for every other caller. The release rules filter it. `fitted_recall` then cuts a compact reply to the caller's `max_chars`, 6,000 characters when the caller names no size and 8,000 at most.

- A packet holds up to `domain_profile_max_chars` (1,200) of one profile and `profiles_max_chars` (2,400) of all profiles.
- The packet already holds the profiles beside `max_chars`. The fit then counts them again, and takes the block away early.
- `profile_domains_max` (2) bounds the products that a message selects. A bound project's own products have a cap of their own, and the wider subjects above a selected product join it.
- The continuity token holds the generation of each profile that the reply served. A generation is a digest of the served lines, the counts of the missing and expired ones, and the meanings of their categories. A profile that the token holds comes back as `unchanged`, without lines.

## Goals / Non-Goals

**Goals:** when a message selects a product, an assistant that has only the connector gets every goal of that product that the budget holds, at its first recall of the default size. It learns that goals are missing when the budget does not hold them. It knows the names of the person's skills.

**Non-goals:** the profile before the first recall. A client without hooks then reads only the server's opening text, which has a fixed length and comes before any product is known. Which products a message selects, and how many, stays as it is, except for a caller with limited access (decision 7).

## Decisions

### 1. The packet serves the whole profile, with a budget of the request

A connector recall of at least the default size has a larger budget: the vault setting `connector_profiles_max_chars`, 12,000 by default and at most 16,000. It is higher than the 8,000 of a session start because this budget counts the reference of each line too. For each of the two ordinary budgets the larger value holds, so the setting never lowers what an owner set. A vault that switched its profiles off with a budget of 0 stays without them. With the setting at 0, the ordinary budgets hold.

So one place decides which lines are served, released, counted and recorded. An edit of any line within the budget changes the generation, so the profile is sent again. So does a line that is added or removed past the budget, because the count of missing lines changes. An edit of a line past the budget does not.

Python and the read engine use the same numbers and give one reply. The numbers depend on the request, so they go into the part of the engine's settings that is made for each request, not into the part that is kept for the vault. The budget also bounds the definitions of the categories that the served lines use.

**Alternative:** complete the profile after the packet. It was designed first and rejected. The token would call the short form delivered, so a second product and an edit past the cut would never arrive. The added lines would also need a second release and a second read.

**Alternative:** raise the two ordinary budgets. Every client would get longer packets, also the hooks on each turn. The chosen way keeps a part of that cost, for a client with hooks that recalls by itself (decision 9).

**Alternative:** keep the short form and its count, and let the assistant read the page. That is the cheapest reply. It makes every goal past the cut depend on one more call that the assistant has to choose to make. A profile past the budget still depends on it, so a check with a real assistant covers that case (task 2.8).

### 2. A product without room whole gets the short form

A profile is served in the fullest of two forms that has room: whole, then within the two ordinary budgets, as on every other surface, with the count of its missing lines. Only a profile that has no room in either form is named in `omitted`.

- The first profile that has no room whole ends the whole form for the profiles after it too, so a weaker product never gets more than a stronger one.
- The short forms have `profiles_max_chars` for themselves, also when the whole profiles used up the larger budget. Without that, a long first profile would leave a second product nothing, where that product had its short form before this change.
- A generation belongs to its form. A profile that the token holds whole stays `unchanged`, even in a message where it would have no room. One that was served short comes whole as soon as it has room: with the token, that is the next message about it.

With the shipped numbers, all lines of the profiles together therefore take at most 12,000 and 2,400 characters.

### 3. From the default size up, in full detail too

A caller that asks for less than the default size gets the ordinary budgets, and the fit may cut the profiles further. So do REST, the CLI and the hooks.

A connector recall in full detail serves the same forms as a compact one. It served the short form at first. The token then held the generation of that form, and the next default recall sent the whole profile again. The replies themselves send an assistant to full detail for a list that was cut, so this happened in ordinary use.

A recall below the default size still leaves the short form in the token. The next recall of the default size then sends the whole profile once more. A client that drops the token pays for the whole profile in full detail too, so a reply that holds whole profiles names the search, and not full detail, for the skills that it does not list.

### 4. Profiles stand beside the size

The fit of a compact recall no longer counts or cuts whole profiles and the short forms beside them. Their own budget bounds them. The packet already works this way, and now the reply does too. The text of `max_chars` in the tool says it in a few words.

The parts of a compact reply are then bounded one by one:

- `max_chars`: 6,000 by default and 8,000 at most.
- The lines and definitions of the profiles: 12,000, and 2,400 more for short forms. The budget counts a line as `domain_profiles.item_line` writes it, with its label, its categories and its reference.
- The names of skills (decision 8): 600, the sentence that opens one, and the block around them.
- At most three names of profiles that are left out, and the few fixed sentences of the profile block.

In JSON, a line has the names of its fields where the budget counts the profile's label. With one category that is 21 characters more than the budget counts, less the length of the label, and one more for each quotation mark or backslash in the text. The transport sends the reply twice, as text and as a structured copy. The numbers above are for one of them.

The key `domain_profiles` stands last in the text that the server sends, after every other key. The transport adds the save notice, the unsettled saves and the reporting detail after the tool has returned. For such a recall it puts them before the profiles, because nothing else tells the person that a save failed.

Inside the block, `profiles` stands after the definitions and `about`. A profile with lines states how many lines it shows before them. Only the names of the profiles that are left out follow. A client that cuts a long reply then loses those names first, then the end of the profiles, and the assistant can see that lines are missing and read the page.

A compact connector recall of any size names at most 3 of the profiles that it leaves out, and `omitted_more` counts the others. The order is that of the packet's list: first the profiles that had no room, each selected product before the wider ones above it, and then those past a cap: the selected products past `profile_domains_max` and a bound project's own past `profile_subject_domains_max`. Without that bound the list holds one name for each product that matched. It then grows with the memory: at the default size nothing counts it, and below that size it takes the room of the goals. The read engine gets the bound with each request and cuts the list itself. The bound is a constant and not a vault setting: the list is a pointer to further reading, and a search finds the same pages. Full detail, REST, the CLI and the hooks name every such profile, as before.

### 5. The missing count travels

A compact reply dropped the count of lines that a profile left out. It now keeps that count when it is not 0 and the profile is shown, at any size, so the assistant can say that goals are missing and read the page. The packets of REST, the CLI and the hooks always held it. A smaller recall can still omit the profile block when the reply is fitted, and the reply says which block it cut.

### 6. A line as its author wrote it

A connector recall of the default size or more serves each profile line with its tags and with the remark in brackets at its end. The parser takes both off a sentence. `Never ship on a Friday (except a security fix)` then reads as a rule without its exception. The session start already prints the line whole, through the same function (`session_units.authored_text`). Every other recall keeps the shorter text, so its packets do not change.

### 7. A caller with limited access

Two rules changed on every surface, REST, the CLI and the hooks included. The read engine answers only callers with unrestricted access, so both live in Python.

**The choice of profiles.** A caller from whom the release rules may withhold a page or a line had its profiles chosen like the owner: by the meaning of each profile page that it may see, and by keywords over the whole text of those pages. Both follow every word of a page, a withheld line included, so a message could show that a withheld line exists. Now every profile page is decided line by line first. The keyword reading then scores the page's title, its topic and the lines that were admitted, with statistics over that text alone. The reading by meaning does not run for such a caller, because the stored vectors cover the whole page. `selection` is `lexical` for it, and never `semantic`.

This has three costs:

- A message that names a product in other words than its profile no longer brings the profile to such a caller.
- In a memory with few profiles, the product's own name is often not enough either. The keyword score of a rare word grows with the number of profile pages. A word that stands on one page of `n` adds at most `2.5 * ln((n - 0.5) / 1.5)`. One such word therefore reaches the shipped `profile_lexical_floor` of 8.5 only from 46 profile pages on, and two together from 9 on. The keyword reading had the same statistics before, but the reading by meaning then chose the profile in its place. A bound project's own products do not depend on the score. An owner can lower the floor, for every caller at once.
- The deciding of every profile page now happens on each recall with a message, where before it covered only the chosen ones.

**The release check.** The terminal check decides the units that a block was made from, right before the reply leaves. It decided only the lines that were shown, and nothing for a profile that the token holds. It now decides every admitted line of a profile whose missing or expired lines are counted, every line behind an `unchanged` profile, and every listed, named or counted skill, also behind an `unchanged` list. Each count and each generation rests on those. When one of them may no longer be released, the whole block is withheld as `unavailable`, and the next recall compiles it anew.

### 8. Skills by name

When a compact reply of the default size or more describes only some skills, it names the others, up to 600 characters, beside the size as well, and counts what is left. A vault that sets `skills_names_max_chars` lower keeps its own bound, and 0 turns the names off here too. All that the names add stands beside the size: the sentence that opens a skill by its name, and the whole block where it holds nothing else. Otherwise a tight reply gives up a page that it found, or the reason of a failed save, for names that nobody asked for. Below the default size it keeps the count alone, as before. A name works in place of a ref in `read_page`. Collections stay a count.

A page in an `excluded` folder is no page for any caller, the owner included, so such a skill is neither named nor counted. That rule existed before this change (`CallerView.sees`).

The note that the list may be behind counts only skill pages that the reader has by that same rule. A caller with limited access already had this. For the owner every waiting page counted, one in an `excluded` folder too, although no list would ever show it. A page that the release rules cannot decide, such as a deleted one, does not count for a caller with limited access. The note is then absent although a skill that this caller could see may have been deleted: a missing note costs one failed read, and a false one tells of a hidden page.

### 9. Who pays more than once

**A client that does not send the token back.** The server knows what a conversation holds only from the token. The tool's description asks for it, and nothing makes a client return it. Such a client gets the whole profile with each recall about the product, as it got the short one before. When messages keep naming two products, the first can fill the larger budget each time, and the second then stays in its short form with its count.

**A client with hooks.** It has the profile from its session start, and gets it once more from its first own recall. The server knows the name of the client from the handshake (`command_surface.mcp_caller_identity`), and does not use it to spare that copy. The name says which program calls. It does not say that the plugin with the hooks is installed there, that its session start ran in time, or which product it printed: the session may have started in another folder, or the talk may have moved to another product. When the server guesses wrong, the assistant misses goals and nothing says so. When it guesses right, it saves one copy for each product. A fact that the client itself sends would be sound. None exists today.

### 10. A recall reply begins with its outcome

`user_summary`, `limits` and `next_action` stood late in the reply, in the order in which the packet is built. A client that cuts a long reply then loses them. They now stand first in every recall reply through the connector, in that order, in full detail too. Only the order changes. The packets of REST, the CLI and the hooks keep theirs, because a program reads them by key.

The text of the reply is also written in lines: every part of more than 200 characters gets a line end after each of its entries, at each depth. So each goal of a profile stands in a line of its own, and the count of the lines stands before them. How a chat app shows a long reply to its model is not known: it may cut the text at a line end, or read the structured copy, where this changes nothing. The values stay the same, and the line ends count against `max_chars`.

### 11. Proof

Free tests, on both engines where recall has two:

- A profile longer than the ordinary budget arrives whole at the default size, also when save notices fill much of the reply, and in full detail.
- Two products in one message: the first whole, the second in its short form with its count, also when the first fills the larger budget. It is only named when the short form has no room. Then a message about the second alone: its whole profile arrives.
- A default recall, one in full detail and a default one again, with the token: the profile is sent once.
- An edited last line within the budget arrives with the next recall. Past the budget, the count of missing lines stays.
- A small recall first, then a default one: the whole profile arrives.
- No token: each recall holds the profile.
- A caller with limited access sees no trace of a withheld line, also when its page holds one of the lines past the ordinary budget. A withheld line cannot select a profile. A line or a skill that is only counted, and is then withheld before the reply leaves, withholds the block.
- The other parts of the packet are equal with the larger and the ordinary budgets, with three exceptions: the registers follow the profiles that are served, `continuity` holds their generations, and `budget.serialized_chars` counts their text.
- 20 and 80 matching products, at the default size and one character below: three names and a count, after the goals, within the size and, from the default size up, the profiles' budget.
- In the text that the server sends, the profiles stand last, also beside a save notice, unsettled saves and the reporting detail.
- A line whose category sends the recall back to Python gives the same reply.
- For the owner, the setting changes no byte of a packet of REST, the CLI or the hooks. What changes there on purpose is in decisions 7 and 8.
- A short reply, a default one and one in full detail begin with the summary, the limits and the next step.
- A reply that drops the names of lists for room keeps its profiles whole.
- More skills than fit: every name up to the bound, and a count. A lower bound of the vault holds, and 0 names none.
- A waiting page of a withheld skill, written or deleted, leaves a restricted caller's reply unchanged, and the owner gets the note. One in a closed folder gives nobody the note.
- A cut at a line end before the last goal keeps every goal before it and the count.
- Over a range of sizes, the text with its line ends stays within `max_chars`.

Checks with a real assistant ran on an earlier state of this change, with the deciding goal in the last line of the reply, which is the easiest place. They do not cover the final code. Task 2.8 names the ones to run before the merge. They run in a coding client with the connector alone. No run in a chat app is part of the proof: its own memory and its changing limits would decide the result.

## Risks / Trade-offs

- **Longer replies.** Decision 4 bounds them, and the assistant's context and the person's usage pay for them. With the token, a conversation pays once for each product, and again after an edit or a smaller recall. Without it, it pays on every recall about the product. No count of the clients that drop the token exists. An owner can lower the setting.
- **A chat app may cut a long reply on its side.** This is not measured. The outcome stands first, the profiles stand last, each goal stands in a line of its own, and an owner can lower the setting. After the release, one recall is read back whole in a client without hooks, which shows what the server sends and not what a chat app keeps.
- **A weakly related product may also arrive whole.** A product that a message selects by mistake cost at most 1,200 characters and can now cost 12,000. The strongest comes first, `profile_domains_max` ends the list of selected products, and the budget ends what is served of them.
- **A caller with limited access gets fewer profiles.** Decision 7 takes the reading by meaning away from it. The products of a bound project still arrive. One that only the message names arrives when its words reach the keyword floor, which they seldom do in a memory with few profiles. A floor that follows the number of pages would repair that. It is a decision of its own, because it also moves what every other caller gets for a page without a stored meaning.
- **A third product of one message is only named.** Raising `connector_profiles_max_chars` does not change that; `profile_domains_max` does.
