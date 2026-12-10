## 1. Apply receipt authority

- [x] 1.1 Match exact lookup and matching retries to the originating login. Exercise another client, another login, access-token refresh, a legacy access identifier, revoked login during issuer outage, and an unreadable known receipt.
- [x] 1.2 Apply the same scope before computing lists, counts, queue positions, and notices. Verify no other login consumes a notice and check a large failure history for one login and several logins.
- [x] 1.3 Preserve local administrative recovery and the original owner ingress for legacy receipts. Verify a new connector cannot use either route to obtain another receipt.
- [x] 1.4 Prove that concurrent missing and withheld lookups do not affect another login's receipt release. Finish a restarted backfill while a save stays pending and the issuer is unavailable. Settle and delete old entries during backfill, then verify counts, notices and exact recovery after the issuer returns.

## 2. Verify the released package

- [x] 2.1 Check the public receipt and local recovery workflows on the released wheel with disposable state and a prior receipt store.
      Verified with the v0.234.0 release wheel, including legacy receipt recovery and local settlement.
- [ ] 2.2 Verify that a token refresh keeps receipt access through the real connector.
