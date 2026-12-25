# Design

## D1. The label declares its own field

The `sensitivity` list is the only list that a row carries by contract, so its type is known without a guess. Every other list still needs a confirmed create. A class written as one string means the same as a list of one, so it declares the same field; read as text, the class would be lost without a word. The field is left out of the automatic field bound, because a bound on content must not cost a row its label.

The cost is a wrong refusal: a column named `sensitivity` that is no privacy label, such as a severity of `high`, is refused because the registry holds no such class. The assistant pays one more call. The person pays more if the assistant leaves the value out, because what they said is then lost. So the refusal of the call that declares the field also says to give the column another name when the value is no privacy label. No refusal of a class advises a save without it or with a class that does not fit.

A collection that an earlier release started with one string as `sensitivity` holds a text column of that name. It stays a text column, and its values are no classes, because the column can also hold something else, such as a camera's `ISO 400`. The owner's way out is a new collection, or a column of another name for the text; this change converts nothing.

## D2. Completion needs no plan

The earlier rule asked for a commitment and a horizon outside the inbox when an item was completed. Both describe intent before the work. The specification already exempts cancelled items for that reason, and a finished item has the same standing. An active or blocked item keeps the rule. An existing plan whose own inbox view filters by horizon alone goes on listing finished items; only the view of a new plan leaves them out.

An older release refuses such a row when it reads it, and then every query of that plan fails there, with every write of a plan kept as files. So the release that holds this change is the lowest one that a rollback may go to once a plan holds such a row. `docs/release.md` says so and names the remedy, which is to upgrade again; no stored row is rewritten.

## D3. An effective date is accepted only where nothing is lost

A file collection keeps no past values. It accepts `effective_at` only when the row itself holds that value, so the date stays readable. An edit is refused as before, because the time of a change is not a value of the row.

## D4. A currency per quantity

Units convert only within one quantity. With one quantity for each currency, the existing rule refuses a mixed write and no exchange rate can enter. Signs such as `$` are left out, since several currencies share them; `€` is the sign of one currency.

This has two costs. The first price fixes the currency of its field, because a field never changes its unit once a row holds a value. A hotel in dollars beside a taxi in euros is refused, and the refusal says to write it to a field of its own through `new_fields`. A sign such as `$` costs one more call, and its refusal asks for the three-letter code.

A field in a currency still reads in an older release, which takes bare numbers there and refuses a value with the unit.

## D5. The vault's meaning of a text outlasts the pack

The pack gains units over time, so a saved overlay can come to overlap it without an edit. The relation registry already answers this: both entries stay, and the vault's keeps the shared text. Units follow it, with the same finding code. The vault wins because its rows and its writers already use the text that way. A new overlap is still refused at a save, where the author can pick another name.

A vault row whose key the pack now ships, such as a `week` of 40 working hours, stays in force too. The stored numbers were written with it, so the shipped unit in its place would reread them. The shipped unit of that key is then out of reach in this vault, also when the row is deprecated, and the registry warns of it in both cases. The owner can take the row out with `remove`. The shipped unit then applies, also to what is stored under the key, and the reply says so.

A row that breaks another rule of the registry is an error finding, and only that row is out of force.

## D6. A symbol that reads as a name is refused

`KGS` is the code of the som and a common way to write kilograms, and `CUP` is the code of the Cuban peso. No order of matching is right for both readers, and a wrong guess stores a wrong value without a word. The refusal names both keys. A field that already declares one of the two units settles the meaning, so the symbol is taken as that unit there. A suggestion of a unit whose symbol is ambiguous gives its name alone. The rule compares shipped units only, so a long label of a vault unit makes no shipped symbol ambiguous.

Folding drops signs, so a rate such as `€/month` would leave the word `month` and store a price as a number of months. A text is therefore folded only when nothing but case, spaces and the marks of a name is lost, so `metres²` is no length either. A name with another mark still matches as it is written.

An amount of money is one number whatever it pays for, so its refusal names the currency and says to put the rest into the field's name. Any other rate, such as `km/h`, is a quantity of its own. Its refusal keeps the general advice: the number alone in a field whose name says what it counts, or a unit in the vault. The code knows money by its shape: no other unit has its quantity.

`pounds` stays a mass, as in earlier releases. A price in `pounds` is stored in `lb`, and a read shows that unit. The refusal of the word would cost every body weight a second call. The currency is named by its code or its full name, and the refusal of `£` asks for the code.

Shipping without `KGS` and `CUP` was rejected: a price in either currency would then be the only one without a unit.

## D7. The proof on a real model

One blind run in sandboxed Claude Code sessions, before the release, each chat a first save on an empty store: a price with `€`, a price with `$`, a subscription for each month, a trip in two currencies, a health log and a finished to-do. The run passes when every amount, currency, label and state is stored as the person said it, and no chat meets more than one refused save. A value that is stored wrong or lost blocks the release.
