"""Encrypts with what Windows has: AES-256-GCM for files, and the user's own account for keys.

GCM also shows any change, so a damaged file or a wrong password never gives wrong data.
"""
import ctypes
import functools
import secrets
from ctypes import wintypes

KEY, NONCE, TAG = 32, 12, 16
LARGEST = 2 ** 31 - 1
CHANGED = 0xC000A002


class CryptProblem(RuntimeError):
    """Nothing was encrypted or decrypted."""


class _Mode(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.ULONG), ("dwInfoVersion", wintypes.ULONG),
                ("pbNonce", ctypes.c_void_p), ("cbNonce", wintypes.ULONG),
                ("pbAuthData", ctypes.c_void_p), ("cbAuthData", wintypes.ULONG),
                ("pbTag", ctypes.c_void_p), ("cbTag", wintypes.ULONG),
                ("pbMacContext", ctypes.c_void_p), ("cbMacContext", wintypes.ULONG),
                ("cbAAD", wintypes.ULONG), ("cbData", ctypes.c_ulonglong),
                ("dwFlags", wintypes.ULONG)]


class _Blob(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.c_void_p)]


@functools.lru_cache(maxsize=None)
def _windows():
    cng, dpapi = ctypes.WinDLL("bcrypt"), ctypes.WinDLL("crypt32", use_last_error=True)
    handle, ulong, buffer = ctypes.c_void_p, wintypes.ULONG, ctypes.c_void_p
    for name, kinds in (
            ("BCryptOpenAlgorithmProvider", (buffer, wintypes.LPCWSTR, wintypes.LPCWSTR, ulong)),
            ("BCryptSetProperty", (handle, wintypes.LPCWSTR, buffer, ulong, ulong)),
            ("BCryptGenerateSymmetricKey", (handle, buffer, buffer, ulong, buffer, ulong, ulong)),
            ("BCryptEncrypt", (handle, buffer, ulong, buffer, buffer, ulong, buffer, ulong,
                               buffer, ulong)),
            ("BCryptDecrypt", (handle, buffer, ulong, buffer, buffer, ulong, buffer, ulong,
                               buffer, ulong)),
            ("BCryptDestroyKey", (handle,)), ("BCryptCloseAlgorithmProvider", (handle, ulong))):
        getattr(cng, name).argtypes, getattr(cng, name).restype = kinds, ulong
    for name in ("CryptProtectData", "CryptUnprotectData"):
        getattr(dpapi, name).argtypes = (buffer, buffer, buffer, buffer, buffer, wintypes.DWORD,
                                         buffer)
        getattr(dpapi, name).restype = wintypes.BOOL
    free = ctypes.WinDLL("kernel32").LocalFree
    free.argtypes, free.restype = (buffer,), buffer
    return cng, dpapi, free


def _done(status):
    if status == CHANGED:
        raise CryptProblem("the password is wrong, or the file is damaged")
    if status:
        raise CryptProblem("Windows could not do the encryption (0x{:08x})".format(status))


def _gcm(name, key, nonce, data, tag, about):
    if len(key) != KEY or len(nonce) != NONCE or len(data) > LARGEST:
        raise CryptProblem("the key or the data has the wrong size")
    cng = _windows()[0]
    provider, made, length = ctypes.c_void_p(), ctypes.c_void_p(), wintypes.ULONG()
    mode = ctypes.create_unicode_buffer("ChainingModeGCM")
    nonce, about_it = (ctypes.create_string_buffer(x, max(len(x), 1)) for x in (nonce, about))
    out = ctypes.create_string_buffer(max(len(data), 1))
    info = _Mode(ctypes.sizeof(_Mode), 1, ctypes.addressof(nonce), NONCE,
                 ctypes.addressof(about_it), len(about), ctypes.addressof(tag), TAG)
    _done(cng.BCryptOpenAlgorithmProvider(ctypes.byref(provider), "AES", None, 0))
    try:
        _done(cng.BCryptSetProperty(provider, "ChainingMode", mode, ctypes.sizeof(mode), 0))
        _done(cng.BCryptGenerateSymmetricKey(provider, ctypes.byref(made), None, 0, key, KEY, 0))
        try:
            _done(getattr(cng, name)(made, data, len(data), ctypes.byref(info), None, 0, out,
                                     len(data), ctypes.byref(length), 0))
        finally:
            cng.BCryptDestroyKey(made)
    finally:
        cng.BCryptCloseAlgorithmProvider(provider, 0)
    return out.raw[:length.value]


def encrypt(key, data, about=b"", nonce=None):
    """Return nonce, tag and encrypted data. about is not hidden, but can't be changed either."""
    nonce = nonce or secrets.token_bytes(NONCE)  # never the same twice for one key
    tag = ctypes.create_string_buffer(TAG)
    hidden = _gcm("BCryptEncrypt", key, nonce, data, tag, about)
    return nonce + tag.raw + hidden


def decrypt(key, data, about=b""):
    if len(data) < NONCE + TAG:
        raise CryptProblem("the file is damaged")
    tag = ctypes.create_string_buffer(data[NONCE:NONCE + TAG], TAG)
    return _gcm("BCryptDecrypt", key, data[:NONCE], data[NONCE + TAG:], tag, about)


def _account(name, data):
    _cng, dpapi, free = _windows()
    held = ctypes.create_string_buffer(data, max(len(data), 1))
    given, found = _Blob(len(data), ctypes.addressof(held)), _Blob()
    if not getattr(dpapi, name)(ctypes.byref(given), None, None, None, None, 1,  # no windows
                                ctypes.byref(found)):
        raise CryptProblem("only the Windows account that saved this key can use it (error "
                           "{})".format(ctypes.get_last_error()))
    try:
        return ctypes.string_at(found.pbData, found.cbData)
    finally:
        free(found.pbData)


def protect(data):
    """Encrypt something small so that only this Windows account can read it."""
    return _account("CryptProtectData", data)


def unprotect(data):
    return _account("CryptUnprotectData", data)
