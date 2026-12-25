# Design

## D1. The label declares its own field

The `sensitivity` list is the only list that a row carries by contract, so its type is known without a guess. Every other list still needs a confirmed create. A class written as one string means the same as a list of one, so it declares the same field; read as text, the class would be lost without a word. The field is left out of the automatic field bound, because a bound on content must not cost a row its label.

The cost is a wrong refusal: a column named `sensitivity` that is no privacy label, such as a severity of `high`, is refused because the registry holds no such class. The assistant pays one more call. The person pays more if the assistant leaves the value out, because what they said is then lost. So the refusal of the call that declares the field also says to give the column another name when the value is no privacy label.

## D2. Completion needs no plan

The earlier rule asked for a commitment and a horizon outside the inbox when an item was completed. Both describe intent before the work. The specification already exempts cancelled items for that reason, and a finished item has the same standing. An active or blocked item keeps the rule.

An older release refuses such a row when it reads it, and then every query of that plan fails there, with every write of a plan kept as files. So the release that holds this change is the lowest one that a rollback may go to once a plan holds such a row. `docs/release.md` says so and names the remedy, which is to upgrade again; no stored row is rewritten.

## D3. An effective date is accepted only where nothing is lost

A file collection keeps no past values. It accepts `effective_at` only when the row itself holds that value, so the date stays readable. An edit is refused as before, because the time of a change is not a value of the row.

## D4. A currency per quantity

Units convert only within one quantity. With one quantity for each currency, the existing rule refuses a mixed write and no exchange rate can enter. Signs such as `$` are left out, since several currencies share them; `€` is the sign of one currency.

## D5. The vault's meaning of a text outlasts the pack

The pack gains units over time, so a saved overlay can come to overlap it without an edit. The relation registry already answers this: both entries stay, and the vault's keeps the shared text. Units follow it, with the same finding code. The vault wins because its rows and its writers already use the text that way. A new overlap is still refused at a save, where the author can pick another name.

A row under a shipped key cannot stand beside the shipped unit, so it is left out. Its removal goes through the registry's own `remove`, because the owner has no other route to it. The owner of such a row, for example `year`, `month`, `week` or the key of a currency, pays for this: the shipped unit applies to the fields that declare the key, so the row's own symbol and conversions are gone. A write in the old symbol is refused, unless the shipped unit answers to it too, and the refusal names the shipped symbol. The row stays in the file as an error finding until it is removed.

## D6. A symbol that reads as a name is refused

`KGS` is the code of the som and a common way to write kilograms, and `CUP` is the code of the Cuban peso. No order of matching is right for both readers, and a wrong guess stores a wrong value without a word. The refusal names both keys. A field that already declares one of the two units settles the meaning, so the symbol is taken as that unit there. A suggestion of a unit whose symbol is ambiguous gives its name alone. The rule compares shipped units only, so a long label of a vault unit makes no shipped symbol ambiguous.
