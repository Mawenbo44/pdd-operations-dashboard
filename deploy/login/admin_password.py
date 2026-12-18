"""Verify the existing system credential without Python's removed crypt module."""
import ctypes
from functools import lru_cache
import hmac


def read_admin(path):
    try:
        name, encoded = path.read_text(encoding='utf-8').rstrip('\r\n').split(':', 1)
    except (OSError, ValueError):
        raise OSError('Administrator credential unavailable') from None
    if (not name or not encoded or
            any(c in name + encoded for c in '\r\n\0') or ':' in encoded):
        raise OSError('Invalid administrator credential')
    return name, encoded


@lru_cache(maxsize=1)
def _functions():
    # crypt_ra allocates a private scratch buffer per call. Unlike crypt(3),
    # simultaneous login attempts cannot overwrite each other's return values.
    try:
        crypt_ra = ctypes.CDLL('libcrypt.so.1').crypt_ra
        free = ctypes.CDLL(None).free
    except (AttributeError, OSError):
        raise OSError('System libxcrypt unavailable') from None
    crypt_ra.argtypes = (ctypes.c_char_p, ctypes.c_char_p, ctypes.POINTER(ctypes.c_void_p),
                         ctypes.POINTER(ctypes.c_int))
    crypt_ra.restype = ctypes.c_char_p
    free.argtypes = (ctypes.c_void_p,)
    free.restype = None
    return crypt_ra, free


def verify_admin(password, encoded):
    if not password or not encoded or encoded.startswith(('!', '*')) or '\0' in password + encoded:
        return False
    crypt_ra, free = _functions()
    buf = ctypes.c_void_p()
    size = ctypes.c_int()
    try:
        result = crypt_ra(password.encode(), encoded.encode(), ctypes.byref(buf), ctypes.byref(size))
        return bool(result and not result.startswith(b'*') and hmac.compare_digest(result, encoded.encode()))
    finally:
        if buf.value:
            if size.value > 0:
                ctypes.memset(buf, 0, size.value)
            free(buf)
