## Context

The public tools are a typed table and two doors. Every operation has exactly one home, and a check at start proves it. The gateway of Evermatter Cloud signs, for each request, the address that the login was made for, and the server already holds it for each call. When signing fails, the gateway forwards the request without a proof, and the server serves it.

## Decisions

1. **The address decides, not the client.** A client writes its own name, and a call without a session can leave it out. An OAuth client id does not separate the plugin from a connection that a person makes by hand. The address is chosen once, at the sign-in, and the gateway signs it. The reviewer and every user of the plugin therefore see the same list.
2. **The plugin's address gets the short list in two ways.** A valid proof of that address does it. So does a plain marker that the gateway sets on every request of the new host, and removes from every other request. The marker can only shorten the list, so it needs no proof. It covers a request that was signed and that the server could not verify, for example after a clock drift. A request with neither gets today's list, so a signing fault costs no other client its tools. On the new host the gateway also refuses a request that it cannot sign.
3. **The gateway guards the new host as well.** It refuses a call to a door there, and it forwards only to a server that reports the short list in its identity answer. A server that was rolled back to an older release would otherwise show the doors.
4. **A token opens the host that it was made for, and no other.** Today the gateway takes a token for any accepted address on any host. The new host takes only its own tokens, and a token of the new host opens no general address. Without the second half, the short list would only be a matter of which host a caller types.
5. **The new address stands last in the list of accepted addresses.** The first entry is the default for a login that names no address, and for Home. OpenAI documents that ChatGPT names the address in both sign-in requests. A recorded sign-in on a test host must show it before the design relies on it.
6. **The eight tools are rows of the existing table type.** A second instance of the public surface holds them and claims their operations. Listing, spelling, help and annotations then work as for the other tools, and no code branches on a tool's name.
7. **A tool is on the list because an everyday request fails without it.** The table below names the request. The rest waits for a person who misses it.
8. **Every text names only what its caller can call.** That covers replies, refusals, field descriptions, prompts, resources and the replies of the gateway. Where the short list has no tool for an operation, the text says in words where the person does it. It never fails a call that has finished.
9. **`read_instructions` is held to the list.** The guideline also bars fetching a schema that enables an unlisted operation.
10. **Free fields are published, except a person's own columns.** The `options` bags of the short list name their keys, and the server refuses any other key there. The row fields of `add_record`, `edit_record` and the plan items hold the columns that the person's own collection declares, and `set_fields` of `edit_note` holds the page's own front matter. Their texts say that, and the server checks them as today.
11. **`finish_kept_save` takes only the reference of the kept save.** Today's operation also takes a free patch on the stored call, which would be a generic executor. A save that needs a change is made again with its own tool.
12. **One fingerprint for each list.** Today one fingerprint for the process tells a client that its list is older than the release. With two lists it would warn the wrong clients.
13. **One rewrite point in the build.** The OpenAI branch of the package build rewrites the skills, as the Claude directory edition does. A test reads every call in the built package and fails on a door or an unlisted operation. The curate and merge skills and the references for administration are left out.

## The eight tools

| Tool | Operation | Request that fails without it | Reads only | Destructive |
|---|---|---|---|---|
| `check_upload` | `uploads.status` | "Did my file arrive?" | yes | no |
| `find_entity` | `connections.resolve_entity` | "Save Anna's new phone number", before a second page for the same person | yes | no |
| `list_deleted_pages` | `files.trash` | "Bring back the note I deleted last week" | yes | no |
| `create_entity` | `connections.create_entity` | "Remember my new dentist" | no | no |
| `create_plan` | `plans.create` | the first commitment of a person who has no plan yet | no | no |
| `delete_page` | `files.delete` | "Delete that page" | no | yes |
| `restore_page` | `files.recover` | "Bring it back" | no | no |
| `finish_kept_save` | `review.redeem_save` | a save that was kept while the store was busy | no | yes |

`create_plan` takes a title and an optional purpose, and the server writes the default planning manifest. The general operation takes a free manifest text, which no listed tool teaches. A new collection of records needs no tool, because `add_record` makes one.

None of them reaches outside the person's memory. `finish_kept_save` can send an edit again, so it is marked destructive.

## Restricted data

OpenAI's rules (4.2b) forbid a listed plugin to collect, solicit or process payment card data, protected health information, government identifiers and access credentials. They allow other sensitive data (4.2c) when it is strictly necessary, with consent and disclosure.

- **Cards and credentials:** kept out, also on request. The general text of `save_source` keeps one when the person asks and names ChatGPT as the exception. The short list has a text of its own that states the ban without an exception.
- **Identity numbers and pictures of identity documents:** not kept from the listed plugin, also on request. The agent says so once and names another way.
- **Health records:** a laboratory result that a person hands over about themselves is read here as sensitive data under 4.2c, not as the protected health information of a care provider. The plugin keeps it only when the person asks, and the listing says so. A reviewer can read the rule more strictly. Then the plugin keeps none, which is a change of text only.
- **What is already in the memory:** a person can read their own pages on the plugin, also a page that another client saved about an identity document. Hiding a person's own page from them would break the memory, and the plugin did not collect it. This is a risk at the review too.

The tool texts of the short list carry these rules, because a reviewer and a model without the skills read only those. The skills repeat them.

## Alternatives

- **One flat list for every client.** It needs no new address. It either lists about two hundred tools, which clients cut or load slowly, or it takes operations from people who use them today.
- **The same address, chosen by OAuth client.** It needs no gateway work. It also shortens the list of a connection made by hand, and a new client id at OpenAI would bring the doors back.
- **No new tool at all.** It is the smallest list that passes. A new person could then save no commitment, make no page for a person and delete nothing.

## Delivery and undo

1. A recorded sign-in from ChatGPT shows which address it names.
2. The release goes to every Cloud server. No list changes yet, because no request proves the new address.
3. Every server gets the same upload settings, because they change the list.
4. DNS resolves before the host name goes into the gateway's values, because one name that fails stops the renewal of the shared certificate. The web sign-in accepts the new address first, then the gateway, with the host rule. A change of the general sign-in gets two blind reviews. The challenge value for OpenAI becomes one for each host, because OpenAI says that a second plugin must not replace the token of the first.
5. A reviewer login and an ordinary login must both get the committed list, and a door call must fail for both. Then the corrected package goes to review with the new address.

The rejected plugin was never published, so nobody moves. After it is public, OpenAI lets a later update change the address of the same plugin; people then sign in again but do not install again. The undo before publication is to remove the host name. After it, a fault is fixed forward or the plugin is unpublished.

## Risk

A text that names a door can be missed. It then sends a person of the listed plugin to a tool that they do not have. A test reads the listing, the prompts, the resources, the help, each tool's reply and each refusal path for door names, and the gateway's replies have the same test on their side.
