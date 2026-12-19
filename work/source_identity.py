"""Validate shop identity and capture times without loading any ledger or collector."""
import datetime as dt

TZ=dt.timezone(dt.timedelta(hours=8))


def observed_stamp(value,*,timespec='seconds'):
    """Only an explicit offset can identify the business day of a capture."""
    try:
        when=dt.datetime.fromisoformat(value)
        if when.tzinfo is not None:
            return when.astimezone(TZ).isoformat(timespec=timespec)
    except (TypeError,ValueError,OverflowError):
        pass
    return None


class MallMismatch(ValueError):
    """An explicit shop ID disagrees with the verified session."""


def verify_mall(row, mid):
    """Session checks still apply when a platform response omits the shop ID."""
    if not isinstance(row, dict):
        raise ValueError('来源记录格式不符')
    for key in ('mallId', 'mall_id', '店铺ID', '店铺id'):
        if key in row and str(row[key]).strip() != str(mid):
            raise MallMismatch('来源记录店铺不符')


def matches_mall(row, mid):
    try:
        verify_mall(row, mid)
    except ValueError:
        return False
    return True


def verify_daily_owners(db, mid):
    """Old writers could store a foreign Chinese ID under a verified SQL key."""
    import json
    if not db.execute("SELECT 1 FROM pragma_table_info('detail_daily') WHERE name='payload'").fetchone():
        return  # Legacy snapshots with only typed columns have no embedded identity.
    for payload, in db.execute('SELECT payload FROM detail_daily WHERE mall_id=?', (mid,)):
        try:
            row = json.loads(payload)
        except (TypeError, ValueError):
            # Malformed rows are handled as unconfirmed by the reporting layers.
            continue
        if isinstance(row, dict):
            verify_mall(row, mid)
