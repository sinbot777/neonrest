"""Owner-operated refunds for successful test payments with expired reservations."""
import hashlib

if __package__:
    from . import marketplace_checkout as checkout, marketplace_inventory as inventory
    from .marketplace_test_checkout_api import StripeTestCheckoutAPI
else:
    import marketplace_checkout as checkout, marketplace_inventory as inventory
    from marketplace_test_checkout_api import StripeTestCheckoutAPI

SCHEMA = """
CREATE TABLE IF NOT EXISTS marketplace_review_refunds(
 order_id TEXT PRIMARY KEY REFERENCES marketplace_checkout_orders(id),
 owner_id INTEGER NOT NULL, payment_ref TEXT NOT NULL, account_ref TEXT NOT NULL,
 request_id TEXT NOT NULL UNIQUE, total_cents INTEGER NOT NULL CHECK(total_cents>0),
 refund_ref TEXT, created_at INTEGER NOT NULL, completed_at INTEGER);
CREATE TRIGGER IF NOT EXISTS marketplace_review_refund_identity BEFORE UPDATE ON marketplace_review_refunds
WHEN NEW.order_id!=OLD.order_id OR NEW.owner_id!=OLD.owner_id OR NEW.payment_ref!=OLD.payment_ref
 OR NEW.account_ref!=OLD.account_ref OR NEW.request_id!=OLD.request_id
 OR NEW.total_cents!=OLD.total_cents OR NEW.created_at!=OLD.created_at
 OR (OLD.completed_at IS NOT NULL AND (NEW.completed_at IS NOT OLD.completed_at OR NEW.refund_ref IS NOT OLD.refund_ref))
BEGIN SELECT RAISE(ABORT,'review refund identity is immutable'); END;
CREATE TRIGGER IF NOT EXISTS marketplace_review_refund_retained BEFORE DELETE ON marketplace_review_refunds
BEGIN SELECT RAISE(ABORT,'review refund audit is retained'); END;
"""


def refund_expired_payment(db, owner, order_id, api, now, policy=checkout.NeonrestPolicy):
    """Persist original terms before I/O, reuse provider identity, verify completion."""
    if not isinstance(api, StripeTestCheckoutAPI):
        raise ValueError('canonical Stripe test API required')
    if db.in_transaction:
        raise ValueError('idle connection required')
    inventory.clock(now)
    with inventory.transaction(db):
        order = checkout.get_order(db, 'test', owner, order_id, now, policy)
        native = db.execute('SELECT * FROM marketplace_checkout_orders WHERE id=?', (order_id,)).fetchone()
        dispatch = db.execute('SELECT * FROM marketplace_test_payment_dispatches WHERE order_id=?', (order_id,)).fetchone()
        if native['seller_owner_id'] != owner or native['expires_at'] > now or order['state'] != 'expired':
            raise ValueError('original owner and expired unfulfilled order required')
        if not dispatch or not dispatch['payment_ref'] or dispatch['platform_ref'] != api.scope.platform:
            raise ValueError('bound test payment required')
        review = db.execute("""SELECT 1 FROM marketplace_payment_events
          WHERE payment_ref=? AND account_ref=? AND platform_ref=? AND outcome='needs_review'""",
          (dispatch['payment_ref'], dispatch['account_ref'], dispatch['platform_ref'])).fetchone()
        if not review:
            raise ValueError('verified payment review required')
        request_id = hashlib.sha256(('expired-review-refund:' + order_id).encode()).hexdigest()[:32]
        db.execute("""INSERT OR IGNORE INTO marketplace_review_refunds
          VALUES (?,?,?,?,?,?,NULL,?,NULL)""",
          (order_id, owner, dispatch['payment_ref'], dispatch['account_ref'], request_id, dispatch['total_cents'], now))
        row = db.execute('SELECT * FROM marketplace_review_refunds WHERE order_id=?', (order_id,)).fetchone()
        if row['completed_at'] is not None:
            return dict(row)
    payment = api.fetch_payment(row['account_ref'], row['payment_ref'])
    if (payment.get('status') != 'succeeded' or payment.get('currency') != 'usd'
            or payment.get('amount_received') != row['total_cents']
            or payment.get('metadata', {}).get('neonrest_order') != order_id
            or payment.get('metadata', {}).get('neonrest_quote') != dispatch['quote_id']):
        raise ValueError('canonical test payment terms mismatch')
    created = api.create_refund(row['account_ref'], row['payment_ref'], order_id, row['request_id'], row['total_cents'])
    refund = api.fetch_refund(row['account_ref'], created['refund_ref'])
    if (refund.get('status') != 'succeeded' or refund.get('payment_intent') != row['payment_ref']
            or refund.get('amount') != row['total_cents'] or refund.get('currency') != 'usd'
            or refund.get('metadata', {}).get('neonrest_refund_request') != row['request_id']):
        raise ValueError('canonical test refund confirmation pending')
    with inventory.transaction(db):
        db.execute("""UPDATE marketplace_review_refunds SET refund_ref=?,completed_at=?
          WHERE order_id=? AND completed_at IS NULL""", (created['refund_ref'], now, order_id))
        return dict(db.execute('SELECT * FROM marketplace_review_refunds WHERE order_id=?', (order_id,)).fetchone())
