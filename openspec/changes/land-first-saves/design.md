# Design

## D1. The label declares its own field

The `sensitivity` list is the only list that a row carries by contract, so its type is known without a guess. Every other list still needs a confirmed create. The field is left out of the automatic field bound, because a bound on content must not cost a row its label.

## D2. Completion needs no plan

The earlier rule asked for a commitment and a horizon outside the inbox when an item was completed. Both describe intent before the work. The specification already exempts cancelled items for that reason, and a finished item has the same standing. An active or blocked item keeps the rule.

## D3. An effective date is accepted only where nothing is lost

A file collection keeps no past values. It accepts `effective_at` only when the row itself holds that value, so the date stays readable. An edit is refused as before, because the time of a change is not a value of the row.

## D4. A currency per quantity

Units convert only within one quantity. With one quantity for each currency, the existing rule refuses a mixed write and no exchange rate can enter. Signs such as `$` are left out, since several currencies share them.
