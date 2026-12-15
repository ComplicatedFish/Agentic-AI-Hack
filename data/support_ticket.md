# SUP-877: Customer charged twice after checkout timeout (sample data)

Opened: 2026-12-02 15:10 UTC
Customer: Acme Outdoor Co. (account 4471)
Priority: High

Customer reports two identical charges of $249.00 on order 88120. The first checkout
attempt showed a timeout error, so they retried. Linked incident: INC-2041. Resolution:
refund the duplicate charge and add an idempotency key to payment requests so a retried
checkout cannot charge twice. Assigned to: billing team (Marco L.).
