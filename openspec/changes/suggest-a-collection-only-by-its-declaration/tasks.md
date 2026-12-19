## 1. The rule

- [ ] 1.1 Split `route` into `route_page` (a whole declaration, or a part with silence about the rest) and `route_turn` (words, as today). Move each caller to the one that fits. Proof: the scenario table of the specification, and recall's routing tests unchanged.
- [ ] 1.2 Remove the failure-shaped gate and the backfill's word pre-filter. Proof: a moderate route carries no action, and only whole declarations join the grouped entry.

## 2. Old entries and coverage

- [ ] 2.1 Restart the backfill scan once for the new rule, with `signal_version` unchanged. Proof: a projection written by the old rule loses its word entries, and a dismissed group stays dismissed.
- [ ] 2.2 Report `unknown` with null counts for a collection without `claims.match`, in inspection and inventory. Proof: such a collection never reads as complete.

## 3. Proof and delivery

- [ ] 3.1 Prove that a save, the audit and the served list agree on one table of invented pages.
- [ ] 3.2 Update the Records guidance, add the user note and rebuild the generated copies.
- [ ] 3.3 After the release, check the installed service with invented pages in a separate vault, then archive this change.
