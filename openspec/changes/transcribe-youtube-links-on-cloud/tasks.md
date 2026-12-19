# Tasks

## 1. Broker and configuration

- [ ] 1.1 Resolve the billing account from the existing trusted admission path. Prove a wrong mapping cannot select another allowance.
- [ ] 1.2 Add the cell list and fixed supplier endpoint. Prove an empty list yields a citation and zero supplier calls.
- [ ] 1.3 Reuse the supplier adapter shape and bound every response. Check missing captions, unknown availability and partial discussions with loopback responses.

## 2. Durable state

- [ ] 2.1 Reserve the account and fleet allowance in one transaction. Prove two concurrent calls cannot spend the same credit.
- [ ] 2.2 Record charge receipts conservatively. Prove restart, lost responses and reordered balances cannot release an unconfirmed charge.
- [ ] 2.3 Persist the public parts and their cursors. Prove reuse across two test cells, expiry, continuation and no shared entry for non-public results.
- [ ] 2.4 Verify that the notice path removes a shared part without looking up who requested it. Check the documented disable and recovery steps in a test deployment.

## 3. Source and acceptance

- [ ] 3.1 File Cloud parts through the existing media-link writer after `ingest-media-links` lands. Verify provenance and account isolation.
- [ ] 3.2 Use the requested-parts contract for optional comments and replies. Verify a plain save makes no discussion call.
- [ ] 3.3 Exercise the account cap and fleet stop at the MCP boundary. Verify link-only fallback, part states, reset date and one fleet alert.
- [ ] 3.4 Update the shipped reference and generate the connector files. Verify a disabled cell still saves a citation.
- [ ] 3.5 Review the exact release patch with two independent passes for credentials and spend.

## Workflow follow-up

- Reconcile the Cloud delta against the canonical link-acquisition spec before archive. Preserve the origin-fetch rules and scope the retained-copy exception to the confirmed public supplier cache.
- Ship the disabled route through the ordinary release. Verify the installed disabled route makes zero supplier calls.
- Keep supplier selection, purchase and cell activation as operator decisions. Before activation, verify the supplier charge and public-availability contracts and the Cloud retention policy.
