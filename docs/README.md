# ShopLite operations docs

## Postmortems
| Date | Incident | Shape | Impact |
|---|---|---|---|
| 2026-11-21 | [order-service unable to reach inventory](postmortems/2026-11-21-order-service-inventory-url.md) | Loud: all orders failing | ~27 min, 100% of orders |
| 2026-11-24 | [Rogue inventory pod](postmortems/2026-11-24-rogue-inventory-pod.md) | Partial: a few orders slow | ~0.2% of orders slow, no failures |
| 2026-11-30 | [Confirmation emails silently stopped](postmortems/2026-11-30-notifications-wrong-redis-db.md) | Silent: nothing errored | ~3,150 customers delayed, all recovered |

## Runbooks
- [ShopLiteHighErrorRate](runbooks/shoplite-high-error-rate.md)
- [Partial failure: something is slightly wrong](runbooks/shoplite-partial-failure.md)
- [Customers not receiving confirmations](runbooks/shoplite-notifications-missing.md)
