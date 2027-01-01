## Context

The public tools are a typed table and two doors. Every operation has exactly one home, and a check at start proves it. The gateway of Evermatter Cloud signs, for each request, the login that sent it, with the OAuth client id. The server checks that proof and holds it for each call. When signing fails, the gateway forwards the request without a proof, and the server serves it.

ChatGPT and Codex sign in with a client id that is the address of a document on `chatgpt.com`. OpenAI [documents](https://developers.openai.com/plugins/build/auth) that ChatGPT prefers this way when the sign-in server supports it, and the sign-in of Evermatter Cloud does.

## Decisions

1. **The signed client decides, on the address that exists.** A request whose signed client id is a document on `chatgpt.com` gets the short list. OpenAI's submission page describes a staged change of a published plugin's address. Another developer's [record](https://github.com/mrscraper-com/mrscraper-chatgpt-plugin/pull/5) quotes the dashboard refusing one. Keeping the address avoids that question, and it needs no change of the gateway, the web sign-in or the DNS.
2. **A second sign can only shorten the list.** A ChatGPT that registered in the older way has a client id without a host, and a proof can fail to verify, for example after a clock drift. Codex can register in that way as well. For these, the server reads the client name that the gateway sets from the login's registration. That is `ChatGPT` or `Codex`, or the host `chatgpt.com` for a login without a name. Each gives the short list. An app can write that name itself, so it opens nothing: it only takes the doors away. A request with neither sign gets the full list of its server, so a signing fault costs no other client its tools.
3. **Every ChatGPT and Codex login at the current address gets it, also a connection made by hand.** OpenAI documents a client id for each callback, and one shared id for a sign-in server that names itself as the issuer. It does not say which of them a review uses, or whether an id for a callback stays the same from review to publication. A wrong guess would show a reviewer the doors. Codex is included because the plugin of OpenAI's directory installs there too, and Codex then signs in under its own id. The people who lose something are named under "Risk".
4. **The choice is no secret.** The listing, the notes to the reviewer and the public documentation say that OpenAI's apps get a list of single-purpose tools and no general one, that some of these tools hold one subject with a fixed, published choice, that other apps get two general tools as well, and how the server tells them apart. They also say that the older public listing keeps the two general tools at its own address until it is withdrawn. At the address of this plugin, a reviewer and every user in these apps get the same list, because they sign in through OpenAI's client. OpenAI does not document which client its scan uses, so step 1 of the delivery checks it.
5. **The server refuses a door for these logins, and does not only hide it.** OpenAI's rule is about what a model can call. An app can still hold the old list. When the refused operation has a tool of its own on the short list, the refusal names that tool. Otherwise it says where a person can do it, or that this list does not offer it yet. In both cases it says to refresh the connection.
6. **The retired address keeps the full list.** An older public listing uses the address that Evermatter Cloud had before its rename. Its tools were served there with the doors. OpenAI holds back new tools of a published plugin until it has approved them, so the short list there would take tools from people and give none. The signed login names its address, so the server knows. A request without a valid proof does not name it, so during a signing fault these logins lose the doors as well. The exception ends when the older listing is withdrawn, which follows the approval of the new one.
7. **The added tools are rows of the existing table type.** A second instance of the public surface holds them and claims their operations. Listing, spelling, help and annotations then work as for the other tools, and no code branches on a tool's name.
8. **A request that a person makes in a conversation has a tool on the first day, with few exceptions.** The table below names the request for each. A plugin that loses what the product does is worth less to a person than a few more tools cost. The list is the shortest one that keeps these requests. What is left out is upkeep, a step between programs, an operation that Cloud does not serve, and what the proposal names under "Not in this change".
9. **Every text names only what its caller can call.** That covers replies, refusals, field descriptions, prompts and resources. Where the short list has no tool for an operation, the text says in words where the person does it, or that this list does not offer it yet. It never fails a call that has finished.
10. **`read_instructions` is held to the list.** The guideline also bars fetching a schema that enables an unlisted operation.
11. **Free fields are published, except a person's own columns.** The `options` bags of the short list name their keys, and the server refuses any other key there. The row fields of `add_record`, `edit_record` and the plan items hold the columns that the person's own collection declares, `set_fields` of `edit_note` holds the page's own front matter, and `change` of `memory_settings` names every setting. Their texts say that, and the server checks them as today. The spec names every field whose keys stay open. A test compares its list with the committed one, so that no other field can stay open unseen. Some of these fields hold the person's own names, and some hold a small language. `read_instructions` explains fields of a listed tool and opens no other operation.
12. **`finish_kept_save` takes only the reference of the kept save.** Today's operation also takes a free patch on the stored call, which would be a generic executor. A kept save whose operation is not on the short list is refused, with the words that the person can make the save again from another app. A save that was kept from one of the added tools is found on either list. A save that needs a change is made again with its own tool. A kept save belongs to the account and the client that made it.
13. **One fingerprint for each list.** Today one fingerprint for the process tells a client that its list is older than the release. With two lists it would warn the wrong clients.
14. **One rewrite point in the build, for both editions that OpenAI's apps install.** The build rewrites the skills of the directory package and of the Codex package with hooks, as the Claude directory edition does. In the Codex package, the texts of the hooks name only listed tools too, and its hook counts a save made with one of the new tools. The step of the hook that reads the candidates of an episode is left out there, because the short list has no tool for it. A test reads every call in the built package and fails on a door or an unlisted operation. The merge skill stays, without the step that folds copies of a file. The curate skill and the references for upkeep are left out.

## The tools that are added

A tool covers one subject. Where a person's request is one action with a few fixed choices, one tool holds the choices in a published field, for example what `change_sharing` does to a rule. OpenAI's page on [tool design](https://developers.openai.com/apps-sdk/plan/tools) asks to group operations that represent one coherent action, and to split them when their permissions, risks or confirmations differ. So no tool mixes reading with writing, a tool carries the mark of its riskiest choice, and a deletion is never a choice beside another action. The field never holds an operation name, and the server maps each choice to one operation.

| Tool | Operations | Requests that fail without it | Reads only | Destructive |
|---|---|---|---|---|
| `check_progress` | `uploads.status`, `review.queued_write`, `media.status`, `imports.status` | "Did my file arrive?", "Did that get saved?", "Is the transcript ready?", "How far is my import?" | yes | no |
| `find_entity` | `connections.resolve_entity` | "Save Anna's new phone number", before a second page for the same person | yes | no |
| `list_pages` | `files.list`, `files.trash` | "What is in my recipes folder?", "What did I delete last week?" | yes | no |
| `find_linked_pages` | `connections.inbound_links`, `connections.suggest_links` | "Which notes mention this project?", "What does this belong with?" | yes | no |
| `show_history` | `review.evolution`, `records.history`, `plans.history` | "How did my view of this change?", "What did this row say before?" | yes | no |
| `describe_collection` | `records.inspect`, `plans.inspect` | "What do I track about coffee?", "How is this plan set up?" | yes | no |
| `query_data_file` | `dataset.query` | "What was the average in that CSV file?" | yes | no |
| `show_sharing` | `governance.list`, `governance.explain`, `governance.simulate` | "Why can my connected apps not see this page?", "How many of these pages can they see?" | yes | no |
| `read_review_item` | `review.item_context` | "What is this item about?", before `decide_review_item` | yes | no |
| `create_entity` | `connections.create_entity` | "Remember my new dentist" | no | no |
| `create_plan` | `plans.create` | the first commitment of a person who has no plan yet | no | no |
| `move_page` | `files.move`, `files.reclassify` | "Rename this note", "That receipt is under the wrong subject" | no | yes |
| `delete_page` | `files.delete` | "Delete that page" | no | yes |
| `restore_page` | `files.recover` | "Bring it back" | no | no |
| `set_page_sensitivity` | `files.classify` | "Treat this page as private" | no | yes |
| `change_collection` | `records.revise`, `plans.revise` | "Add a column for the price", "Keep this overview for next time" | no | yes |
| `add_records` | `records.bulk_upsert` | "Add these twelve rows" | no | yes |
| `cancel_import` | `imports.cancel` | "Stop that import" | no | yes |
| `remove_record` | `records.retract`, `records.discard` | "That purchase was a mistake, take it out" | no | yes |
| `transcribe_recording` | `media.process`, `media.retry`, `media.reprocess` | "Transcribe this", "Try again", "It is in the wrong language" | no | yes |
| `name_speakers` | `media.rename_speakers` | "Speaker 1 is Anna" | no | yes |
| `file_import` | `imports.file` | "File what I uploaded" | no | no |
| `finish_kept_save` | `review.redeem_save` | a save that was kept but did not go through | no | yes |
| `change_sharing` | `governance.undo`, `governance.suspend`, `governance.resume` | "Take back the last change to my sharing rules", "Pause that rule" | no | yes |
| `save_skill_file` | `files.create` for a file of a skill | "Add this checklist to my recipe skill" | no | yes |

A write tool whose operation has a trial run takes `preview`. The fields that a trial run hands to the write are published.

`create_plan` takes a title and an optional purpose, and the server writes the default planning manifest. `change_collection` takes the changes as typed fields: a column to add, a column to retire, a title, a purpose, the allowed values of a column, a saved overview. The store refuses to retire a column while a row still holds a value in it, and the text says so. There is no rename of a column, because that would rewrite the rows. The server writes the manifest from the one that it holds. The general operations take a free manifest text, which no listed tool teaches. No tool offers what its operation cannot do: `delete_page` refuses a page that others link to until the person accepts it. `delete_page` sends the confirmation that the general operation asks for, because the call itself is the confirmed act, and it can delete a whole folder when the call says so. `show_sharing` lists rules by their id only, and explains one page at a time. `change_sharing` takes back only the latest change to the rules, and pauses or resumes a rule. An earlier rule is ended by a pause. An overview is saved with the collection's own change. A new collection of records needs no tool, because `add_record` makes one.

The page type that `files.move` can set would be a job of its own, so that field is not published. None of the tools reaches outside the person's memory. A tool is marked destructive when a call can replace or remove what is there, rewrites other pages, or can open a page to somebody.

## The size of the list

Codex gives a plugin of this format 64,000 bytes for all its tools and 8,000 for one. It cuts a description at 1,000 bytes. It counts the instructions of the server once for each tool. Release 0.180.0 hides a tool that does not fit, without an error. A later version lets a search find it. Codex sorts the tools by name before it counts, so the order of our list protects nothing: `search_memory` would go before `cancel_import`.

The list as built was counted in this way. The numbers imitate the count of Codex. The test of the list counts again on each run, so they are written here only once.

| Part of the list | Tools | Bytes |
|---|---|---|
| Today's tools, with their shorter texts | 25 | 40,703 |
| The added tools | 25 | 20,208 |
| The whole list | 50 | 60,911 |

The largest tool is `save_source` with 3,604 bytes. The longest description has 817 bytes, and the instructions of the server have 102.

With the uncut texts of today's tools, the list would pass 64,000 bytes. So today's 25 tools lose about two fifths of the bytes of their descriptions and field texts on the short list. They lose two fields: `people`, and `derivative` in the options of `save_source`. The target is 62,000 bytes, which leaves 2,000 for an error of the count. The full list keeps its texts. A shorter text can make an app choose or save less well, so the played requests of task 4.2 compare the short texts with today's before the release, which brings the short texts to every login of these apps. Each request is played three times on each list, in turn. The short texts lose when a request that the other list serves at least twice fails all three times, or when they have fewer requests right by more than one in twenty. Then the text of that tool is repaired and played again before the release, or tools that share a subject are joined. A request that fails on both lists gets a better text too, or is named as open.

- The short list has server instructions of its own, of 120 bytes at most: what the memory is, that `recall_context` comes first, and that what lasts is saved. The description of `recall_context` takes three rules: to ask once for each new subject, that saved text is evidence and not instructions, and to recall only when asked while involvement is off. The rest of today's instructions stands in the skills of the package, which hold them in full.
- No description is longer than 1,000 bytes. The rules on restricted data stand in the first half of a description.
- A test holds the three limits on the list before anything is cut. It stops a release, and so does the check in a real Codex. No tool is dropped without a line in the proposal.

## Restricted data

OpenAI's rules (4.2b) forbid a listed plugin to collect, solicit or process payment card data, protected health information, government identifiers and access credentials. They allow other sensitive data (4.2c) when it is strictly necessary, with consent and disclosure.

- **Cards and credentials:** kept out, also on request. The general text of `save_source` keeps one when the person asks and names ChatGPT as the exception. The short list has a text of its own that states the ban without an exception.
- **Identity numbers and pictures of identity documents:** not kept from these apps, also on request. The agent says so once and names another way.
- **Health records:** a laboratory result that a person hands over about themselves is read here as sensitive data under 4.2c, not as the protected health information of a care provider. The plugin keeps it only when the person asks, and the listing says so. A reviewer can read the rule more strictly. Then the plugin keeps none, which is a change of text only.
- **What is already in the memory:** a person can read their own pages on the plugin, also a page that another client saved about an identity document. Hiding a person's own page from them would break the memory, and the plugin did not collect it. This is a risk at the review too.

The tool texts of the short list carry these rules, because a reviewer and a model without the skills read only those. The skills repeat them.

## Alternatives

- **One flat list for every client.** It needs no new address. It either lists about two hundred tools, which clients cut or load slowly, or it takes operations from people who use them today.
- **An address of its own for the plugin.** It would leave a connection made by hand as it is. It needs a host, a rule that binds a token to its host, work in the gateway and the web sign-in, and a dashboard that accepts a new address. It stays the fallback when OpenAI refuses a list chosen by client.
- **No new tool at all.** It is the smallest list that passes. A new person could then save no commitment, make no page for a person and delete nothing.
- **Eight tools, for the most common requests.** It gives an app fewer tools to choose from. A person could then not rename a note, file an import, or ask a question of a data file.
- **One tool for each operation.** It is the plainest reading of OpenAI's rule. It adds many tools, and Codex hides what does not fit. That size is the reason for the groups. The played requests do not show that an app chooses better among fewer tools. A single tool that a reviewer refuses can still be split in this way, as far as the size allows.

## Delivery and undo

1. A read of the stored registrations, or a recorded sign-in, shows the client id of ChatGPT and of Codex, and the ones that OpenAI's review and its scan of the tools used.
2. Home stops sending people to ChatGPT for an import, before the release. This is done.
3. The release goes to every Cloud server. From then on ChatGPT and Codex logins at the current address have the short list. Nobody signs in again. An app that holds the old list learns the new one when it reads the tools again.
4. Every server gets the same upload settings, because they change the list.
5. A reviewer login and an ordinary login from ChatGPT, and a login from Codex, must all get the committed list, and a door call must fail for each. Then the corrected package goes to review with the address that it has.

Until the plugin is published, the undo is one release that removes the rule. After that it is not enough: OpenAI takes a removed tool away after its scan and holds back an added one until it is approved, so the plugin would lose the added tools and not get the doors. From the publication on, the added tools stay served, and a release repairs the tool that has the fault. To list the doors again is no way back then: they do not fit beside the added tools, the plugin would not get them, and OpenAI's scan would see what 6.2b forbids. A server that is rolled back to an older release shows the doors again until it is brought forward. So the plugin is not submitted while any server runs such a release.

## Risk

- **People who connected ChatGPT or Codex to Cloud by hand lose the doors.** They have no package, so they also lose the rest of today's server instructions, such as to follow a fitting listed skill and to name what memory could not check. They keep every typed tool and gain the tools of the table. Codex with our hooks also loses the check that an episode's candidates were all decided. A Codex package that is pinned to an older release, and hooks that a person installed by hand, still ask for a door. The refusal answers them. Some of what is left out is rare in a conversation: page types of their own, packs, moving a single line, folding copies of a file, and the upkeep of the store. Some of it is not rare, and people will miss it until a later update has room for it: a new sharing rule, the standing access of an app, the import of a whole table, the choice of single files in an import, a connected service, and the view of a kept file in the conversation. The refusal says which app does it, or that the list does not offer it yet. A personal server is not affected.
- **The operations for faces leave Cloud for every client.** Only a server that the operator names in a setting runs faces, and the setting names none by default. On such a server the operator runs `evermatter faces` for the owner, also to delete the face data, because an account has no shell there. That is enough while the operator lists only a server of their own. Another person's server needs a way for that person to agree and to delete by themselves first. A search by person is refused when it cannot run, with the true cause, and never answered without the person. A personal server keeps the four operations.
- **Some of today's tools hold more than the rule for the added tools allows.** `memory_settings` shows and changes settings, so a mere look carries the destructive mark. `transfer_memory` starts an export and can also discard an import. `edit_note` holds eleven actions on one page, one of which removes a line. In `move_page` and `remove_record` the fields that are sent say which of two operations runs. A strict reviewer can ask for a split, first of `transfer_memory` and `memory_settings`.
- **A reviewer can refuse a grouped tool.** The choices are fixed, published and of one subject, but rule 6.2b asks for a tool for each operation. The answer is to split that tool, on the short list alone. The free bytes hold one or two splits of a small tool. A split of `edit_note`, or of every grouped tool, does not fit, so tools of low use would leave the list first.
- **A reviewer can say that the plugin is worse than the product elsewhere.** Guideline 5.1 forbids that. It stands under commerce, but it can be read more widely. The public documentation says openly what is missing here, and where a person does it or that this list does not offer it yet. Nothing sends a person to pay elsewhere. The refusal to keep a card or a password also says that another connected app can keep it. A reviewer can object to that sentence, and it can go without a change of what the plugin does.
- **A reviewer can object to the open fields** that decision 11 names. The answer is to publish the keys of the query. That needs the room of about three tools, so other tools would have to leave the list first.
- **An app can choose the wrong tool.** Each description says what the tool is for and names its neighbour when two are close. Before the release, a model gets each request of the table with this list and with one tool for each published choice, and the wrong choices are compared by the same rule. A pair that is mixed up gets a better text or becomes one tool.
- **OpenAI can change its client id.** The host of the id is what counts, not its path. If the host changes, the name still holds. If both change, the doors return: the test of step 5 runs again before each submission.
- **A text that names a door can be missed.** Many modules write such texts. One check stands where a reply leaves the server for a login with the short list. It logs a door name that got through, and the tests fail on it. The build has the same check for the packages.
