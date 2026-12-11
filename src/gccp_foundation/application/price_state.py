"""Verify native price readback without changing any reviewed price."""
from decimal import Decimal, InvalidOperation


class PriceStateChanged(ValueError):
    def __init__(self, fields, before, after):
        self.detail = dict(before=dict(zip(fields, before)), after=dict(zip(fields, after)))
        super().__init__('Native edit changed pricing state; do not save or repeat until the original edit is reconciled')


def display_decimal(value):
    """Allow comma separators and blank cells, never treat invalid text as zero."""
    if not isinstance(value, str):
        raise ValueError('Expected a native display value')
    if not value.strip():
        return None
    number = Decimal(value.strip().replace(',', ''))
    if not number.is_finite():
        raise ValueError('Expected a finite native display value')
    return number


def require_unchanged(fields, before, after):
    if before != after:
        raise PriceStateChanged(fields, before, after)


def missing_market_prices(rows):
    """Classify only positive-use resource rows; keep native flags and identities."""
    missing, unclassified = [], []
    for row in rows:
        try:
            quantity = display_decimal(row[5])
            if quantity is None or quantity <= 0:
                continue
            price = display_decimal(row[6])
        except (InvalidOperation, ValueError, IndexError):
            unclassified.append(row)
            continue
        if price is None or price == 0:
            missing.append(row)
        elif price < 0:
            unclassified.append(row)
    return missing, unclassified
