# Warn before things end

## Why

People hold things that end on a day: gift vouchers, tickets, subscriptions, warranties. When such a day passes without a word, the thing is lost. Three causes stand in the shipped product.

- **Nothing was saved.** The texts told an agent to leave out a file that shows a code, and did not say to save the rest. The change `let-the-person-decide-on-codes` repairs this cause and lands first.
- **The saved day is the wrong one.** The agenda shows a plan item from seven days before its date. A voucher that needs a booking two weeks ahead is lost when that week begins. No text tells an agent to date the item on the day to act by. When a seller extends a voucher, the agent changes the last day in the title and leaves the item's date.
- **Nothing tells the agent to speak.** The agenda carries overdue and coming items, but its rule on when to raise something covers only agreed items with no date. In a conversation about something else, the agent reads the item and says nothing.

No test played the whole life of such a thing, so none of the three was seen.

## What Changes

- An agent dates the item on **the day to act by**: the last day, or earlier when something has to be booked or asked first. The title names the thing and its true last day. When the agent chose the earlier day itself, the answer and the item say so.
- Recall **marks up to three dated plan items** that are past, due today or due in the next seven days: the two nearest, and one drawn each day from the others. It gives one rule: name them once in a conversation, also when the person asks about something else. A deferral holds a mark back, so "ask me again on Friday" is quiet until Friday.
- A plan write that puts an item off **adds the field for it** to a plan that names none, and the shipped example of a plan names it. Before, a put-off moved the item's date, and the agenda raised the item again in the same week.
- The shipped texts say what each answer of the person changes: used, not wanted, extension asked, extended, put off.
- A save that fails on the way is told and sent again in the same conversation.
- Journeys play the life of a voucher: near its end, far from its end, extended, put off, and in an app with the connector alone.

## Not in this change

- **No new kind, status or table, and no new kind of date.** Planning already holds every state, as the design shows. The deferral that a plan may gain is the one that `follow_up` already defines.
- **No push.** Evermatter speaks in the apps that the person opens, and only in a conversation in which the app asks it. An app that answers a general question without a recall gives no warning.
- **No repair of a failed save in a later conversation.** A failed save is named for a short time only. After that a reply holds a count.
- **No calendar.** Planning is the one source of the day. Where a calendar is connected, the agent also makes an entry there. No warning depends on it.
- **No first plan.** A person who has no plan list gets one as today. The texts that disagree on who starts it are a change of their own.
- **How search ranks results.**

## Impact

- The plan tools' texts, `save_source`, the Planning reference, the engagement reference, the capture workflow and the planning cue that chat apps read (`_PLANNING_CAPTURE` in `src/evermatter/prominence.py`).
- The agenda in Python and in the Rust engine, and the prompt hook that shows it.
- Planning writes, on a plan that names no field for a put-off, and the shipped example of a plan.
- The journey runner counts days from the day of the run.

## Order

`surface-agreed-follow-ups-in-recall` holds the current text of three requirements that this change modifies, and is archived first: "The agenda takes reserved, bounded room", "A dated later is written as a deferral, else as a start date" and "Hook sessions carry the agenda".
