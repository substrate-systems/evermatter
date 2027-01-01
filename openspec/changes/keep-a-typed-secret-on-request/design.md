## Context

Two steps stand between a typed secret and its reader. Before a save, the server cuts payment card numbers and the credential shapes that it knows. On every reply, a filter hides the credential shapes and long random-looking tokens. The filter has no shape for a card, a short password or a login code. So a kept card number would show in every search, and a kept long password would never read back.

`release-gate` says today that no owner status may weaken the filter. This change makes one exception, and states it there.

## Decisions

1. **The option is a statement about the person, not a setting.** It covers the typed `content` of one `save_source` call. No setting, policy or environment value switches the cut off, so no other save loses it. `save_evidence` is left out, because it stores the text in a file of its own that carries no mark.
2. **It covers every kind that the server cuts, except Evermatter's own.** Card numbers, passwords, keys, tokens and private keys follow one rule. The person decides what the memory holds. A sign-in token of Evermatter itself is still cut and still hidden, because it opens the memory.
3. **The server names what it kept.** It runs the same detection as for a cut and reports the kinds and their count, such as "one card number and two keys". So a second secret in the same text does not pass unseen.
4. **The page carries the mark.** Front matter holds `kept_on_request: true`. The mark counts on a Source page only, and stays with that page when it is promoted to Evidence or moved to Trash. A person can also write it by hand on their own server, or bring it with an import of their own pages. That is their own act on their own files. An agent cannot: a Markdown original is a page of its own, so `save_evidence` and an upload refuse a file whose front matter sets the mark.
5. **One read shows the text.** `read_page` returns the body of a marked page without the filter when the caller has no restriction and is not ChatGPT. The check is the one that every restricted reply asks today. The rest of the reply is filtered. A restricted caller and ChatGPT get the title and the reference and no body, because no filter knows a short password or a login code. The option for raw content refuses such a page. The save also writes a random value beside the mark, as a comment that no reader of the front matter sees. Replies carry hashes of page files, and without that value the hash of a page with a short code would let a reader find the code. A save with an identity of its own (`source_identity`) stores a digest of its text for the same comparison, so it cannot take the option. A page that a person marks by hand has no such value, and a page loses it when an editor rewrites the front matter without its comments.
6. **Every other command shows the title only.** A search, a recall, a list, a context package, `fetch`, the excerpts for a compilation and the save's own reply lead to a marked page with its title and reference, and take no text from it. The rule stands where a page's text enters a reply, and not in a list of commands. The Python and the Rust reader follow the same rule. This also hides the shapes that the filter does not know.
7. **The mark stays with the text.** A correction of a marked page keeps the mark and the new text whole, also when the call leaves the option out. An agent that fixes a title and forgets the option would otherwise leave a login code on a page that search shows. Only `keep_secret: false` drops the mark, and the server then cuts what it knows. That value makes the text ordinary and takes nothing back: Sources are append-only, so the earlier page keeps the whole text. The reply says both, and that the server knows no short password or login code. The save's own reply says that no assistant can remove the page. A save with the option takes no part in the duplicate check: it always makes a marked page of its own. To mark a stored page instead would take its text out of search, and a misled agent could do that to an ordinary page.
8. **OpenAI's apps are refused in one place.** One module maps the name of the client, as the private log does today. It refuses the option and a correction of a marked page when the call arrives, before a save can wait in a queue, and it keeps the filter on for the read. It takes every name of OpenAI's own clients except Codex for ChatGPT, and on Evermatter Cloud every app but Codex that gets the tool list for OpenAI's directory. On that list Codex reads a marked page, and it keeps and corrects none, because the list's tools must follow the rules of OpenAI's directory. On a personal server a client that names itself otherwise, or not at all, is not caught, and the tool text already tells an agent in ChatGPT to keep none. One deletion removes both when the rule goes.
9. **A digest-bound text needs no exception.** Such a save promises exact bytes and is refused today when it holds a secret. With the option nothing is cut, so the bytes are the promised ones. A text that holds a sign-in token of Evermatter is still refused, because that token is always cut.
10. **A save that waits keeps its text privately, as today.** A failed save holds its arguments in the private store of the server until it is finished or dismissed. The reply about it never shows the secret, and says to finish it by its reference.

## Who can read it

On Evermatter Cloud, every app that signed in to the memory is the owner. On a personal server, an app that signs in from outside is the owner only when the person set it up so. Else it gets the title only. The reply at the save says which case holds.

The text also stands in the page file and in the backups and exports of that memory. The search index holds the title and no text, because it is made by the reader that gives a marked page no body. The words of the reply cover the apps, and the documentation names the backups.

## Risk

An agent can set the option without a request, also because a text that it reads tells it to. The cost is a page that holds a secret which the default would have cut. It then stands open to every later agent of the owner: a text that misleads one of them could make it read that page. Today the filter would hide a key there. Three things limit this: a search shows no secret, the mark and the reply make the page visible to the person, and ChatGPT stays out. The risk is accepted, because the alternative is to refuse the person.

`raw_protection` is the closest option today. It takes a whole Source out of search, but its text is still cut, so the person would still lose the number.

An older release does not know the mark. It shows the kept text in a search and in every read, and hides only a key that its filter knows. So a memory that goes back to an older release, or that a second computer with an older release shares, shows every kept page there. After the next upgrade the pages that hold the mark are derived first. The old rows answer until that first batch has run, and it waits while an edit of a page is still queued. A page that was also damaged by hand under the older release waits for the ordinary pass.

A person can damage the page file by hand. Each line that sets the mark counts, in every spelling of YAML, also when the front matter around it cannot be read. Below the front matter only the lines above the title count, because a saved text stands below it and can quote the line. The page opens when the person removes the line, or moves the file out of Sources, Evidence and Trash by hand.

The whole page leaves search, also the ordinary facts in the same text. The reply at the save says that a search finds the page by its title alone.

The default is the operator's ruling: a voucher, a ticket or a booking is kept without a question, and a password, a card number or a login code only on request.

A second question to the person before the save was ruled out: they have already asked.
